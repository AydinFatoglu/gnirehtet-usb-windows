import importlib.util
import json
import socket
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "src" / "gnirehtet_service.py"
SPEC = importlib.util.spec_from_file_location("gnirehtet_service", MODULE_PATH)
service = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = service
SPEC.loader.exec_module(service)


class ParsingTests(unittest.TestCase):
    def test_target_device(self):
        output = "List of devices attached\nSERIAL1\tdevice product:x\n"
        self.assertEqual(service.parse_adb_devices(output, "SERIAL1"), "device")

    def test_target_unauthorized(self):
        output = "List of devices attached\nSERIAL1\tunauthorized\n"
        self.assertEqual(service.parse_adb_devices(output, "SERIAL1"), "unauthorized")

    def test_other_devices_are_ignored(self):
        output = "List of devices attached\nOTHER\tdevice\n"
        self.assertEqual(service.parse_adb_devices(output, "SERIAL1"), "absent")

    def test_network_order_port_conversion(self):
        self.assertEqual(service._port_from_dword(socket.htons(31416)), 31416)


class ConfigTests(unittest.TestCase):
    def test_project_config_is_valid(self):
        config_path = MODULE_PATH.parents[1] / "config.example.json"
        config = service.load_config(config_path)
        self.assertEqual(config["device_serial"], "CHANGE_ME")
        self.assertTrue(config["adb_vendor_keys"].endswith("adbkey"))

    def test_relative_runtime_path_is_rejected(self):
        config_path = MODULE_PATH.parents[1] / "config.example.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["adb_path"] = "adb.exe"
        with self.assertRaises(ValueError):
            service.validate_config(config)


class LogRetentionTests(unittest.TestCase):
    def test_only_owned_old_log_names_are_removed(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            old_day = (date.today() - timedelta(days=8)).isoformat()
            recent_day = date.today().isoformat()
            old_log = directory / f"service_{old_day}.log"
            recent_log = directory / f"gnirehtet_{recent_day}.log"
            unrelated = directory / f"other_{old_day}.log"
            old_log.write_text("old", encoding="utf-8")
            recent_log.write_text("new", encoding="utf-8")
            unrelated.write_text("keep", encoding="utf-8")

            removed = service.cleanup_old_logs(directory, 7)

            self.assertEqual(removed, 1)
            self.assertFalse(old_log.exists())
            self.assertTrue(recent_log.exists())
            self.assertTrue(unrelated.exists())


if __name__ == "__main__":
    unittest.main()
