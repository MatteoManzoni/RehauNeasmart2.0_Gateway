## 0.4.0

- Fix setpoints and operation states spreading between zones. A Modbus RTU reply carries no register address, so the Rehau base pairs replies with requests by order only. When a reply arrived late it was applied to the next polled zone, and because the gateway answered every poll with the last value it had seen on the bus, zone A's setpoint could be copied into zone B. Rehau then broadcast the new value and it became permanent
- Zone command registers (`N00` state, `N01` setpoint) are now answered with `0` ("no data", Rehau republishes its own value) unless Home Assistant has a pending command for that zone. A late or misrouted neutral reply changes nothing
- Pending zone commands are served one zone at a time, debounced (`command_debounce_seconds`, default 2 s, so a UI slider only sends its final value) and finished when Rehau broadcasts the same value back
- While a zone command is served, the other register of that zone is answered with Rehau's own current value. Rehau reads state and setpoint together and ignores a setpoint paired with state `0`
- Misroute guard: a zone that changes, right after it was polled, to a value just served to another zone is logged and restored (`misroute_auto_correct`, default on)
- The register database is committed every 30 s in the background instead of on every bus write, so Modbus replies are not delayed by disk I/O
- `/health` exposes `command_router` counters
- `neutral_command_replies: false` restores the 0.3.1 behaviour
- Global mode/state registers are unchanged

## 0.3.1

- Serve the REST API with Waitress instead of the Flask development server
- Fix direct serial SYSBUS mode by installing `pyserial` and using the required 38400 baud rate

## 0.3.0

- Support the complete documented topology of one master plus four slave bases (60 zones)
- Treat REHAU standby setpoint sentinel `0x8116` as missing instead of `-17.7 C`
- Add optional `startup_global_mode` and `startup_global_state` values for installations where REHAU does not republish global registers after a gateway restart
- Suppress only known proprietary multi-base SYSBUS framing errors by default and expose suppression counters through `/health`
- Add regression tests for stale command replay, startup defaults, fifth-base addressing, invalid temperatures, and SYSBUS log filtering

## 0.2.9

- Listen on both documented Rehau gateway unit IDs (`240` and `241`) by default so pymodbus does not discard one half of the base-unit polling cycle
- Keep REST/HA command writes pending until the Rehau base reads them, ignoring older broadcast writes during that short sync window
- Treat invalid KNX DPT 9 temperature sentinel values as missing data instead of reporting impossible `670760.96°C` temperatures

## 0.2.8

- Do not persist zone/global command registers by default to avoid replaying old presets and setpoints after restart
- Add `persist_command_registers` option for opting back into the legacy behavior when needed

## 0.2.7

- Track freshness of Modbus register updates and expose it through `/health` plus response headers
- Avoid reporting REST writes as if they were live Modbus traffic
- Add configurable stale-data timeout for easier troubleshooting of frozen Home Assistant entities

## 0.2.6

- Fix POST endpoint set zone op_status temperature target, typos

## 0.2.5

- Fix POST endpoint set zone op_status temperature target

## 0.2.4

- Consolidate usage of singular v plural

## 0.2.3

- Consolidate meaning of state v status 

## 0.2.2

- Remove shadowing of binary status for pumps, dehumidifiers running status

## 0.2.1

- Fix ported go -> python KNX DPT9001 pack function to accommodate for python 256 int to byte mapping

## 0.2.0

- First release of at least working addon

## 0.1.0

- Initial release
