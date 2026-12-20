"""Command routing between Home Assistant (REST) and the REHAU base (Modbus master).

Why this exists
---------------
The REHAU base is the Modbus master. It keeps polling the gateway (slave 240/241)
for the zone command registers N00 (operation state) and N01 (setpoint) and
applies whatever non zero value it gets back. A Modbus RTU reply does not carry
the register address, so a reply that arrives late (TCP/RS485 latency, bus
conflict back off, host load) is paired by the base with the NEXT request,
i.e. with another zone. The legacy gateway answered every poll with the last
value it had seen on the bus, so every late reply copied the setpoint of zone A
into zone B. REHAU then broadcast the new value, the gateway stored it and the
wrong value became permanent. That is the "setpoint spreads to other rooms" bug.

Fix
---
1. Neutral replies: for command registers the gateway answers 0 ("no data",
   REHAU republishes its own value) unless Home Assistant has a pending command
   for exactly that register. A misrouted neutral reply changes nothing.
2. One active command at a time: pending commands are served one zone after
   another, so a misrouted reply can only ever carry that single command.
3. Debounce: rapid REST writes for the same register (UI slider) are coalesced,
   only the last value is offered to REHAU.
4. Acknowledge: a command is finished when REHAU broadcasts the same value back
   for that register, or after a timeout.
5. Misroute guard: if, while a command is active, REHAU broadcasts that command's
   value for a different zone that had no command of its own, the change is
   logged and (optionally) a correction command restores the previous value.

The module is pure Python with no third party dependency so it can be tested
in isolation. Time is passed in explicitly.
"""

import logging
from collections import OrderedDict

_logger = logging.getLogger(__name__)

NEUTRAL_VALUE = 0


