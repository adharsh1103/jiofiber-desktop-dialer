"""JioCalls application entry point and thread-safe controller."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from tkinter import messagebox

import customtkinter as ctk

from . import autostart, paths
from .bridge_manager import BridgeManager
from .call_log import LocalDatabase
from .config import AppSettings, CredentialStore, SettingsStore, SipCredentials
from .power_monitor import WindowsPowerMonitor
from .ring_manager import RingManager
from .router_discovery import check_router
from .sip_client import ActiveCall, LocalSipClient
from .ui.app_window import MainWindow
from .ui.incoming_popup import IncomingCallPopup
from .ui.setup_wizard import SetupWizard
from .ui.tray_icon import TrayIconController

log = logging.getLogger("jiocalls")

_MUTEX_HANDLE = None


def _setup_logging() -> None:
    log_file = paths.logs_dir() / "jiocalls.log"
    handler = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def _acquire_single_instance_mutex() -> bool:
    global _MUTEX_HANDLE
    try:
        import win32api  # type: ignore[import-untyped]
        import win32event  # type: ignore[import-untyped]
        import winerror  # type: ignore[import-untyped]

        handle = win32event.CreateMutex(None, False, "Local\\JioCallsSingleInstance")
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            return False
        _MUTEX_HANDLE = handle
        return True
    except ImportError:
        return True


class JioCallsApp:
    """Coordinates UI, tray, bridge, SIP UA, ringtone, power watcher, and storage."""

    def __init__(self, start_minimized: bool = False) -> None:
        self.start_minimized = start_minimized
        self.settings_store = SettingsStore()
        self.cred_store = CredentialStore()
        self.settings: AppSettings = self.settings_store.load()
        self.creds: SipCredentials | None = self.cred_store.load()
        self.db = LocalDatabase()

        self._ui_queue: queue.Queue = queue.Queue()
        self._popup: IncomingCallPopup | None = None
        self._wizard: SetupWizard | None = None
        self._quitting = False

        # Apply appearance mode BEFORE creating windows.
        ctk.set_appearance_mode(self.settings.theme)
        ctk.set_default_color_theme("blue")

        self.ringer = RingManager()
        self._apply_ring_settings()

        self.bridge = BridgeManager(
            on_status=lambda s, m: self._post(self._on_bridge_status, s, m),
            on_reauth_required=lambda m: self._post(self._on_reauth_required, m),
        )
        self.sip = LocalSipClient(
            proxy_host="127.0.0.1",
            proxy_port=self.settings.local_sip_port,
            local_rtp_port=self.settings.local_rtp_port,
            input_device=self.settings.audio_input_name,
            output_device=self.settings.audio_output_name,
            speaker_gain=self.settings.speaker_gain,
            mic_gain=self.settings.mic_gain,
            on_registered=lambda ok, m: self._post(self._on_sip_registered, ok, m),
            on_incoming_call=lambda call: self._post(self._on_incoming_call, call),
            on_call_state=lambda call: self._post(self._on_call_state, call),
            on_call_ended=lambda call, r: self._post(self._on_call_ended, call, r),
        )
        self.power = WindowsPowerMonitor(
            on_suspend=lambda: self._post(self._on_system_suspend),
            on_resume=lambda: self._post(self._on_system_resume),
        )
        self.tray = TrayIconController(
            on_open=lambda: self._post(self.window.show_window),
            on_test_ring=lambda: self._post(self._test_ring),
            on_reconnect=lambda: self._post(self._reconnect_all),
            on_toggle_ring=lambda: self._post(self._toggle_ring_mute),
            on_quit=lambda: self._post(self.quit),
            is_ring_enabled=lambda: self.settings.ring_enabled,
        )

        self.window = MainWindow(
            settings=self.settings,
            db=self.db,
            on_dial=self._dial,
            on_hangup=self._hangup,
            on_toggle_mute=self.sip.toggle_mute,
            on_toggle_hold=self.sip.toggle_hold,
            on_send_dtmf=self.sip.send_dtmf,
            on_theme_change=self._apply_theme,
            on_settings_changed=self._on_settings_changed,
            on_open_wizard=self.open_wizard,
            on_reconnect=self._reconnect_all,
            on_test_ring=self._test_ring,
            on_close_to_tray=self._minimize_to_tray,
        )
        self.window.set_credentials_info(self.creds)
        self.window.report_callback_exception = lambda exc, val, tb: log.error(
            "Tk callback exception", exc_info=(exc, val, tb)
        )

        # Ensure login auto-start matches user setting (defaults to ON).
        if self.settings.onboarding_completed:
            autostart.set_autostart(self.settings.auto_start, minimized=self.settings.start_minimized)

    def _post(self, fn, *args, **kwargs) -> None:
        self._ui_queue.put((fn, args, kwargs))

    def _drain_queue(self) -> None:
        while not self._ui_queue.empty():
            try:
                fn, args, kwargs = self._ui_queue.get_nowait()
                fn(*args, **kwargs)
            except Exception:
                log.exception("UI queue task failed")
        if not self._quitting:
            self.window.after(80, self._drain_queue)

    def run(self) -> None:
        self.tray.start()
        self.power.start()
        self._drain_queue()

        if self.start_minimized and self.settings.onboarding_completed and self.creds is not None:
            self.window.withdraw()

        if self.creds is not None:
            self._start_telephony()
        else:
            self._set_status("offline", "Setup needed")
            if not self.start_minimized:
                self.window.after(300, self.open_wizard)

        self.window.mainloop()

    def _apply_ring_settings(self) -> None:
        self.ringer.enabled = self.settings.ring_enabled
        self.ringer.volume = self.settings.ring_volume
        self.ringer.output_device = self.settings.audio_output_name
        self.ringer.custom_wav = self.settings.custom_ringtone

    def _apply_theme(self, theme: str) -> None:
        ctk.set_appearance_mode(theme)
        self.settings.theme = theme
        self.settings_store.save(self.settings)

    def _on_settings_changed(self, settings: AppSettings) -> None:
        self.settings = settings
        self.settings_store.save(settings)
        self._apply_ring_settings()
        self.sip.set_audio_devices(settings.audio_input_name, settings.audio_output_name)
        self.sip.set_audio_gains(settings.speaker_gain, settings.mic_gain)
        autostart.set_autostart(settings.auto_start, minimized=settings.start_minimized)

    def _set_status(self, key: str, msg: str) -> None:
        self.window.set_status(key, msg)
        self.tray.update_status(key, msg)

    def _start_telephony(self) -> None:
        if self.creds is None:
            self._set_status("offline", "Setup needed")
            return
        if not self.bridge.is_available():
            self._set_status("offline", "Engine missing")
            return
        self._set_status("connecting", "Connecting...")
        creds = self.creds
        port = self.settings.local_sip_port

        def worker() -> None:
            ok = self.bridge.start(creds, local_sip_port=port)
            if ok:
                time.sleep(0.8)
                self._post(self._ensure_sip_started)

        threading.Thread(target=worker, daemon=True, name="telephony-start").start()

    def _ensure_sip_started(self) -> None:
        try:
            self.sip.start()
        except Exception as exc:
            log.error("Failed to start local SIP client: %s", exc)
            self._set_status("offline", "Local SIP error")

    def _reconnect_all(self) -> None:
        if self.creds is None:
            self.open_wizard()
            return
        self._set_status("connecting", "Reconnecting...")
        creds = self.creds
        port = self.settings.local_sip_port

        def worker() -> None:
            # Refresh gateway IP in case DHCP/router changed.
            status = check_router(creds.registrar_host, timeout=2.5)
            if status.gateway_ip and status.is_jiofiber:
                creds.registrar_host = status.gateway_ip
            self.bridge.restart(creds, local_sip_port=port)
            time.sleep(1.0)
            self._post(self._ensure_sip_started)
            self._post(self.sip.register)

        threading.Thread(target=worker, daemon=True, name="telephony-reconnect").start()

    # ------------------------------------------------------------------
    # Event handlers (executed on Tk main thread)
    # ------------------------------------------------------------------

    def _on_bridge_status(self, state: str, message: str) -> None:
        if state == "registered":
            self._set_status("online", "Online · Ready")
        elif state == "starting":
            self._set_status("connecting", "Connecting...")
        elif state == "reauth":
            self._set_status("offline", "OTP needed")
        elif state == "error":
            self._set_status("offline", message[:38])

    def _on_reauth_required(self, detail: str) -> None:
        self.tray.notify("JioCalls — Action Needed", detail)
        self.window.show_window()
        self.open_wizard()

    def _on_sip_registered(self, ok: bool, _msg: str) -> None:
        if ok and self.bridge.state in ("registered", "starting"):
            if self.bridge.state == "registered":
                self._set_status("online", "Online · Ready")
            else:
                self._set_status("connecting", "Line registering...")

    def _on_incoming_call(self, call: ActiveCall) -> None:
        if call.peer_number.strip().lower() in ("", "b2bua", "unknown", "100", "anonymous"):
            real_caller = self.bridge.consume_incoming_caller()
            if real_caller:
                call.peer_number = real_caller
        name = self.db.lookup_name(call.peer_number)
        label = name or call.peer_number
        self._set_status("incall", f"Ringing: {label}")
        self.ringer.start_ring(once=False)
        self.tray.notify("Incoming JioFiber Call", f"{label}" + (f" ({call.peer_number})" if name else ""))
        self._close_popup()
        self._popup = IncomingCallPopup(
            self.window,
            caller_name=name,
            caller_number=call.peer_number,
            on_answer=self._answer_incoming,
            on_decline=self._decline_incoming,
        )

    def _answer_incoming(self) -> None:
        self.ringer.stop_ring()
        self._close_popup()
        self.sip.answer()
        self.window.show_window()

    def _decline_incoming(self) -> None:
        self.ringer.stop_ring()
        self._close_popup()
        self.sip.decline()

    def _close_popup(self) -> None:
        if self._popup is not None:
            try:
                self._popup.destroy()
            except Exception:
                pass
            self._popup = None

    def _on_call_state(self, call: ActiveCall) -> None:
        name = self.db.lookup_name(call.peer_number)
        label = name or call.peer_number
        if call.direction == "outgoing" and call.state == "ringing_out":
            self.ringer.start_ringback()
        elif call.state == "connected":
            self.ringer.stop_ring()
        start_ts = call.answered_at if call.answered_at > 0 else call.started_at
        self.window.set_call_active(label, call.state, start_ts)
        self._set_status("incall", f"In call: {label}" if call.state == "connected" else f"Calling {label}...")

    def _on_call_ended(self, call: ActiveCall, reason: str) -> None:
        self.ringer.stop_ring()
        self._close_popup()
        self.window.set_call_idle()
        duration = int(max(0, time.time() - call.answered_at)) if call.answered_at > 0 else 0
        if call.direction == "incoming" and call.answered_at <= 0:
            direction = "missed"
        else:
            direction = call.direction
        self.db.add_call(direction, call.peer_number, duration_sec=duration, started_at=call.started_at)
        self.window.refresh_recents()
        if self.bridge.state == "registered":
            self._set_status("online", "Online · Ready")
        else:
            self._set_status("connecting", reason)

    def _dial(self, number: str) -> None:
        if self.creds is None:
            self.open_wizard()
            return
        self._ensure_sip_started()
        call = self.sip.dial(number)
        if call is None:
            messagebox.showinfo("Busy", "A call is already in progress.", parent=self.window)

    def _hangup(self) -> None:
        self.ringer.stop_ring()
        self._close_popup()
        self.sip.hangup()

    def _test_ring(self) -> None:
        self.ringer.start_ring(once=True)

    def _toggle_ring_mute(self) -> None:
        self.settings.ring_enabled = not self.settings.ring_enabled
        self.settings_store.save(self.settings)
        self._apply_ring_settings()

    def _on_system_suspend(self) -> None:
        log.info("Laptop entering sleep; pausing ringer/connection.")
        self.ringer.stop_ring()
        self._set_status("connecting", "Sleeping...")

    def _on_system_resume(self) -> None:
        log.info("Laptop woke from sleep; reconnecting JioFiber line.")
        if self.creds is not None:
            self.window.after(2500, self._reconnect_all)

    def open_wizard(self) -> None:
        if self._wizard is not None and self._wizard.winfo_exists():
            self._wizard.lift()
            return
        self._wizard = SetupWizard(
            self.window,
            settings=self.settings,
            db=self.db,
            bridge_available=self.bridge.is_available(),
            existing_creds=self.creds,
            on_provisioned=self._on_wizard_provisioned,
            on_test_ring=self._test_ring,
            on_contacts_changed=self.window.refresh_contacts,
            on_finish=self._on_wizard_finish,
        )

    def _on_wizard_provisioned(self, creds: SipCredentials) -> None:
        self.creds = creds
        self.cred_store.save(creds)
        self.settings.gateway_ip = creds.registrar_host
        self.settings_store.save(self.settings)
        self.window.set_credentials_info(creds)
        self._reconnect_all()

    def _on_wizard_finish(self, auto_start: bool) -> None:
        self.settings.auto_start = auto_start
        self.settings.onboarding_completed = True
        self.settings_store.save(self.settings)
        autostart.set_autostart(auto_start, minimized=self.settings.start_minimized)
        self.window.show_window()

    def _minimize_to_tray(self) -> None:
        self.window.withdraw()
        self.tray.notify(
            "JioCalls is still running",
            "Minimized to system tray so incoming calls keep ringing.",
        )

    def quit(self) -> None:
        self._quitting = True
        self.ringer.stop_ring()
        self._close_popup()
        self.power.stop()
        self.sip.stop()
        self.bridge.stop()
        self.tray.stop()
        self.db.close()
        try:
            self.window.destroy()
        except Exception:
            pass


def main() -> None:
    _setup_logging()
    if not _acquire_single_instance_mutex():
        return
    start_minimized = "--minimized" in sys.argv
    app = JioCallsApp(start_minimized=start_minimized)
    app.run()


if __name__ == "__main__":
    main()
