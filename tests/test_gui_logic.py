import sys
import unittest
from pathlib import Path


SRC_PATH = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_PATH))

from gui_main import parse_adb_devices_long  # noqa: E402


class GuiDeviceParsingTests(unittest.TestCase):
    def test_multiple_devices_and_metadata(self):
        output = (
            "List of devices attached\n"
            "SERIAL1 device product:lineage_crown model:Echo_Show_8 device:crown transport_id:7\n"
            "SERIAL2 unauthorized usb:1-2 transport_id:8\n"
        )
        devices = parse_adb_devices_long(output)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0].serial, "SERIAL1")
        self.assertEqual(devices[0].model, "Echo_Show_8")
        self.assertEqual(devices[0].state, "device")
        self.assertEqual(devices[1].state, "unauthorized")

    def test_adb_daemon_messages_are_ignored(self):
        output = "* daemon started successfully *\nList of devices attached\n"
        self.assertEqual(parse_adb_devices_long(output), [])


if __name__ == "__main__":
    unittest.main()

