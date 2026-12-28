"""Automated smoke test instantiating every JioCalls UI screen in both themes."""

import tempfile
from pathlib import Path

import customtkinter as ctk

from jiocalls.call_log import LocalDatabase
from jiocalls.config import AppSettings
from jiocalls.ui.app_window import AddContactDialog, MainWindow
from jiocalls.ui.incoming_popup import IncomingCallPopup
from jiocalls.ui.setup_wizard import SetupWizard


def test_all_ui_screens_light_and_dark():
    with tempfile.TemporaryDirectory() as tmp:
        db = LocalDatabase(Path(tmp) / "ui_test.db")
        db.upsert_contact("Test User", "+919000000001")
        db.add_call("incoming", "+919000000001", duration_sec=15)

        for mode in ("dark", "light"):
            ctk.set_appearance_mode(mode)
            settings = AppSettings(theme=mode)
            win = MainWindow(
                settings=settings,
                db=db,
                on_dial=lambda _n: None,
                on_hangup=lambda: None,
                on_toggle_mute=lambda: False,
                on_toggle_hold=lambda: False,
                on_send_dtmf=lambda _d: None,
                on_theme_change=lambda _t: None,
                on_settings_changed=lambda _s: None,
                on_open_wizard=lambda: None,
                on_reconnect=lambda: None,
                on_test_ring=lambda: None,
                on_close_to_tray=lambda: None,
            )
            win.withdraw()
            for tab in ("Dial", "Contacts", "Recents", "Settings"):
                win._switch_tab(tab)
            win.set_call_active("Test User", "connected", 1000.0)
            win.set_call_idle()

            dlg = AddContactDialog(win, on_save=lambda _n, _p, _e: None)
            dlg.destroy()

            popup = IncomingCallPopup(
                win,
                caller_name="Test User",
                caller_number="+919000000001",
                on_answer=lambda: None,
                on_decline=lambda: None,
            )
            popup.destroy()

            wiz = SetupWizard(
                win,
                settings=settings,
                db=db,
                bridge_available=True,
                existing_creds=None,
                on_provisioned=lambda _c: None,
                on_test_ring=lambda: None,
                on_contacts_changed=lambda: None,
                on_finish=lambda _a: None,
            )
            for step in (0, 1, 2, 3):
                wiz._step = step
                wiz._render_step()
            wiz.destroy()
            win.destroy()

        db.close()
