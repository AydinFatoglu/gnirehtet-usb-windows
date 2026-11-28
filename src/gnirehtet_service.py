"""Native Windows service supervising Gnirehtet for one Android device.

The service deliberately never stops the global ADB server, changes USB modes,
or touches Windows networking.  It only manages child processes that it starts.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

import servicemanager
import pywintypes
import win32api
import win32event
import win32job
import win32service
import win32serviceutil


SERVICE_NAME = "GnirehtetUSBService"
SERVICE_DISPLAY_NAME = "Gnirehtet USB Internet Service"
SERVICE_DESCRIPTION = (
    "Maintains Gnirehtet reverse USB tethering for one configured Android device."
)
CONFIG_ENV = "GNIREHTET_SERVICE_CONFIG"
CREATE_NO_WINDOW = 0x08000000
TCP_TABLE_OWNER_PID_ALL = 5
AF_INET = 2
MIB_TCP_STATE_LISTEN = 2
MIB_TCP_STATE_ESTABLISHED = 5


@dataclass(frozen=True)
class CommandResult:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    timed_out: bool = False


@dataclass(frozen=True)
class TcpRow:
    state: int
    local_port: int
    remote_port: int
    pid: int


def application_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def load_config(path: Optional[Path] = None) -> dict:
    config_path = path or Path(os.environ.get(CONFIG_ENV, application_dir() / "config.json"))
    with config_path.open("r", encoding="utf-8-sig") as stream:
        config = json.load(stream)
    validate_config(config)
    return config


def validate_config(config: dict) -> None:
    required = {
        "device_serial": str,
        "relay_port": int,
        "check_interval_seconds": (int, float),
        "log_retention_days": int,
        "log_max_bytes": int,
        "command_timeout_seconds": (int, float),
        "client_reconnect_grace_seconds": (int, float),
        "recovery_retry_seconds": (int, float),
        "heartbeat_loops": int,
        "gnirehtet_path": str,
        "adb_path": str,
        "apk_path": str,
        "log_directory": str,
        "state_path": str,
        "adb_vendor_keys": str,
        "install_apk_if_missing": bool,
    }
    for key, expected_type in required.items():
        if key not in config:
            raise ValueError(f"Missing configuration key: {key}")
        if not isinstance(config[key], expected_type):
            raise ValueError(f"Invalid type for configuration key: {key}")
    for key in (
        "gnirehtet_path",
        "adb_path",
        "apk_path",
        "log_directory",
        "state_path",
        "adb_vendor_keys",
    ):
        if not Path(config[key]).is_absolute():
            raise ValueError(f"Configuration path must be absolute: {key}")
    if not 1 <= config["relay_port"] <= 65535:
        raise ValueError("relay_port must be between 1 and 65535")
    if config["check_interval_seconds"] < 1:
        raise ValueError("check_interval_seconds must be at least 1")
    if config["log_retention_days"] < 1:
        raise ValueError("log_retention_days must be at least 1")
    if config["log_max_bytes"] < 1024 * 1024:
        raise ValueError("log_max_bytes must be at least 1 MiB")


def parse_adb_devices(output: str, target_serial: str) -> str:
    """Return device, offline, unauthorized, no-permissions, or absent."""
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        fields = line.split()
        if fields and fields[0] == target_serial:
            return fields[1] if len(fields) > 1 else "unknown"
    return "absent"


def _port_from_dword(value: int) -> int:
    return socket.ntohs(value & 0xFFFF)


def get_ipv4_tcp_rows() -> list[TcpRow]:
    """Read the Windows TCP table without spawning PowerShell or netstat."""
    iphlpapi = ctypes.WinDLL("iphlpapi.dll")
    get_table = iphlpapi.GetExtendedTcpTable
    get_table.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.BOOL,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    get_table.restype = wintypes.DWORD

    size = wintypes.ULONG(0)
    get_table(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
    buffer = ctypes.create_string_buffer(size.value)
    result = get_table(buffer, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
    if result != 0:
        raise OSError(result, "GetExtendedTcpTable failed")

    count = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD)).contents.value
    row_size = 6 * ctypes.sizeof(wintypes.DWORD)
    offset = ctypes.sizeof(wintypes.DWORD)
    rows: list[TcpRow] = []
    for index in range(count):
        values = (wintypes.DWORD * 6).from_buffer_copy(
            buffer.raw, offset + index * row_size
        )
        rows.append(
            TcpRow(
                state=int(values[0]),
                local_port=_port_from_dword(int(values[2])),
                remote_port=_port_from_dword(int(values[4])),
                pid=int(values[5]),
            )
        )
    return rows


def tcp_state_for_process(pid: int, local_port: int) -> tuple[bool, bool]:
    rows = [row for row in get_ipv4_tcp_rows() if row.pid == pid and row.local_port == local_port]
    listening = any(row.state == MIB_TCP_STATE_LISTEN for row in rows)
    connected = any(row.state == MIB_TCP_STATE_ESTABLISHED for row in rows)
    return listening, connected


def port_owners(local_port: int) -> set[int]:
    return {
        row.pid
        for row in get_ipv4_tcp_rows()
        if row.local_port == local_port and row.state == MIB_TCP_STATE_LISTEN
    }


class DailyBoundedHandler(logging.Handler):
    """Daily UTF-8 log files with a size cap and numbered overflow files."""

    def __init__(self, directory: Path, prefix: str, max_bytes: int, backups: int = 4):
        super().__init__()
        self.directory = directory
        self.prefix = prefix
        self.max_bytes = max_bytes
        self.backups = backups
        self.current_day: Optional[str] = None
        self.stream = None
        self.directory.mkdir(parents=True, exist_ok=True)

    def _base_path(self, day: str) -> Path:
        return self.directory / f"{self.prefix}_{day}.log"

    def _open(self, day: str) -> None:
        if self.stream:
            self.stream.close()
        self.current_day = day
        self.stream = self._base_path(day).open("a", encoding="utf-8", buffering=1)

    def _rotate(self, path: Path) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None
        oldest = Path(f"{path}.{self.backups}")
        if oldest.exists():
            oldest.unlink()
        for index in range(self.backups - 1, 0, -1):
            source = Path(f"{path}.{index}")
            if source.exists():
                source.replace(Path(f"{path}.{index + 1}"))
        if path.exists():
            path.replace(Path(f"{path}.1"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = date.today().isoformat()
            if self.current_day != day or self.stream is None:
                self._open(day)
            message = self.format(record) + "\n"
            path = self._base_path(day)
            if path.exists() and path.stat().st_size + len(message.encode("utf-8")) > self.max_bytes:
                self._rotate(path)
                self._open(day)
            assert self.stream is not None
            self.stream.write(message)
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None
        super().close()


def make_logger(name: str, directory: Path, prefix: str, max_bytes: int) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers.clear()
    handler = DailyBoundedHandler(directory, prefix, max_bytes)
    handler.setFormatter(
        logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    logger.addHandler(handler)
    return logger


def cleanup_old_logs(directory: Path, retention_days: int) -> int:
    cutoff = date.today() - timedelta(days=retention_days - 1)
    removed = 0
    pattern = re.compile(r"^(?:service|gnirehtet)_(\d{4}-\d{2}-\d{2})\.log(?:\.\d+)?$")
    if not directory.exists():
        return 0
    for path in directory.iterdir():
        match = pattern.match(path.name)
        if not match or not path.is_file():
            continue
        try:
            if date.fromisoformat(match.group(1)) < cutoff:
                path.unlink()
                removed += 1
        except (OSError, ValueError):
            continue
    return removed


def hidden_startupinfo() -> subprocess.STARTUPINFO:
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    return info


class Supervisor:
    def __init__(self, config: dict, stop_event: int):
        self.config = config
        self.stop_event = stop_event
        self.serial = config["device_serial"]
        self.port = int(config["relay_port"])
        self.install_dir = Path(config["gnirehtet_path"]).parent
        self.gnirehtet_path = Path(config["gnirehtet_path"])
        self.adb_path = Path(config["adb_path"])
        self.apk_path = Path(config["apk_path"])
        self.log_dir = Path(config["log_directory"])
        self.state_path = Path(config["state_path"])
        self.logger = make_logger(
            "gnirehtet-service", self.log_dir, "service", int(config["log_max_bytes"])
        )
        self.gnirehtet_logger = make_logger(
            "gnirehtet-child", self.log_dir, "gnirehtet", int(config["log_max_bytes"])
        )
        self.relay_process: Optional[subprocess.Popen] = None
        self.relay_reader: Optional[threading.Thread] = None
        self.job_handle = None
        self.relay_ready_from_log = False
        self.client_ids: set[str] = set()
        self.loop_number = 0
        self.last_adb_state: Optional[str] = None
        self.last_status_signature: Optional[tuple] = None
        self.last_recovery_attempt = 0.0
        self.disconnected_since: Optional[float] = None
        self.apk_checked_for_connection = False
        self.apk_available_for_connection = False
        self.relay_started_at = 0.0
        self.client_owned = self._read_owned_state()
        self.last_port_conflict: Optional[tuple[int, ...]] = None
        self.mutex_handle = None
        self.env = self._build_environment()

    def _build_environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        environment["ADB"] = str(self.adb_path)
        environment["GNIREHTET_APK"] = str(self.apk_path)
        environment["ADB_VENDOR_KEYS"] = self.config["adb_vendor_keys"]
        environment["ANDROID_USER_HOME"] = str(Path(self.config["adb_vendor_keys"]).parent)
        environment["PATH"] = str(self.install_dir) + os.pathsep + environment.get("PATH", "")
        return environment

    def _read_owned_state(self) -> bool:
        try:
            with self.state_path.open("r", encoding="utf-8") as stream:
                state = json.load(stream)
            return bool(state.get("client_owned") and state.get("serial") == self.serial)
        except (OSError, ValueError, TypeError):
            return False

    def _write_owned_state(self, owned: bool) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.state_path.with_suffix(".tmp")
        payload = {
            "client_owned": owned,
            "serial": self.serial,
            "updated_at": datetime.now().astimezone().isoformat(),
        }
        with temp_path.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2)
        temp_path.replace(self.state_path)
        self.client_owned = owned

    def _acquire_mutex(self) -> None:
        self.mutex_handle = win32event.CreateMutex(None, False, f"Global\\{SERVICE_NAME}-Mutex")
        if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            raise RuntimeError("Another service supervisor instance is already running")

    def _run_command(
        self,
        args: Iterable[str],
        timeout: Optional[float] = None,
        log_output: bool = True,
    ) -> CommandResult:
        command = tuple(str(item) for item in args)
        timeout_seconds = timeout or float(self.config["command_timeout_seconds"])
        try:
            completed = subprocess.run(
                command,
                cwd=str(self.install_dir),
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                creationflags=CREATE_NO_WINDOW,
                startupinfo=hidden_startupinfo(),
                check=False,
            )
            output = completed.stdout.strip()
            if output and log_output:
                for line in output.splitlines():
                    self.gnirehtet_logger.info("command=%s output=%s", Path(command[0]).name, line)
            return CommandResult(command, completed.returncode, output)
        except subprocess.TimeoutExpired as error:
            output = (error.stdout or "")
            if isinstance(output, bytes):
                output = output.decode("utf-8", errors="replace")
            self.logger.error("Command timeout after %.1fs: %s", timeout_seconds, command)
            return CommandResult(command, -1, output.strip(), True)
        except OSError as error:
            self.logger.error("Cannot run command %s: %s", command, error)
            return CommandResult(command, -1, str(error))

    def get_adb_state(self) -> str:
        result = self._run_command((self.adb_path, "devices"), log_output=False)
        if result.timed_out:
            return "server-timeout"
        if result.returncode != 0:
            return "server-error"
        return parse_adb_devices(result.stdout, self.serial)

    def _apk_installed(self) -> bool:
        result = self._run_command(
            (self.adb_path, "-s", self.serial, "shell", "pm", "path", "com.genymobile.gnirehtet"),
            log_output=False,
        )
        return result.returncode == 0 and "package:" in result.stdout

    def _ensure_apk_once(self) -> bool:
        if self.apk_checked_for_connection:
            return self.apk_available_for_connection
        if self._apk_installed():
            self.apk_checked_for_connection = True
            self.apk_available_for_connection = True
            self.logger.info("Gnirehtet APK is installed on device serial=%s", self.serial)
            return True
        if not self.config["install_apk_if_missing"]:
            self.apk_checked_for_connection = True
            self.logger.error("Gnirehtet APK is missing and automatic first-time install is disabled")
            return False
        self.logger.warning("Gnirehtet APK is missing; performing one installation attempt")
        result = self._run_command((self.gnirehtet_path, "install", self.serial), timeout=60)
        self.apk_checked_for_connection = True
        if result.returncode != 0:
            self.logger.error("APK installation failed exit_code=%s", result.returncode)
            return False
        self.apk_available_for_connection = True
        self.logger.info("APK installation completed")
        return True

    def _create_kill_on_close_job(self) -> None:
        if self.job_handle:
            return
        # pywin32 312 rejects None for the job name even though the Win32 API
        # accepts a null name.  A per-supervisor name also avoids collisions.
        job_name = f"{SERVICE_NAME}-RelayJob-{os.getpid()}"
        job = win32job.CreateJobObject(None, job_name)
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        self.job_handle = job

    def _relay_output_reader(self, process: subprocess.Popen) -> None:
        assert process.stdout is not None
        try:
            for raw_line in iter(process.stdout.readline, ""):
                line = raw_line.rstrip("\r\n")
                if not line:
                    continue
                self.gnirehtet_logger.info("pid=%s %s", process.pid, line)
                lowered = line.lower()
                if "relay server started" in lowered:
                    self.relay_ready_from_log = True
                match = re.search(r"Client #(\d+) connected", line, re.IGNORECASE)
                if match:
                    self.client_ids.add(match.group(1))
                match = re.search(r"Client #(\d+) disconnected", line, re.IGNORECASE)
                if match:
                    self.client_ids.discard(match.group(1))
        except Exception as error:
            self.logger.error("Relay output reader failed: %s", error)

    def _start_relay(self) -> bool:
        if self.relay_process and self.relay_process.poll() is None:
            return True
        if self.relay_process:
            code = self.relay_process.poll()
            self.logger.error("Gnirehtet relay exited unexpectedly exit_code=%s", code)
            self.relay_process = None

        try:
            owners = port_owners(self.port)
        except OSError as error:
            self.logger.error("Cannot inspect relay port %s: %s", self.port, error)
            return False
        if owners:
            owner_signature = tuple(sorted(owners))
            if owner_signature != self.last_port_conflict:
                self.logger.error(
                    "Relay port %s is already owned by PID(s) %s; no process will be terminated",
                    self.port,
                    list(owner_signature),
                )
                self.last_port_conflict = owner_signature
            return False
        if self.last_port_conflict is not None:
            self.logger.info("Relay port %s is available again", self.port)
            self.last_port_conflict = None

        self.relay_ready_from_log = False
        self.client_ids.clear()
        process: Optional[subprocess.Popen] = None
        start_stage = "create-process"
        try:
            process = subprocess.Popen(
                (str(self.gnirehtet_path), "relay", "-p", str(self.port)),
                cwd=str(self.install_dir),
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
                startupinfo=hidden_startupinfo(),
            )
            start_stage = "create-job-object"
            self._create_kill_on_close_job()
            start_stage = "assign-process-to-job"
            win32job.AssignProcessToJobObject(self.job_handle, int(process._handle))
            self.relay_process = process
            self.relay_started_at = time.monotonic()
            self.relay_reader = threading.Thread(
                target=self._relay_output_reader,
                args=(process,),
                name="GnirehtetRelayLogReader",
                daemon=True,
            )
            self.relay_reader.start()
            self.logger.info("Gnirehtet relay started pid=%s port=%s", process.pid, self.port)
            return True
        except Exception as error:
            self.logger.error(
                "Failed to start Gnirehtet relay stage=%s error_type=%s error=%s",
                start_stage,
                type(error).__name__,
                error,
            )
            if process and process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        process.kill()
                    except OSError:
                        pass
            self.relay_process = None
            return False

    def _relay_network_state(self) -> tuple[bool, bool]:
        process = self.relay_process
        if not process or process.poll() is not None:
            return False, False
        try:
            return tcp_state_for_process(process.pid, self.port)
        except OSError as error:
            self.logger.warning("TCP state inspection failed: %s", error)
            return self.relay_ready_from_log, bool(self.client_ids)

    def _recover_client(self, reason: str) -> bool:
        now = time.monotonic()
        if now - self.last_recovery_attempt < float(self.config["recovery_retry_seconds"]):
            return False
        self.last_recovery_attempt = now
        if not self._ensure_apk_once():
            return False
        self.logger.info("Client recovery attempt reason=%s serial=%s", reason, self.serial)

        tunnel = self._run_command(
            (self.gnirehtet_path, "tunnel", self.serial, "-p", str(self.port))
        )
        if tunnel.returncode != 0:
            self.logger.error("Tunnel setup failed exit_code=%s", tunnel.returncode)
            return False
        start = self._run_command(
            (self.gnirehtet_path, "start", self.serial, "-p", str(self.port)),
            timeout=30,
        )
        if start.returncode != 0:
            self.logger.error("Android client start failed exit_code=%s", start.returncode)
            return False
        self._write_owned_state(True)
        self.logger.info("Android client start command completed")
        return True

    def _log_status(
        self,
        adb_state: str,
        relay_running: bool,
        relay_listening: bool,
        client_connected: bool,
    ) -> None:
        usb_connected = adb_state != "absent"
        relay_pid = self.relay_process.pid if relay_running and self.relay_process else None
        signature = (adb_state, usb_connected, relay_running, relay_listening, client_connected, relay_pid)
        heartbeat = self.loop_number % int(self.config["heartbeat_loops"]) == 0
        if signature != self.last_status_signature or heartbeat:
            self.logger.info(
                "loop=%s adb_state=%s usb_connected=%s relay_running=%s relay_listening=%s "
                "android_client_connected=%s relay_pid=%s",
                self.loop_number,
                adb_state,
                usb_connected,
                relay_running,
                relay_listening,
                client_connected,
                relay_pid,
            )
            self.last_status_signature = signature

    def _wait_interval(self) -> bool:
        milliseconds = int(float(self.config["check_interval_seconds"]) * 1000)
        return win32event.WaitForSingleObject(self.stop_event, milliseconds) == win32event.WAIT_OBJECT_0

    def run(self) -> None:
        self._acquire_mutex()
        for required_path in (self.gnirehtet_path, self.adb_path, self.apk_path):
            if not required_path.is_file():
                raise FileNotFoundError(f"Required file not found: {required_path}")
        removed = cleanup_old_logs(self.log_dir, int(self.config["log_retention_days"]))
        self.logger.info(
            "Service supervisor started serial=%s port=%s removed_old_logs=%s",
            self.serial,
            self.port,
            removed,
        )

        try:
            while True:
                self.loop_number += 1
                relay_started = self._start_relay()
                adb_state = self.get_adb_state()
                if adb_state != self.last_adb_state:
                    self.logger.info(
                        "ADB state transition old=%s new=%s serial=%s",
                        self.last_adb_state,
                        adb_state,
                        self.serial,
                    )
                    if adb_state == "device":
                        self.apk_checked_for_connection = False
                        self.apk_available_for_connection = False
                        self.disconnected_since = time.monotonic()
                    elif self.last_adb_state == "device":
                        self.logger.warning("USB/ADB connection lost serial=%s", self.serial)
                        self.disconnected_since = None
                    self.last_adb_state = adb_state

                relay_running = bool(
                    self.relay_process and self.relay_process.poll() is None and relay_started
                )
                relay_listening, client_connected = self._relay_network_state()
                self._log_status(
                    adb_state, relay_running, relay_listening, client_connected
                )

                if adb_state == "device" and relay_listening:
                    if client_connected:
                        if self.disconnected_since is not None:
                            self.logger.info("Android client connected to relay")
                        self.disconnected_since = None
                    else:
                        if self.disconnected_since is None:
                            self.disconnected_since = time.monotonic()
                            self.logger.warning("Android client disconnected from relay")
                        elapsed = time.monotonic() - self.disconnected_since
                        if elapsed >= float(self.config["client_reconnect_grace_seconds"]):
                            self._recover_client("client-not-connected")
                elif adb_state in {"unauthorized", "offline", "server-error", "server-timeout"}:
                    # State transitions and periodic heartbeats already provide bounded logging.
                    pass

                if self._wait_interval():
                    break
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        self.logger.info("Service supervisor stopping")
        adb_state = self.get_adb_state()
        if self.client_owned and adb_state == "device":
            result = self._run_command((self.gnirehtet_path, "stop", self.serial), timeout=15)
            self.logger.info("Android client stop exit_code=%s", result.returncode)
            if result.returncode == 0:
                try:
                    self._write_owned_state(False)
                except OSError as error:
                    self.logger.error("Cannot update ownership state: %s", error)
        elif self.client_owned:
            self.logger.warning("Owned Android client could not be stopped because adb_state=%s", adb_state)

        process = self.relay_process
        if process and process.poll() is None:
            pid = process.pid
            try:
                process.terminate()
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            except OSError as error:
                self.logger.warning("Relay termination error pid=%s error=%s", pid, error)
            self.logger.info("Gnirehtet relay stopped pid=%s exit_code=%s", pid, process.poll())
        self.relay_process = None

        if self.job_handle:
            win32api.CloseHandle(self.job_handle)
            self.job_handle = None
        if self.mutex_handle:
            win32api.CloseHandle(self.mutex_handle)
            self.mutex_handle = None
        self.logger.info("Service supervisor stopped")
        for logger in (self.gnirehtet_logger, self.logger):
            for handler in list(logger.handlers):
                handler.close()
                logger.removeHandler(handler)


class GnirehtetUSBService(win32serviceutil.ServiceFramework):
    _svc_name_ = SERVICE_NAME
    _svc_display_name_ = SERVICE_DISPLAY_NAME
    _svc_description_ = SERVICE_DESCRIPTION

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)
        self.supervisor: Optional[Supervisor] = None

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=30000)
        win32event.SetEvent(self.stop_event)

    def SvcShutdown(self):
        self.SvcStop()

    def GetAcceptedControls(self):
        return super().GetAcceptedControls() | win32service.SERVICE_ACCEPT_SHUTDOWN

    def SvcDoRun(self):
        servicemanager.LogInfoMsg(f"{SERVICE_NAME} is starting")
        try:
            config = load_config()
            self.supervisor = Supervisor(config, self.stop_event)
            self.supervisor.run()
        except Exception:
            message = traceback.format_exc()
            servicemanager.LogErrorMsg(f"{SERVICE_NAME} failed:\n{message}")
            try:
                log_dir = Path(r"C:\Program Files\Gnirehtet\Logs")
                log_dir.mkdir(parents=True, exist_ok=True)
                with (log_dir / f"service_{date.today().isoformat()}.log").open(
                    "a", encoding="utf-8"
                ) as stream:
                    stream.write(f"{datetime.now().isoformat()} CRITICAL {message}\n")
            except OSError:
                pass
            raise
        finally:
            servicemanager.LogInfoMsg(f"{SERVICE_NAME} has stopped")


def print_validation(path: Path) -> int:
    try:
        config = load_config(path)
    except Exception as error:
        print(f"INVALID: {error}", file=sys.stderr)
        return 1
    print(f"VALID: serial={config['device_serial']} port={config['relay_port']}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "validate-config":
        raise SystemExit(print_validation(Path(sys.argv[2])))
    if len(sys.argv) == 1:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(GnirehtetUSBService)
        try:
            servicemanager.StartServiceCtrlDispatcher()
        except pywintypes.error as error:
            if error.winerror == 1063:  # ERROR_FAILED_SERVICE_CONTROLLER_CONNECT
                print(
                    "Bu EXE argümansız olarak yalnızca Windows Service Control Manager "
                    "tarafından başlatılır. Kurulum için yönetici PowerShell'de "
                    "install_service.ps1, yapılandırma testi için 'validate-config <yol>' "
                    "kullanın.",
                    file=sys.stderr,
                )
                raise SystemExit(1) from None
            raise
    else:
        win32serviceutil.HandleCommandLine(GnirehtetUSBService)
