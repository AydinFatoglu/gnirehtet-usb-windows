"""Tkinter GUI for the self-contained Gnirehtet USB supervisor."""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, X, BooleanVar, StringVar, Tk
from tkinter import messagebox
from tkinter import scrolledtext
from tkinter import ttk

import win32event

from gnirehtet_service import CREATE_NO_WINDOW, Supervisor, hidden_startupinfo
from standalone_main import check_runtime, make_config


APP_TITLE = "Gnirehtet USB Internet"
APP_VERSION = "1.0.0"
SCAN_INTERVAL_MS = 5000
MAX_GUI_LOG_LINES = 1200


@dataclass(frozen=True)
class AdbDevice:
    serial: str
    state: str
    model: str = ""
    product: str = ""
    device: str = ""

    @property
    def display_name(self) -> str:
        friendly = (self.model or self.product or self.device or "Android cihaz").replace("_", " ")
        state_text = {
            "device": "hazır",
            "unauthorized": "yetki bekliyor",
            "offline": "çevrimdışı",
        }.get(self.state, self.state)
        return f"{friendly} — {self.serial} ({state_text})"


def parse_adb_devices_long(output: str) -> list[AdbDevice]:
    devices: list[AdbDevice] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        fields = line.split()
        if len(fields) < 2:
            continue
        serial, state = fields[0], fields[1]
        metadata: dict[str, str] = {}
        for field in fields[2:]:
            if ":" in field:
                key, value = field.split(":", 1)
                metadata[key] = value
        devices.append(
            AdbDevice(
                serial=serial,
                state=state,
                model=metadata.get("model", ""),
                product=metadata.get("product", ""),
                device=metadata.get("device", ""),
            )
        )
    return devices


class GuiQueueHandler(logging.Handler):
    def __init__(self, event_queue: queue.Queue):
        super().__init__()
        self.event_queue = event_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.event_queue.put(("log", self.format(record)))
        except Exception:
            self.handleError(record)