class CommandRouter:
    def __init__(
        self,
        command_registers,
        zone_of,
        debounce_seconds=2.0,
        ack_timeout_seconds=60.0,
        misroute_window_seconds=3.0,
        misroute_read_gap_seconds=0.5,
        auto_correct_misroute=True,
        neutral_value=NEUTRAL_VALUE,
    ):
        """
        command_registers: set of register addresses that are commands.
        zone_of: callable register -> zone key (registers of one zone share a key,
                 global registers get their own key).
        """
        self.command_registers = frozenset(command_registers)
        self.zone_of = zone_of
        self.debounce_seconds = float(debounce_seconds)
        self.ack_timeout_seconds = float(ack_timeout_seconds)
        self.misroute_window_seconds = float(misroute_window_seconds)
        self.misroute_read_gap_seconds = float(misroute_read_gap_seconds)
        # zone key -> time of the last REHAU read we answered neutrally
        self.last_neutral_read = {}
        self.auto_correct_misroute = bool(auto_correct_misroute)
        self.neutral_value = neutral_value

        # register -> last value REHAU wrote on the bus (truth for display)
        self.observed = {}
        # zone key -> OrderedDict(register -> command dict), FIFO across zones
        self.outbox = OrderedDict()
        self.active_zone = None
        # recently served commands, for the misroute guard
        self.recent_served = []  # list of dict(register, zone, value, ts)

        self.stats = {
            "commands_queued": 0,
            "commands_acknowledged": 0,
            "commands_timed_out": 0,
            "neutral_replies": 0,
            "command_replies": 0,
            "companion_replies": 0,
            "misroutes_detected": 0,
            "misroutes_corrected": 0,
        }

    # ------------------------------------------------------------------ helpers
    def is_command(self, register):
        return register in self.command_registers

    def _ready(self, cmd, now):
        return now >= cmd["ready_ts"]

    def _activate_next(self, now):
        self.active_zone = None
        for zone, regs in self.outbox.items():
            if any(self._ready(c, now) for c in regs.values()):
                self.active_zone = zone
                for c in regs.values():
                    if c["activated_ts"] is None:
                        c["activated_ts"] = now
                return

    def _drop_zone_register(self, zone, register):
        regs = self.outbox.get(zone)
        if regs is None:
            return
        regs.pop(register, None)
        if not regs:
            del self.outbox[zone]
            if self.active_zone == zone:
                self.active_zone = None

    def _expire(self, now):
        for zone in list(self.outbox.keys()):
            for register, cmd in list(self.outbox[zone].items()):
                started = cmd["activated_ts"]
                if started is not None and now - started > self.ack_timeout_seconds:
                    if self.observed.get(register) == cmd["value"]:
                        self.stats["commands_acknowledged"] += 1
                        self._drop_zone_register(zone, register)
                        continue
                    _logger.warning(
                        "Command for register %s (value %s) not acknowledged by REHAU "
                        "within %ss, dropped",
                        register, cmd["value"], self.ack_timeout_seconds,
                    )
                    self.stats["commands_timed_out"] += 1
                    self._drop_zone_register(zone, register)
        self.recent_served = [
            s for s in self.recent_served
            if now - s["ts"] <= self.misroute_window_seconds
        ]
        if self.active_zone is None or self.active_zone not in self.outbox:
            self._activate_next(now)

    # ------------------------------------------------------------------ REST
    def rest_write(self, register, value, now, source="rest"):
        """Queue a command from Home Assistant (or a correction)."""
        if not self.is_command(register):
            raise ValueError(f"register {register} is not a command register")
        zone = self.zone_of(register)
        existing = self.outbox.get(zone, {}).get(register)
        if existing is None and self.observed.get(register) == value:
            # REHAU already runs with this value, nothing to send
            return
        regs = self.outbox.setdefault(zone, OrderedDict())
        if existing is not None and existing["read_count"] == 0:
            # still not served: coalesce, last value wins, restart debounce
            existing["value"] = value
            existing["ready_ts"] = now + self.debounce_seconds
            existing["source"] = source
        else:
            regs[register] = {
                "value": value,
                "created_ts": now,
                "ready_ts": now + self.debounce_seconds,
                "activated_ts": None,
                "read_count": 0,
                "source": source,
            }
            self.stats["commands_queued"] += 1
        self._expire(now)

    def display_value(self, register):
        """Value to show in Home Assistant: pending command, else bus truth."""
        zone = self.zone_of(register)
        cmd = self.outbox.get(zone, {}).get(register)
        if cmd is not None:
            return cmd["value"]
        return self.observed.get(register, self.neutral_value)

    def pending_count(self):
        return sum(len(r) for r in self.outbox.values())

    # ------------------------------------------------------------------ Modbus
    def modbus_read(self, register, now):
        """Reply for a REHAU read of one command register."""
        self._expire(now)
        zone = self.zone_of(register)
        if zone == self.active_zone:
            regs = self.outbox.get(zone, {})
            cmd = regs.get(register)
            if cmd is not None and self._ready(cmd, now):
                cmd["read_count"] += 1
                self.recent_served.append(
                    {"register": register, "zone": zone, "value": cmd["value"], "ts": now}
                )
                self.stats["command_replies"] += 1
                return cmd["value"]
            if cmd is None and any(self._ready(c, now) for c in regs.values()) \
                    and register in self.observed:
                # REHAU reads state and setpoint of a zone together and rejects the
                # pair when one half is 0 (state 0 = "mixed"), so the register of the
                # active zone that has no command gets REHAU's own current value.
                self.stats["companion_replies"] += 1
                return self.observed[register]
        self.stats["neutral_replies"] += 1
        self.last_neutral_read[zone] = now
        return self.neutral_value

    def modbus_write(self, register, value, now):
        """REHAU wrote (usually broadcast) a command register."""
        self._expire(now)
        previous = self.observed.get(register)
        self.observed[register] = value
        zone = self.zone_of(register)

        own = self.outbox.get(zone, {}).get(register)
        if own is not None:
            if own["read_count"] > 0 and value == own["value"]:
                self.stats["commands_acknowledged"] += 1
                self._drop_zone_register(zone, register)
                self._activate_next(now)
            return

        # Misroute guard: this zone had no command, but REHAU just set it to a
        # value we recently served to another zone, and the value changed.
        if previous is None or previous == value:
            return
        # A misrouted reply makes REHAU change the zone right after it polled
        # that zone. A change long after the last poll comes from a person.
        last_read = self.last_neutral_read.get(zone)
        if last_read is None or now - last_read > self.misroute_read_gap_seconds:
            return
        offset = register - self._zone_base(register)
        for served in reversed(self.recent_served):
            if served["zone"] == zone or served["value"] != value:
                continue
            if served["register"] - self._zone_base(served["register"]) != offset:
                continue
            self.stats["misroutes_detected"] += 1
            _logger.warning(
                "Misroute detected: register %s changed %s -> %s, value served to "
                "register %s %.1fs earlier",
                register, previous, value, served["register"], now - served["ts"],
            )
            if self.auto_correct_misroute:
                self.rest_write(register, previous, now, source="misroute_correction")
                self.stats["misroutes_corrected"] += 1
            return

    def _zone_base(self, register):
        # zone registers are N00 + offset; globals (1, 2) are their own base
        if register < 100:
            return register
        return register - (register % 100)
