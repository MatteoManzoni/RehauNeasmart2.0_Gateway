"""Wiring of the zone command router inside main.py (needs the add-on requirements)."""
import unittest

import const
import main


class Wiring(unittest.TestCase):
    def setUp(self):
        B = main.LockingPersistentDataBlock
        B.configure_command_registers(False)
        B.configure_command_sync_timeout(30)
        B.configure_router(True, 0.0, 30.0, True)
        self.b = B(0, [0] * 7000)
        B.reg_dict = {}
        self.b.initialize_command_registers(0, 0)
        self.ctx = main.RehauModbusSlaveContext(hr=self.b, zero_mode=True)

    def tearDown(self):
        main.LockingPersistentDataBlock.configure_router(False, 0, 30, True)

    def test_rehau_read_gets_neutral_then_command(self):
        # REHAU broadcasts zone 1 state Normal, setpoint 24.0 (DPT9 packed)
        sp24 = main.dpt_9001.pack_dpt9001(24.0)
        sp22 = main.dpt_9001.pack_dpt9001(22.0)
        self.ctx.setValues(const.WRITE_HR_CODE, 100, [1, sp24])
        self.assertEqual(self.ctx.getValues(const.READ_HR_CODE, 100, 2), [0, 0])
        self.assertEqual(self.b.get_rest_values(100, 2), [1, sp24])
        # HA sets 22.0
        self.b.set_rest_values(101, [sp22])
        self.assertEqual(self.b.get_rest_values(101), [sp22])
        self.assertEqual(self.ctx.getValues(const.READ_HR_CODE, 100, 2), [1, sp22])
        # REHAU applies and broadcasts it back: acknowledged, replies neutral again
        self.ctx.setValues(const.WRITE_HR_CODE, 101, [sp22])
        self.assertEqual(self.ctx.getValues(const.READ_HR_CODE, 100, 2), [0, 0])
        self.assertEqual(self.b.get_rest_values(101), [sp22])
        self.assertEqual(main.LockingPersistentDataBlock.router_info()["pending_commands"], 0)

    def test_non_command_registers_unchanged(self):
        self.ctx.setValues(const.WRITE_HR_CODE, 102, [1234])  # room temperature
        self.assertEqual(self.ctx.getValues(const.READ_HR_CODE, 102, 1), [1234])

    def test_router_can_be_disabled(self):
        main.LockingPersistentDataBlock.configure_router(False, 0, 30, True)
        self.ctx.setValues(const.WRITE_HR_CODE, 101, [777])
        self.assertEqual(self.ctx.getValues(const.READ_HR_CODE, 101, 1), [777])


if __name__ == "__main__":
    unittest.main()
