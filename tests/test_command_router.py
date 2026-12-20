"""Tests and a SYSBUS simulation for command_router (stdlib only)."""

import random
import unittest

from command_router import CommandRouter

ZONES = [z * 100 for z in range(1, 9)]  # 8 zones, registers N00 (state), N01 (setpoint)
COMMAND_REGS = {1, 2} | {z for z in ZONES} | {z + 1 for z in ZONES}


def zone_of(register):
    return register if register < 100 else register - register % 100


def make_router(**kw):
    return CommandRouter(COMMAND_REGS, zone_of, **kw)


class RouterUnitTests(unittest.TestCase):
    def test_neutral_reply_without_command(self):
        r = make_router()
        r.modbus_write(101, 2400, now=0)
        self.assertEqual(r.modbus_read(101, now=1), 0)
        self.assertEqual(r.display_value(101), 2400)

    def test_command_served_after_debounce_then_acknowledged(self):
        r = make_router(debounce_seconds=2)
        r.rest_write(101, 2200, now=0)
        self.assertEqual(r.modbus_read(101, now=1), 0, "not before debounce")
        self.assertEqual(r.modbus_read(101, now=2.5), 2200)
        r.modbus_write(101, 2200, now=3)
        self.assertEqual(r.pending_count(), 0)
        self.assertEqual(r.modbus_read(101, now=4), 0)
        self.assertEqual(r.display_value(101), 2200)

    def test_rapid_rest_writes_coalesce_to_last(self):
        r = make_router(debounce_seconds=2)
        r.rest_write(101, 2350, now=0)
        r.rest_write(101, 2400, now=0.8)
        self.assertEqual(r.modbus_read(101, now=2.0), 0, "debounce restarted")
        self.assertEqual(r.modbus_read(101, now=3.0), 2400)
        self.assertEqual(r.stats["commands_queued"], 1)

    def test_active_zone_pair_carries_rehau_state(self):
        r = make_router(debounce_seconds=0)
        r.modbus_write(100, 1, now=0)  # zone 1 state Normal
        r.modbus_write(101, 2200, now=0)
        r.rest_write(101, 2400, now=1)
        self.assertEqual([r.modbus_read(100, now=2), r.modbus_read(101, now=2)], [1, 2400])
        r.modbus_write(101, 2400, now=3)
        self.assertEqual([r.modbus_read(100, now=4), r.modbus_read(101, now=4)], [0, 0])

    def test_only_one_zone_active(self):
        r = make_router(debounce_seconds=0)
        r.rest_write(101, 2200, now=0)
        r.rest_write(201, 2600, now=0)
        self.assertEqual(r.modbus_read(201, now=1), 0, "zone 2 waits")
        self.assertEqual(r.modbus_read(101, now=1), 2200)
        r.modbus_write(101, 2200, now=2)
        self.assertEqual(r.modbus_read(201, now=3), 2600)

    def test_timeout_drops_command(self):
        r = make_router(debounce_seconds=0, ack_timeout_seconds=10)
        r.rest_write(101, 2200, now=0)
        r.modbus_read(101, now=1)
        self.assertEqual(r.modbus_read(101, now=20), 0)
        self.assertEqual(r.stats["commands_timed_out"], 1)

    def test_misroute_detected_and_corrected(self):
        r = make_router(debounce_seconds=0)
        r.modbus_write(201, 2400, now=0)  # zone 2 currently 24.0
        r.rest_write(101, 2200, now=1)
        self.assertEqual(r.modbus_read(101, now=2), 2200)
        # REHAU polls zone 2, the late reply for zone 1 lands there,
        # REHAU sets zone 2 to 22.0 and broadcasts it a few ms later
        self.assertEqual(r.modbus_read(201, now=2.95), 0)
        r.modbus_write(201, 2200, now=3)
        self.assertEqual(r.stats["misroutes_detected"], 1)
        r.modbus_write(101, 2200, now=4)  # zone 1 ack
        self.assertEqual(r.modbus_read(201, now=5), 2400, "correction served")

    def test_user_thermostat_change_is_not_overridden(self):
        r = make_router()
        r.modbus_write(301, 2400, now=0)
        r.modbus_write(301, 2100, now=10)  # change on the wall thermostat
        self.assertEqual(r.modbus_read(301, now=11), 0)
        self.assertEqual(r.display_value(301), 2100)