class GnirehtetGui:
    def __init__(self, root: Tk, auto_scan: bool = True):
        self.root = root
        self.auto_scan_enabled = auto_scan
        self.events: queue.Queue = queue.Queue()
        self.devices: list[AdbDevice] = []
        self.device_by_label: dict[str, AdbDevice] = {}
        self.scan_in_progress = False
        self.supervisor: Supervisor | None = None
        self.supervisor_thread: threading.Thread | None = None
        self.stop_event = None
        self.closing = False

        self.device_var = StringVar()
        self.auto_connect_var = BooleanVar(value=False)
        self.usb_status_var = StringVar(value="Cihaz aranıyor…")
        self.relay_status_var = StringVar(value="Durduruldu")
        self.client_status_var = StringVar(value="Bağlı değil")
        self.pid_status_var = StringVar(value="—")
        self.summary_var = StringVar(value="Hazır")

        self._configure_window()
        self._configure_styles()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self._process_events)
        self.root.after(500, self._update_runtime_status)
        if auto_scan:
            self.root.after(250, self.refresh_devices)
            self.root.after(SCAN_INTERVAL_MS, self._auto_scan_tick)

    def _configure_window(self) -> None:
        self.root.title(f"{APP_TITLE} {APP_VERSION}")
        self.root.geometry("920x680")
        self.root.minsize(780, 570)
        self.root.configure(background="#eef2f7")

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        available = style.theme_names()
        if "vista" in available:
            style.theme_use("vista")
        style.configure("App.TFrame", background="#eef2f7")
        style.configure("Header.TFrame", background="#173b66")
        style.configure("HeaderTitle.TLabel", background="#173b66", foreground="white", font=("Segoe UI", 18, "bold"))
        style.configure("HeaderSub.TLabel", background="#173b66", foreground="#dbeafe", font=("Segoe UI", 9))
        style.configure("Card.TFrame", background="white", relief="solid", borderwidth=1)
        style.configure("CardTitle.TLabel", background="white", foreground="#64748b", font=("Segoe UI", 9))
        style.configure("CardValue.TLabel", background="white", foreground="#0f172a", font=("Segoe UI", 12, "bold"))
        style.configure("Section.TLabelframe", background="#eef2f7")
        style.configure("Section.TLabelframe.Label", background="#eef2f7", foreground="#334155", font=("Segoe UI", 10, "bold"))
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"), padding=(18, 8))
        style.configure("Danger.TButton", font=("Segoe UI", 10, "bold"), padding=(18, 8))

    def _build_ui(self) -> None:
        header = ttk.Frame(self.root, style="Header.TFrame", padding=(24, 17))
        header.pack(fill=X)
        ttk.Label(header, text="Gnirehtet USB Internet", style="HeaderTitle.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Android cihazınıza USB üzerinden güvenli ters internet bağlantısı",
            style="HeaderSub.TLabel",
        ).pack(anchor="w", pady=(3, 0))

        content = ttk.Frame(self.root, style="App.TFrame", padding=18)
        content.pack(fill=BOTH, expand=True)

        device_box = ttk.LabelFrame(content, text="USB / ADB cihazı", style="Section.TLabelframe", padding=12)
        device_box.pack(fill=X)
        row = ttk.Frame(device_box)
        row.pack(fill=X)
        self.device_combo = ttk.Combobox(row, textvariable=self.device_var, state="readonly", font=("Segoe UI", 10))
        self.device_combo.pack(side=LEFT, fill=X, expand=True, padx=(0, 8))
        self.device_combo.bind("<<ComboboxSelected>>", lambda _event: self._selection_changed())
        self.refresh_button = ttk.Button(row, text="Yenile", command=self.refresh_devices)
        self.refresh_button.pack(side=RIGHT)

        options = ttk.Frame(device_box)
        options.pack(fill=X, pady=(9, 0))
        ttk.Checkbutton(
            options,
            text="Tek hazır cihaz bulunduğunda otomatik bağlan",
            variable=self.auto_connect_var,
        ).pack(side=LEFT)
        self.device_hint = ttk.Label(options, text="", foreground="#64748b")
        self.device_hint.pack(side=RIGHT)

        cards = ttk.Frame(content, style="App.TFrame")
        cards.pack(fill=X, pady=14)
        self._make_card(cards, "USB / ADB", self.usb_status_var).pack(side=LEFT, fill=X, expand=True, padx=(0, 7))
        self._make_card(cards, "Relay sunucusu", self.relay_status_var).pack(side=LEFT, fill=X, expand=True, padx=7)
        self._make_card(cards, "Android istemcisi", self.client_status_var).pack(side=LEFT, fill=X, expand=True, padx=7)
        self._make_card(cards, "Relay PID", self.pid_status_var).pack(side=LEFT, fill=X, expand=True, padx=(7, 0))

        action_row = ttk.Frame(content, style="App.TFrame")
        action_row.pack(fill=X, pady=(0, 12))
        self.start_button = ttk.Button(action_row, text="Bağlantıyı Başlat", style="Primary.TButton", command=self.start_connection, state="disabled")
        self.start_button.pack(side=LEFT)
        self.stop_button = ttk.Button(action_row, text="Durdur", style="Danger.TButton", command=self.stop_connection, state="disabled")
        self.stop_button.pack(side=LEFT, padx=(9, 0))
        ttk.Label(action_row, textvariable=self.summary_var, foreground="#475569", font=("Segoe UI", 10)).pack(side=RIGHT)

        log_box = ttk.LabelFrame(content, text="Canlı günlük", style="Section.TLabelframe", padding=8)
        log_box.pack(fill=BOTH, expand=True)
        self.log_text = scrolledtext.ScrolledText(
            log_box,
            wrap="word",
            height=16,
            state="disabled",
            font=("Cascadia Mono", 9),
            background="#0f172a",
            foreground="#d1fae5",
            insertbackground="white",
            relief="flat",
            padx=10,
            pady=8,
        )
        self.log_text.pack(fill=BOTH, expand=True)

        footer = ttk.Frame(content, style="App.TFrame")
        footer.pack(fill=X, pady=(8, 0))
        ttk.Label(footer, text="ADB, Gnirehtet ve APK bu EXE içine gömülüdür.", foreground="#64748b").pack(side=LEFT)
        ttk.Button(footer, text="Log klasörünü aç", command=self.open_logs).pack(side=RIGHT)

    def _make_card(self, parent, title: str, variable: StringVar) -> ttk.Frame:
        card = ttk.Frame(parent, style="Card.TFrame", padding=(13, 10))
        ttk.Label(card, text=title, style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(card, textvariable=variable, style="CardValue.TLabel").pack(anchor="w", pady=(3, 0))
        return card

    def _append_log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert(END, line + "\n")
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > MAX_GUI_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - MAX_GUI_LOG_LINES}.0")
        self.log_text.see(END)
        self.log_text.configure(state="disabled")

    def _adb_environment(self, config: dict) -> dict[str, str]:
        environment = os.environ.copy()
        runtime = str(Path(config["adb_path"]).parent)
        environment["PATH"] = runtime + os.pathsep + environment.get("PATH", "")
        environment["ADB_VENDOR_KEYS"] = config["adb_vendor_keys"]
        environment["ANDROID_USER_HOME"] = str(Path(config["adb_vendor_keys"]).parent)
        return environment

    def refresh_devices(self) -> None:
        if self.scan_in_progress or self._is_running():
            return
        self.scan_in_progress = True
        self.refresh_button.configure(state="disabled")
        self.device_hint.configure(text="Taranıyor…")

        def worker():
            try:
                config = make_config()
                result = subprocess.run(
                    (config["adb_path"], "devices", "-l"),
                    cwd=str(Path(config["adb_path"]).parent),
                    env=self._adb_environment(config),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                    creationflags=CREATE_NO_WINDOW,
                    startupinfo=hidden_startupinfo(),
                    check=False,
                )
                if result.returncode != 0:
                    raise RuntimeError(result.stdout.strip() or f"ADB exit code {result.returncode}")
                self.events.put(("devices", parse_adb_devices_long(result.stdout), None))
            except Exception as error:
                self.events.put(("devices", [], str(error)))

        threading.Thread(target=worker, name="AdbDeviceScanner", daemon=True).start()

    def _apply_devices(self, devices: list[AdbDevice], error: str | None) -> None:
        self.scan_in_progress = False
        self.refresh_button.configure(state="normal")
        previous_serial = self.selected_device().serial if self.selected_device() else None
        self.devices = devices
        self.device_by_label = {device.display_name: device for device in devices}
        values = list(self.device_by_label)
        self.device_combo.configure(values=values)

        selected_label = next(
            (label for label, device in self.device_by_label.items() if device.serial == previous_serial),
            "",
        )
        if not selected_label and values:
            ready_label = next(
                (label for label, device in self.device_by_label.items() if device.state == "device"),
                values[0],
            )
            selected_label = ready_label
        self.device_var.set(selected_label)

        if error:
            self.device_hint.configure(text=f"ADB hatası: {error}", foreground="#b91c1c")
            self.usb_status_var.set("ADB hatası")
        elif not devices:
            self.device_hint.configure(text="USB/ADB cihazı bulunamadı", foreground="#64748b")
            self.usb_status_var.set("Bağlı değil")
        else:
            ready_count = sum(device.state == "device" for device in devices)
            self.device_hint.configure(text=f"{len(devices)} cihaz, {ready_count} hazır", foreground="#64748b")
            self._selection_changed()

        self._update_buttons()
        ready_devices = [device for device in devices if device.state == "device"]
        if self.auto_connect_var.get() and len(ready_devices) == 1 and not self._is_running():
            for label, device in self.device_by_label.items():
                if device.serial == ready_devices[0].serial:
                    self.device_var.set(label)
                    break
            self.start_connection()

    def selected_device(self) -> AdbDevice | None:
        return self.device_by_label.get(self.device_var.get())

    def _selection_changed(self) -> None:
        device = self.selected_device()
        if device is None:
            self.usb_status_var.set("Bağlı değil")
        elif device.state == "device":
            self.usb_status_var.set("Hazır")
        elif device.state == "unauthorized":
            self.usb_status_var.set("Yetki bekliyor")
        elif device.state == "offline":
            self.usb_status_var.set("Çevrimdışı")
        else:
            self.usb_status_var.set(device.state)
        self._update_buttons()

    def _is_running(self) -> bool:
        return bool(self.supervisor_thread and self.supervisor_thread.is_alive())

    def _update_buttons(self) -> None:
        running = self._is_running()
        device = self.selected_device()
        can_start = not running and device is not None and device.state == "device"
        self.start_button.configure(state="normal" if can_start else "disabled")
        self.stop_button.configure(state="normal" if running else "disabled")
        self.device_combo.configure(state="disabled" if running else "readonly")
        self.refresh_button.configure(state="disabled" if running or self.scan_in_progress else "normal")

    def start_connection(self) -> None:
        if self._is_running():
            return
        device = self.selected_device()
        if device is None or device.state != "device":
            messagebox.showwarning(APP_TITLE, "Önce 'hazır' durumundaki bir cihaz seçin.")
            return
        try:
            config = make_config()
            config["device_serial"] = device.serial
            self.stop_event = win32event.CreateEvent(None, 0, 0, None)
            self.supervisor = Supervisor(config, self.stop_event)
            handler = GuiQueueHandler(self.events)
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
            self.supervisor.logger.addHandler(handler)
            child_handler = GuiQueueHandler(self.events)
            child_handler.setFormatter(logging.Formatter("%(asctime)s GNIREHTET %(message)s", "%H:%M:%S"))
            self.supervisor.gnirehtet_logger.addHandler(child_handler)
        except Exception as error:
            messagebox.showerror(APP_TITLE, f"Bağlantı hazırlanamadı:\n{error}")
            return

        self.summary_var.set(f"{device.serial} için bağlantı başlatılıyor…")
        self._append_log(f"{device.display_name} seçildi.")

        def runner():
            error_text = None
            try:
                assert self.supervisor is not None
                self.supervisor.run()
            except Exception as error:
                error_text = str(error)
            finally:
                self.events.put(("supervisor_stopped", error_text))

        self.supervisor_thread = threading.Thread(target=runner, name="GnirehtetSupervisor", daemon=True)
        self.supervisor_thread.start()
        self._update_buttons()

    def stop_connection(self) -> None:
        if self.stop_event is not None and self._is_running():
            self.summary_var.set("Kontrollü biçimde durduruluyor…")
            self.stop_button.configure(state="disabled")
            win32event.SetEvent(self.stop_event)

    def _supervisor_stopped(self, error: str | None) -> None:
        if error:
            self._append_log(f"HATA Supervisor durdu: {error}")
            self.summary_var.set("Hata nedeniyle durdu")
            if not self.closing:
                messagebox.showerror(APP_TITLE, f"Bağlantı yöneticisi durdu:\n{error}")
        else:
            self.summary_var.set("Durduruldu")
        self.supervisor = None
        self.supervisor_thread = None
        self.stop_event = None
        self.relay_status_var.set("Durduruldu")
        self.client_status_var.set("Bağlı değil")
        self.pid_status_var.set("—")
        self._update_buttons()
        if self.closing:
            self.root.destroy()
        elif self.auto_scan_enabled:
            self.root.after(250, self.refresh_devices)

    def _update_runtime_status(self) -> None:
        supervisor = self.supervisor
        if supervisor and self._is_running():
            adb_state = supervisor.last_adb_state
            self.usb_status_var.set({"device": "Hazır", "unauthorized": "Yetki bekliyor", "offline": "Çevrimdışı", "absent": "Bağlı değil"}.get(adb_state, adb_state or "Kontrol ediliyor"))
            process = supervisor.relay_process
            relay_running = bool(process and process.poll() is None)
            relay_pid = process.pid if relay_running else None
            self.pid_status_var.set(str(relay_pid) if relay_pid else "—")
            listening = connected = False
            if relay_running:
                try:
                    listening, connected = supervisor._relay_network_state()
                except Exception:
                    pass
            self.relay_status_var.set("Dinliyor" if listening else ("Başlatılıyor" if relay_running else "Durduruldu"))
            self.client_status_var.set("Bağlı" if connected else "Bağlantı bekleniyor")
            if connected:
                self.summary_var.set("USB internet bağlantısı etkin")
        self.root.after(750, self._update_runtime_status)

    def _process_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "log":
                    self._append_log(event[1])
                elif kind == "devices":
                    self._apply_devices(event[1], event[2])
                elif kind == "supervisor_stopped":
                    self._supervisor_stopped(event[1])
        except queue.Empty:
            pass
        if not self.closing:
            self.root.after(100, self._process_events)

    def _auto_scan_tick(self) -> None:
        if self.closing:
            return
        if self.auto_scan_enabled and not self._is_running() and not self.scan_in_progress:
            self.refresh_devices()
        self.root.after(SCAN_INTERVAL_MS, self._auto_scan_tick)

    def open_logs(self) -> None:
        try:
            log_directory = Path(make_config()["log_directory"])
            log_directory.mkdir(parents=True, exist_ok=True)
            os.startfile(log_directory)
        except Exception as error:
            messagebox.showerror(APP_TITLE, f"Log klasörü açılamadı:\n{error}")

    def on_close(self) -> None:
        if self._is_running():
            if not messagebox.askyesno(APP_TITLE, "Bağlantı çalışıyor. Kontrollü biçimde durdurup çıkılsın mı?"):
                return
            self.closing = True
            self.stop_connection()
            self.summary_var.set("Kapatılmadan önce bağlantı durduruluyor…")
        else:
            self.root.destroy()


def main() -> int:
    try:
        config = make_config()
        if len(sys.argv) == 2 and sys.argv[1] == "--check":
            return check_runtime(config)
        if len(sys.argv) > 1:
            return 2
        root = Tk()
        GnirehtetGui(root)
        root.mainloop()
        return 0
    except Exception as error:
        try:
            messagebox.showerror(APP_TITLE, f"Uygulama başlatılamadı:\n{error}")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
