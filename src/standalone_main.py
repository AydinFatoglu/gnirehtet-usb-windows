"""Foreground, single-file Gnirehtet supervisor with embedded runtime assets."""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
from pathlib import Path

import win32event

from gnirehtet_service import Supervisor, validate_config


APP_NAME = "GnirehtetUSBStandalone"
DEFAULT_SERIAL = "CHANGE_ME"


def executable_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def runtime_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "runtime"
    return Path(__file__).resolve().parents[2] / "gnirehtet-rust-win64"


def user_data_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", executable_dir()))
    return base / "GnirehtetStandalone"


def load_standalone_overrides() -> dict:
    path = executable_dir() / "standalone_config.json"
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8-sig") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("standalone_config.json must contain a JSON object")
    allowed = {
        "device_serial",
        "relay_port",
        "check_interval_seconds",
        "client_reconnect_grace_seconds",
        "recovery_retry_seconds",
    }
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"Unsupported standalone setting(s): {sorted(unknown)}")
    return value


def make_config() -> dict:
    runtime = runtime_dir()
    data = user_data_dir()
    user_profile = Path(os.environ.get("USERPROFILE", executable_dir()))
    config = {
        "device_serial": DEFAULT_SERIAL,
        "relay_port": 31416,
        "check_interval_seconds": 5,
        "log_retention_days": 7,
        "log_max_bytes": 10485760,
        "command_timeout_seconds": 15,
        "client_reconnect_grace_seconds": 10,
        "recovery_retry_seconds": 15,
        "heartbeat_loops": 12,
        "gnirehtet_path": str(runtime / "gnirehtet.exe"),
        "adb_path": str(runtime / "adb.exe"),
        "apk_path": str(runtime / "gnirehtet.apk"),
        "log_directory": str(data / "Logs"),
        "state_path": str(data / "state.json"),
        "adb_vendor_keys": str(user_profile / ".android" / "adbkey"),
        "install_apk_if_missing": True,
    }
    config.update(load_standalone_overrides())
    validate_config(config)
    return config


def add_console_logging(supervisor: Supervisor) -> None:
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    supervisor.logger.addHandler(handler)


def check_runtime(config: dict) -> int:
    missing = [
        config[key]
        for key in ("gnirehtet_path", "adb_path", "apk_path")
        if not Path(config[key]).is_file()
    ]
    runtime = Path(config["adb_path"]).parent
    for dll_name in ("AdbWinApi.dll", "AdbWinUsbApi.dll"):
        dll_path = runtime / dll_name
        if not dll_path.is_file():
            missing.append(str(dll_path))
    if missing:
        print("Eksik gömülü çalışma zamanı dosyaları:", file=sys.stderr)
        for path in missing:
            print(f"  {path}", file=sys.stderr)
        return 1
    print(
        f"STANDALONE_OK serial={config['device_serial']} port={config['relay_port']} "
        f"logs={config['log_directory']}"
    )
    return 0


def main() -> int:
    try:
        config = make_config()
    except Exception as error:
        print(f"Yapılandırma hatası: {error}", file=sys.stderr)
        return 1

    if len(sys.argv) == 2 and sys.argv[1] == "--check":
        return check_runtime(config)
    if len(sys.argv) > 1:
        print(f"Kullanım: {Path(sys.argv[0]).name} [--check]", file=sys.stderr)
        return 2

    print("Gnirehtet USB Standalone başlatılıyor.")
    print("Durdurmak için Ctrl+C kullanın. Bu pencere kapanırsa USB internet kesilir.")
    print(f"Hedef cihaz: {config['device_serial']}  Relay portu: {config['relay_port']}")
    print(f"Log dizini: {config['log_directory']}")

    stop_event = win32event.CreateEvent(None, 0, 0, None)
    stopping = False

    def request_stop(_signum=None, _frame=None):
        nonlocal stopping
        if not stopping:
            stopping = True
            print("\nKontrollü durdurma isteniyor...")
            win32event.SetEvent(stop_event)

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        supervisor = Supervisor(config, stop_event)
        add_console_logging(supervisor)
        supervisor.run()
        return 0
    except KeyboardInterrupt:
        request_stop()
        return 0
    except Exception as error:
        print(f"Standalone supervisor hatası: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