class LegacySlave:
    """Behaviour of gateway 0.3.1: reply with the last stored value."""

    def __init__(self):
        self.reg = {}

    def rest_write(self, register, value, now):
        self.reg[register] = value

    def modbus_read(self, register, now):
        return self.reg.get(register, 0)

    def modbus_write(self, register, value, now):
        self.reg[register] = value


def simulate(slave, late_probability, cycles=4000, seed=1):
    """REHAU base polls every zone setpoint; some replies arrive one slot late."""
    rnd = random.Random(seed)
    base_sp = {z: 2400 for z in ZONES}
    intended = dict(base_sp)
    for z in ZONES:
        slave.modbus_write(z + 1, base_sp[z], now=0)
    now = 0.0
    previous_reply = None
    wrong_changes = 0
    for cycle in range(cycles):
        # sometimes a person changes a room (thermostat or HA), at a random moment
        change = None
        if cycle < cycles - 300 and rnd.random() < 0.02:  # last 300 cycles: settle
            change = (rnd.randrange(len(ZONES)), rnd.choice(ZONES),
                      rnd.choice([2000, 2100, 2200, 2500, 2600]), rnd.random() < 0.5)
        for slot, z in enumerate(ZONES):
            if change is not None and change[0] == slot:
                _, cz, v, thermostat = change
                now += rnd.uniform(0.0, 0.15)
                intended[cz] = v
                if thermostat:
                    base_sp[cz] = v
                    slave.modbus_write(cz + 1, v, now)  # REHAU broadcasts it
                else:
                    slave.rest_write(cz + 1, v, now)  # Home Assistant
            now += 0.15
            reply = slave.modbus_read(z + 1, now)
            if previous_reply is not None and rnd.random() < late_probability:
                received = previous_reply  # late reply of the previous request
            else:
                received = reply
            previous_reply = reply
            if received != 0 and received != base_sp[z]:
                base_sp[z] = received
                if received != intended[z]:
                    wrong_changes += 1
                now += 0.02
                slave.modbus_write(z + 1, received, now)  # REHAU broadcasts new value
    mismatched = sum(1 for z in ZONES if base_sp[z] != intended[z])
    return wrong_changes, mismatched


class BusSimulation(unittest.TestCase):
    SEEDS = range(1, 21)
    LATE = 0.005  # 1 reply in 200 arrives one slot late

    def test_legacy_gateway_spreads_setpoints(self):
        wrong = mism = 0
        for seed in self.SEEDS:
            w, m = simulate(LegacySlave(), self.LATE, seed=seed)
            wrong += w
            mism += m
        print(f"\nlegacy 0.3.1, 20 runs: wrong zone changes={wrong}, zones off target at end={mism}")
        self.assertGreater(mism, 10)

    def test_router_does_not_spread_setpoints(self):
        wrong = mism = corrected = 0
        for seed in self.SEEDS:
            router = make_router(debounce_seconds=1, ack_timeout_seconds=30)
            w, m = simulate(router, self.LATE, seed=seed)
            wrong += w
            mism += m
            corrected += router.stats["misroutes_corrected"]
        print(
            f"\nrouter, 20 runs: wrong zone changes={wrong} (transient), "
            f"zones off target at end={mism}, misroutes corrected={corrected}"
        )
        # the only accepted leftover: HA and a wall thermostat changing the same
        # room within the same second (HA wins, as in 0.3.1)
        self.assertLessEqual(mism, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
