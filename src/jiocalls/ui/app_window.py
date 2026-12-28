"""Main JioCalls desktop window with Light/Dark/System theme and 4 simple tabs."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import __version__, paths
from ..call_log import LocalDatabase, format_phone_for_dial
from ..config import AppSettings, SipCredentials
from ..google_contacts import (
    disconnect_google,
    has_google_client_secret,
    import_contacts_file,
    is_google_connected,
    save_google_client_secret,
    sync_google_contacts,
)
from ..rtp_audio import list_audio_devices


def _fmt_duration(sec: int) -> str:
    if sec <= 0:
        return "—"
    mins, rem = divmod(sec, 60)
    if mins >= 60:
        hrs, mins = divmod(mins, 60)
        return f"{hrs}:{mins:02d}:{rem:02d}"
    return f"{mins}:{rem:02d}"


def _fmt_time(ts: float) -> str:
    dt = datetime.fromtimestamp(ts)
    today = datetime.now().date()
    if dt.date() == today:
        return dt.strftime("Today, %I:%M %p")
    return dt.strftime("%d %b, %I:%M %p")


class AddContactDialog(ctk.CTkToplevel):
    """Simple modal dialog to add a contact manually."""

    def __init__(self, master: ctk.CTk, on_save: Callable[[str, str, str], None]) -> None:
        super().__init__(master)
        self._on_save = on_save
        self.title("Add Contact")
        self.geometry("360x260")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()

        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.pack(fill="both", expand=True, padx=22, pady=18)

        ctk.CTkLabel(frame, text="Name", font=ctk.CTkFont(size=12)).pack(anchor="w")
        self._name = ctk.CTkEntry(frame, height=34, placeholder_text="e.g. Mom")
        self._name.pack(fill="x", pady=(2, 10))

        ctk.CTkLabel(frame, text="Phone Number", font=ctk.CTkFont(size=12)).pack(anchor="w")
        self._phone = ctk.CTkEntry(frame, height=34, placeholder_text="e.g. +91 98765 43210")
        self._phone.pack(fill="x", pady=(2, 10))

        ctk.CTkLabel(frame, text="Email (optional)", font=ctk.CTkFont(size=12)).pack(anchor="w")
        self._email = ctk.CTkEntry(frame, height=34, placeholder_text="optional")
        self._email.pack(fill="x", pady=(2, 16))

        ctk.CTkButton(
            frame,
            text="Save Contact",
            height=36,
            fg_color="#0F5CE5",
            hover_color="#1D4ED8",
            command=self._save,
        ).pack(fill="x")
        self._name.focus_set()

    def _save(self) -> None:
        name = self._name.get().strip()
        phone = self._phone.get().strip()
        if not phone:
            messagebox.showwarning("Missing Number", "Please enter a phone number.", parent=self)
            return
        self._on_save(name or phone, phone, self._email.get().strip())
        self.destroy()


class MainWindow(ctk.CTk):
    """Simple, friendly, theme-aware desktop dialer window."""

    def __init__(
        self,
        *,
        settings: AppSettings,
        db: LocalDatabase,
        on_dial: Callable[[str], None],
        on_hangup: Callable[[], None],
        on_toggle_mute: Callable[[], bool],
        on_toggle_hold: Callable[[], bool],
        on_send_dtmf: Callable[[str], None],
        on_theme_change: Callable[[str], None],
        on_settings_changed: Callable[[AppSettings], None],
        on_open_wizard: Callable[[], None],
        on_reconnect: Callable[[], None],
        on_test_ring: Callable[[], None],
        on_close_to_tray: Callable[[], None],
    ) -> None:
        super().__init__()
        self.settings = settings
        self.db = db
        self._on_dial = on_dial
        self._on_hangup = on_hangup
        self._on_toggle_mute = on_toggle_mute
        self._on_toggle_hold = on_toggle_hold
        self._on_send_dtmf = on_send_dtmf
        self._on_theme_change = on_theme_change
        self._on_settings_changed = on_settings_changed
        self._on_open_wizard = on_open_wizard
        self._on_reconnect = on_reconnect
        self._on_test_ring = on_test_ring
        self._on_close_to_tray = on_close_to_tray

        self._active_call_started: float | None = None
        self._active_call_connected = False
        self._timer_job: str | None = None
        self._current_creds: SipCredentials | None = None

        self.title("JioCalls")
        self.geometry("430x650")
        self.minsize(390, 580)
        icon = paths.asset_path("app.ico")
        if icon.exists():
            try:
                self.iconbitmap(str(icon))
            except Exception:
                pass

        self.protocol("WM_DELETE_WINDOW", self._on_close_to_tray)

        self._build_topbar()
        self._build_tabs()
        self._build_dial_tab()
        self._build_contacts_tab()
        self._build_recents_tab()
        self._build_settings_tab()
        self._switch_tab("Dial")

    # ------------------------------------------------------------------
    # Top bar & segmented nav
    # ------------------------------------------------------------------

    def _build_topbar(self) -> None:
        bar = ctk.CTkFrame(
            self,
            corner_radius=0,
            height=62,
            fg_color=("#FFFFFF", "#0F172A"),
            border_width=0,
        )
        bar.pack(fill="x")
        bar.pack_propagate(False)

        left = ctk.CTkFrame(bar, fg_color="transparent")
        left.pack(side="left", padx=18, pady=10)

        ctk.CTkLabel(
            left,
            text="JioCalls",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=("#0F172A", "#F8FAFC"),
        ).pack(anchor="w")

        self._status_lbl = ctk.CTkLabel(
            left,
            text="●  Starting...",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#CA8A04", "#FACC15"),
        )
        self._status_lbl.pack(anchor="w")

        self._theme_btn = ctk.CTkButton(
            bar,
            text=self._theme_button_label(),
            width=82,
            height=30,
            corner_radius=15,
            fg_color=("#F1F5F9", "#1E293B"),
            hover_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            font=ctk.CTkFont(size=12),
            command=self._cycle_theme,
        )
        self._theme_btn.pack(side="right", padx=16)

    def _theme_button_label(self) -> str:
        t = self.settings.theme
        if t == "light":
            return "☀  Light"
        if t == "dark":
            return "🌙  Dark"
        return "◐  Auto"

    def _cycle_theme(self) -> None:
        order = ["light", "dark", "system"]
        cur = self.settings.theme if self.settings.theme in order else "system"
        nxt = order[(order.index(cur) + 1) % len(order)]
        self.settings.theme = nxt
        self._theme_btn.configure(text=self._theme_button_label())
        if hasattr(self, "_theme_seg"):
            self._theme_seg.set(nxt.capitalize())
        self._on_theme_change(nxt)

    def _build_tabs(self) -> None:
        nav_wrap = ctk.CTkFrame(self, fg_color="transparent")
        nav_wrap.pack(fill="x", padx=16, pady=(10, 8))

        self._nav = ctk.CTkSegmentedButton(
            nav_wrap,
            values=["Dial", "Contacts", "Recents", "Settings"],
            height=36,
            corner_radius=10,
            selected_color="#0F5CE5",
            selected_hover_color="#1D4ED8",
            unselected_color=("#E2E8F0", "#1E293B"),
            text_color=("#0F172A", "#F8FAFC"),
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._switch_tab,
        )
        self._nav.pack(fill="x")

        self._pages: dict[str, ctk.CTkFrame] = {}
        for name in ("Dial", "Contacts", "Recents", "Settings"):
            page = ctk.CTkFrame(self, fg_color="transparent")
            self._pages[name] = page

    def _switch_tab(self, name: str) -> None:
        self._nav.set(name)
        for k, page in self._pages.items():
            if k == name:
                page.pack(fill="both", expand=True, padx=16, pady=(0, 14))
            else:
                page.pack_forget()
        if name == "Contacts":
            self.refresh_contacts()
        elif name == "Recents":
            self.refresh_recents()
        elif name == "Settings":
            self._refresh_settings_labels()

    # ------------------------------------------------------------------
    # Tab 1: Dialer & In-Call Panel
    # ------------------------------------------------------------------

    def _build_dial_tab(self) -> None:
        page = self._pages["Dial"]

        card = ctk.CTkFrame(
            page,
            corner_radius=18,
            fg_color=("#FFFFFF", "#1E293B"),
            border_width=1,
            border_color=("#E2E8F0", "#334155"),
        )
        card.pack(fill="both", expand=True)

        # Number display
        self._dial_entry = ctk.CTkEntry(
            card,
            height=54,
            font=ctk.CTkFont(size=24, weight="bold"),
            justify="center",
            placeholder_text="Enter number",
            corner_radius=12,
            border_width=1,
            border_color=("#CBD5E1", "#334155"),
        )
        self._dial_entry.pack(fill="x", padx=20, pady=(20, 4))
        self._dial_entry.bind("<Return>", lambda _e: self._handle_call_click())
        self._dial_entry.bind("<KeyRelease>", lambda _e: self._update_dial_match())

        self._dial_match_lbl = ctk.CTkLabel(
            card,
            text="",
            font=ctk.CTkFont(size=12),
            text_color=("#2563EB", "#60A5FA"),
            height=20,
        )
        self._dial_match_lbl.pack()

        # Active call banner (hidden when idle)
        self._call_banner = ctk.CTkFrame(
            card,
            corner_radius=12,
            fg_color=("#EFF6FF", "#0F172A"),
            border_width=1,
            border_color=("#BFDBFE", "#1E40AF"),
        )
        self._call_state_lbl = ctk.CTkLabel(
            self._call_banner,
            text="",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=("#1D4ED8", "#93C5FD"),
        )
        self._call_state_lbl.pack(pady=(8, 0))
        self._call_timer_lbl = ctk.CTkLabel(
            self._call_banner,
            text="00:00",
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color=("#0F172A", "#F8FAFC"),
        )
        self._call_timer_lbl.pack(pady=(0, 8))

        ctrl_row = ctk.CTkFrame(self._call_banner, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=12, pady=(0, 10))
        ctrl_row.grid_columnconfigure((0, 1), weight=1)
        self._mute_btn = ctk.CTkButton(
            ctrl_row,
            text="Mute",
            height=32,
            corner_radius=8,
            fg_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            command=self._handle_mute,
        )
        self._mute_btn.grid(row=0, column=0, padx=(0, 5), sticky="ew")
        self._hold_btn = ctk.CTkButton(
            ctrl_row,
            text="Hold",
            height=32,
            corner_radius=8,
            fg_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            command=self._handle_hold,
        )
        self._hold_btn.grid(row=0, column=1, padx=(5, 0), sticky="ew")

        # 3x4 Keypad
        pad = ctk.CTkFrame(card, fg_color="transparent")
        pad.pack(fill="both", expand=True, padx=26, pady=(6, 10))
        self._pad_frame = pad
        pad.grid_columnconfigure((0, 1, 2), weight=1, uniform="kp")
        pad.grid_rowconfigure((0, 1, 2, 3), weight=1, uniform="kp")

        keys = [
            ("1", ""), ("2", "ABC"), ("3", "DEF"),
            ("4", "GHI"), ("5", "JKL"), ("6", "MNO"),
            ("7", "PQRS"), ("8", "TUV"), ("9", "WXYZ"),
            ("*", ""), ("0", "+"), ("#", ""),
        ]
        for idx, (digit, sub) in enumerate(keys):
            r, c = divmod(idx, 3)
            label = f"{digit}\n{sub}" if sub else digit
            btn = ctk.CTkButton(
                pad,
                text=label,
                corner_radius=14,
                font=ctk.CTkFont(size=18 if not sub else 16, weight="bold"),
                fg_color=("#F1F5F9", "#0F172A"),
                hover_color=("#E2E8F0", "#334155"),
                text_color=("#0F172A", "#F8FAFC"),
                command=lambda d=digit: self._press_digit(d),
            )
            btn.grid(row=r, column=c, padx=7, pady=6, sticky="nsew")

        # Bottom action bar: Clear / Call / Backspace
        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.pack(fill="x", padx=26, pady=(0, 20))
        actions.grid_columnconfigure((0, 1, 2), weight=1, uniform="act")

        ctk.CTkButton(
            actions,
            text="Clear",
            height=48,
            corner_radius=24,
            fg_color="transparent",
            hover_color=("#F1F5F9", "#334155"),
            text_color=("#64748B", "#94A3B8"),
            command=self._clear_number,
        ).grid(row=0, column=0, padx=6, sticky="ew")

        self._call_btn = ctk.CTkButton(
            actions,
            text="Call",
            height=48,
            corner_radius=24,
            fg_color="#16A34A",
            hover_color="#15803D",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._handle_call_click,
        )
        self._call_btn.grid(row=0, column=1, padx=6, sticky="ew")

        ctk.CTkButton(
            actions,
            text="⌫",
            height=48,
            corner_radius=24,
            fg_color="transparent",
            hover_color=("#F1F5F9", "#334155"),
            text_color=("#64748B", "#94A3B8"),
            font=ctk.CTkFont(size=20),
            command=self._backspace,
        ).grid(row=0, column=2, padx=6, sticky="ew")

    def _press_digit(self, digit: str) -> None:
        if self._active_call_connected:
            self._on_send_dtmf(digit)
        self._dial_entry.insert("end", digit)
        self._update_dial_match()

    def _backspace(self) -> None:
        val = self._dial_entry.get()
        if val:
            self._dial_entry.delete(len(val) - 1, "end")
            self._update_dial_match()

    def _clear_number(self) -> None:
        self._dial_entry.delete(0, "end")
        self._dial_match_lbl.configure(text="")

    def _update_dial_match(self) -> None:
        val = self._dial_entry.get().strip()
        if len(val) < 3:
            self._dial_match_lbl.configure(text="")
            return
        name = self.db.lookup_name(val)
        self._dial_match_lbl.configure(text=f"📇 {name}" if name else "")

    def _handle_call_click(self) -> None:
        if self._active_call_started is not None:
            self._on_hangup()
            return
        raw = self._dial_entry.get().strip()
        num = format_phone_for_dial(raw, self.settings.country_prefix)
        if not num:
            return
        self._on_dial(num)

    def _handle_mute(self) -> None:
        muted = self._on_toggle_mute()
        self._mute_btn.configure(
            text="Unmute" if muted else "Mute",
            fg_color=("#DC2626", "#DC2626") if muted else ("#E2E8F0", "#334155"),
            text_color="#FFFFFF" if muted else ("#0F172A", "#F8FAFC"),
        )

    def _handle_hold(self) -> None:
        held = self._on_toggle_hold()
        self._hold_btn.configure(
            text="Resume" if held else "Hold",
            fg_color=("#CA8A04", "#CA8A04") if held else ("#E2E8F0", "#334155"),
            text_color="#FFFFFF" if held else ("#0F172A", "#F8FAFC"),
        )

    # ------------------------------------------------------------------
    # Tab 2: Contacts (Google CSV/vCard + OAuth sync)
    # ------------------------------------------------------------------

    def _build_contacts_tab(self) -> None:
        page = self._pages["Contacts"]

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", pady=(0, 8))

        self._contact_search = ctk.CTkEntry(top, height=36, placeholder_text="Search name or number...")
        self._contact_search.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._contact_search.bind("<KeyRelease>", lambda _e: self.refresh_contacts())

        ctk.CTkButton(
            top,
            text="+ Add",
            width=66,
            height=36,
            fg_color="#0F5CE5",
            hover_color="#1D4ED8",
            command=self._open_add_contact,
        ).pack(side="right")

        btn_bar = ctk.CTkFrame(page, fg_color="transparent")
        btn_bar.pack(fill="x", pady=(0, 8))
        btn_bar.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkButton(
            btn_bar,
            text="Import CSV / vCard",
            height=32,
            fg_color=("#E2E8F0", "#1E293B"),
            hover_color=("#CBD5E1", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            command=self._import_contacts_dialog,
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")

        ctk.CTkButton(
            btn_bar,
            text="Sync Google",
            height=32,
            fg_color=("#E2E8F0", "#1E293B"),
            hover_color=("#CBD5E1", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            command=self._sync_google_clicked,
        ).grid(row=0, column=1, padx=(4, 0), sticky="ew")

        self._contacts_info_lbl = ctk.CTkLabel(
            page,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=("#64748B", "#94A3B8"),
            anchor="w",
        )
        self._contacts_info_lbl.pack(fill="x", pady=(0, 4))

        self._contacts_list = ctk.CTkScrollableFrame(
            page,
            corner_radius=14,
            fg_color=("#FFFFFF", "#1E293B"),
            border_width=1,
            border_color=("#E2E8F0", "#334155"),
        )
        self._contacts_list.pack(fill="both", expand=True)

    def refresh_contacts(self) -> None:
        if not hasattr(self, "_contacts_list"):
            return
        for w in self._contacts_list.winfo_children():
            w.destroy()
        query = self._contact_search.get().strip()
        contacts = self.db.search_contacts(query, limit=200)
        total = self.db.contact_count()
        self._contacts_info_lbl.configure(
            text=f"{len(contacts)} shown · {total} saved total"
        )
        if not contacts:
            ctk.CTkLabel(
                self._contacts_list,
                text="No contacts yet.\nImport your Google Contacts CSV / vCard\nor click + Add above.",
                font=ctk.CTkFont(size=13),
                text_color=("#64748B", "#94A3B8"),
                justify="center",
            ).pack(pady=48)
            return

        for c in contacts:
            row = ctk.CTkFrame(self._contacts_list, fg_color=("#F8FAFC", "#0F172A"), corner_radius=10)
            row.pack(fill="x", padx=6, pady=4)
            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=12, pady=8)
            ctk.CTkLabel(
                info,
                text=c.name,
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=("#0F172A", "#F8FAFC"),
                anchor="w",
            ).pack(fill="x")
            ctk.CTkLabel(
                info,
                text=c.phone,
                font=ctk.CTkFont(size=12),
                text_color=("#64748B", "#94A3B8"),
                anchor="w",
            ).pack(fill="x")
            ctk.CTkButton(
                row,
                text="Call",
                width=58,
                height=30,
                corner_radius=8,
                fg_color="#16A34A",
                hover_color="#15803D",
                text_color="#FFFFFF",
                command=lambda p=c.phone: self._dial_from_list(p),
            ).pack(side="right", padx=10)

    def _dial_from_list(self, phone: str) -> None:
        num = format_phone_for_dial(phone, self.settings.country_prefix)
        if not num:
            return
        self._dial_entry.delete(0, "end")
        self._dial_entry.insert(0, num)
        self._update_dial_match()
        self._switch_tab("Dial")
        self._on_dial(num)

    def _open_add_contact(self) -> None:
        def save(name: str, phone: str, email: str) -> None:
            self.db.upsert_contact(name, phone, email=email, source="manual")
            self.refresh_contacts()

        AddContactDialog(self, on_save=save)

    def _import_contacts_dialog(self) -> None:
        path_str = filedialog.askopenfilename(
            parent=self,
            title="Select Google Contacts CSV or vCard",
            filetypes=[("Contacts files", "*.csv *.vcf"), ("All files", "*.*")],
        )
        if not path_str:
            return
        try:
            count = import_contacts_file(Path(path_str), self.db)
            self.refresh_contacts()
            messagebox.showinfo(
                "Contacts Imported",
                f"Imported {count} phone number(s) into JioCalls.",
                parent=self,
            )
        except Exception as exc:
            messagebox.showerror("Import Failed", f"Could not read contacts file:\n{exc}", parent=self)

    def _sync_google_clicked(self) -> None:
        if not has_google_client_secret() and not is_google_connected():
            answer = messagebox.askyesno(
                "Connect Google Account",
                "For direct Google sign-in sync, you can choose your Google OAuth Desktop "
                "client_secret.json file (free from Google Cloud Console).\n\n"
                "Tip: For instant 1-click setup without Google Cloud, export your contacts "
                "from contacts.google.com and click 'Import CSV / vCard'.\n\n"
                "Do you want to select a client_secret.json file now?",
                parent=self,
            )
            if answer:
                self._pick_google_secret()
            return

        self._contacts_info_lbl.configure(text="Syncing with Google Contacts...")

        def worker() -> None:
            try:
                count, ts = sync_google_contacts(self.db)
            except Exception as exc:
                err_msg = str(exc)
                self.after(
                    0,
                    lambda msg=err_msg: (
                        self._contacts_info_lbl.configure(text="Google sync failed."),
                        messagebox.showerror("Google Sync Error", msg, parent=self),
                    ),
                )
                return
            self.settings.google_last_sync = ts
            self._on_settings_changed(self.settings)
            self.after(
                0,
                lambda c=count: (
                    self.refresh_contacts(),
                    self._refresh_settings_labels(),
                    messagebox.showinfo(
                        "Google Sync Complete",
                        f"Synced {c} phone number(s) from Google Contacts.",
                        parent=self,
                    ),
                ),
            )

        threading.Thread(target=worker, daemon=True).start()

    def _pick_google_secret(self) -> None:
        path_str = filedialog.askopenfilename(
            parent=self,
            title="Select Google OAuth client_secret.json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path_str:
            return
        try:
            save_google_client_secret(Path(path_str))
            self._refresh_settings_labels()
            messagebox.showinfo(
                "Google Config Saved",
                "Saved! Click 'Sync Google' to sign in via your browser.",
                parent=self,
            )
        except Exception as exc:
            messagebox.showerror("Invalid File", str(exc), parent=self)

    # ------------------------------------------------------------------
    # Tab 3: Recents
    # ------------------------------------------------------------------

    def _build_recents_tab(self) -> None:
        page = self._pages["Recents"]
        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            top,
            text="Recent Calls",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=("#0F172A", "#F8FAFC"),
        ).pack(side="left")
        ctk.CTkButton(
            top,
            text="Clear",
            width=64,
            height=28,
            fg_color="transparent",
            hover_color=("#E2E8F0", "#334155"),
            text_color=("#64748B", "#94A3B8"),
            command=self._clear_recents,
        ).pack(side="right")

        self._recents_list = ctk.CTkScrollableFrame(
            page,
            corner_radius=14,
            fg_color=("#FFFFFF", "#1E293B"),
            border_width=1,
            border_color=("#E2E8F0", "#334155"),
        )
        self._recents_list.pack(fill="both", expand=True)

    def refresh_recents(self) -> None:
        if not hasattr(self, "_recents_list"):
            return
        for w in self._recents_list.winfo_children():
            w.destroy()
        records = self.db.list_calls(limit=100)
        if not records:
            ctk.CTkLabel(
                self._recents_list,
                text="No calls yet.",
                font=ctk.CTkFont(size=13),
                text_color=("#64748B", "#94A3B8"),
            ).pack(pady=48)
            return

        icon_map = {
            "incoming": ("↙", ("#16A34A", "#4ADE80")),
            "outgoing": ("↗", ("#2563EB", "#60A5FA")),
            "missed": ("↙", ("#DC2626", "#F87171")),
        }
        for rec in records:
            arrow, color = icon_map.get(rec.direction, ("•", ("#64748B", "#94A3B8")))
            row = ctk.CTkFrame(self._recents_list, fg_color=("#F8FAFC", "#0F172A"), corner_radius=10)
            row.pack(fill="x", padx=6, pady=4)
            ctk.CTkLabel(row, text=arrow, font=ctk.CTkFont(size=16, weight="bold"), text_color=color, width=28).pack(
                side="left", padx=(8, 0)
            )
            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=8, pady=8)
            ctk.CTkLabel(
                info,
                text=rec.display_name or rec.number,
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=("#0F172A", "#F8FAFC"),
                anchor="w",
            ).pack(fill="x")
            sub = f"{_fmt_time(rec.started_at)} · {_fmt_duration(rec.duration_sec)}"
            ctk.CTkLabel(
                info,
                text=sub,
                font=ctk.CTkFont(size=11),
                text_color=("#64748B", "#94A3B8"),
                anchor="w",
            ).pack(fill="x")
            ctk.CTkButton(
                row,
                text="Call",
                width=54,
                height=28,
                corner_radius=8,
                fg_color="#16A34A",
                hover_color="#15803D",
                text_color="#FFFFFF",
                command=lambda p=rec.number: self._dial_from_list(p),
            ).pack(side="right", padx=10)

    def _clear_recents(self) -> None:
        if messagebox.askyesno("Clear History", "Delete all recent call records?", parent=self):
            self.db.clear_calls()
            self.refresh_recents()

    # ------------------------------------------------------------------
    # Tab 4: Settings
    # ------------------------------------------------------------------

    def _build_settings_tab(self) -> None:
        scroll = ctk.CTkScrollableFrame(self._pages["Settings"], fg_color="transparent")
        scroll.pack(fill="both", expand=True)

        def section(title: str) -> ctk.CTkFrame:
            box = ctk.CTkFrame(
                scroll,
                corner_radius=14,
                fg_color=("#FFFFFF", "#1E293B"),
                border_width=1,
                border_color=("#E2E8F0", "#334155"),
            )
            box.pack(fill="x", pady=(0, 12))
            ctk.CTkLabel(
                box,
                text=title,
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=("#0F172A", "#F8FAFC"),
            ).pack(anchor="w", padx=16, pady=(12, 6))
            return box

        # Appearance
        s_theme = section("Appearance")
        self._theme_seg = ctk.CTkSegmentedButton(
            s_theme,
            values=["Light", "Dark", "System"],
            selected_color="#0F5CE5",
            command=self._apply_theme_from_seg,
        )
        self._theme_seg.set(self.settings.theme.capitalize())
        self._theme_seg.pack(fill="x", padx=16, pady=(0, 14))

        # Startup
        s_start = section("Startup & Incoming Ring")
        self._auto_start_var = ctk.BooleanVar(value=self.settings.auto_start)
        ctk.CTkSwitch(
            s_start,
            text="Start with Windows (minimized to tray)",
            variable=self._auto_start_var,
            command=self._save_inline_settings,
        ).pack(anchor="w", padx=16, pady=4)

        self._ring_var = ctk.BooleanVar(value=self.settings.ring_enabled)
        ctk.CTkSwitch(
            s_start,
            text="Ring when laptop is awake",
            variable=self._ring_var,
            command=self._save_inline_settings,
        ).pack(anchor="w", padx=16, pady=4)

        ctk.CTkLabel(s_start, text="Ringtone volume", font=ctk.CTkFont(size=12)).pack(anchor="w", padx=16, pady=(8, 0))
        self._vol_slider = ctk.CTkSlider(s_start, from_=0.0, to=1.0, command=self._on_volume_slide)
        self._vol_slider.set(self.settings.ring_volume)
        self._vol_slider.pack(fill="x", padx=16, pady=(4, 10))

        ctk.CTkButton(
            s_start,
            text="Test Ringtone",
            height=32,
            fg_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            command=self._on_test_ring,
        ).pack(fill="x", padx=16, pady=(0, 14))

        # Audio devices
        s_audio = section("Audio Devices")
        in_devs, out_devs = list_audio_devices()
        in_vals = ["System Default"] + in_devs
        out_vals = ["System Default"] + out_devs

        ctk.CTkLabel(s_audio, text="Microphone", font=ctk.CTkFont(size=12)).pack(anchor="w", padx=16)
        self._mic_menu = ctk.CTkOptionMenu(s_audio, values=in_vals, command=lambda _v: self._save_inline_settings())
        self._mic_menu.set(self.settings.audio_input_name or "System Default")
        self._mic_menu.pack(fill="x", padx=16, pady=(2, 8))

        ctk.CTkLabel(s_audio, text="Speaker / Ringtone Output", font=ctk.CTkFont(size=12)).pack(anchor="w", padx=16)
        self._spk_menu = ctk.CTkOptionMenu(s_audio, values=out_vals, command=lambda _v: self._save_inline_settings())
        self._spk_menu.set(self.settings.audio_output_name or "System Default")
        self._spk_menu.pack(fill="x", padx=16, pady=(2, 10))

        self._spk_gain_lbl = ctk.CTkLabel(
            s_audio,
            text=f"Call speaker boost: {int(self.settings.speaker_gain * 100)}%",
            font=ctk.CTkFont(size=12),
        )
        self._spk_gain_lbl.pack(anchor="w", padx=16)
        self._spk_gain_slider = ctk.CTkSlider(
            s_audio, from_=1.0, to=4.0, number_of_steps=30, command=self._on_speaker_gain_slide
        )
        self._spk_gain_slider.set(self.settings.speaker_gain)
        self._spk_gain_slider.pack(fill="x", padx=16, pady=(2, 8))

        self._mic_gain_lbl = ctk.CTkLabel(
            s_audio,
            text=f"Microphone boost: {int(self.settings.mic_gain * 100)}%",
            font=ctk.CTkFont(size=12),
        )
        self._mic_gain_lbl.pack(anchor="w", padx=16)
        self._mic_gain_slider = ctk.CTkSlider(
            s_audio, from_=0.5, to=3.0, number_of_steps=25, command=self._on_mic_gain_slide
        )
        self._mic_gain_slider.set(self.settings.mic_gain)
        self._mic_gain_slider.pack(fill="x", padx=16, pady=(2, 14))

        # JioFiber Line
        s_line = section("JioFiber Line")
        self._line_info_lbl = ctk.CTkLabel(
            s_line,
            text="Not configured yet",
            font=ctk.CTkFont(size=12),
            text_color=("#475569", "#CBD5E1"),
            justify="left",
        )
        self._line_info_lbl.pack(anchor="w", padx=16, pady=(0, 10))
        row = ctk.CTkFrame(s_line, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 14))
        row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            row,
            text="Setup / Re-enter OTP",
            height=34,
            fg_color="#0F5CE5",
            hover_color="#1D4ED8",
            command=self._on_open_wizard,
        ).grid(row=0, column=0, padx=(0, 5), sticky="ew")
        ctk.CTkButton(
            row,
            text="Reconnect",
            height=34,
            fg_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            command=self._on_reconnect,
        ).grid(row=0, column=1, padx=(5, 0), sticky="ew")

        # Google Contacts
        s_google = section("Google Contacts")
        self._google_status_lbl = ctk.CTkLabel(
            s_google,
            text="",
            font=ctk.CTkFont(size=12),
            text_color=("#475569", "#CBD5E1"),
            wraplength=340,
            justify="left",
        )
        self._google_status_lbl.pack(anchor="w", padx=16, pady=(0, 8))
        g_row = ctk.CTkFrame(s_google, fg_color="transparent")
        g_row.pack(fill="x", padx=16, pady=(0, 8))
        g_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            g_row,
            text="Import CSV / vCard",
            height=32,
            fg_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            command=self._import_contacts_dialog,
        ).grid(row=0, column=0, padx=(0, 5), sticky="ew")
        ctk.CTkButton(
            g_row,
            text="Set Google JSON",
            height=32,
            fg_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
            command=self._pick_google_secret,
        ).grid(row=0, column=1, padx=(5, 0), sticky="ew")

        self._google_disconnect_btn = ctk.CTkButton(
            s_google,
            text="Disconnect Google Account",
            height=30,
            fg_color="transparent",
            hover_color=("#FEE2E2", "#450A0A"),
            text_color=("#DC2626", "#F87171"),
            command=self._disconnect_google_clicked,
        )
        self._google_disconnect_btn.pack(fill="x", padx=16, pady=(0, 6))

        ctk.CTkButton(
            s_google,
            text="How to Export / Connect Google Contacts",
            height=28,
            fg_color="transparent",
            hover_color=("#E2E8F0", "#334155"),
            text_color=("#2563EB", "#60A5FA"),
            command=self._show_google_help,
        ).pack(fill="x", padx=16, pady=(0, 12))

        ctk.CTkLabel(
            scroll,
            text=f"JioCalls v{__version__} · Credentials encrypted with Windows DPAPI",
            font=ctk.CTkFont(size=11),
            text_color=("#64748B", "#94A3B8"),
        ).pack(pady=(2, 10))

    def _apply_theme_from_seg(self, value: str) -> None:
        t = value.lower()
        self.settings.theme = t
        self._theme_btn.configure(text=self._theme_button_label())
        self._on_theme_change(t)

    def _on_volume_slide(self, value: float) -> None:
        self.settings.ring_volume = float(value)
        self._on_settings_changed(self.settings)

    def _on_speaker_gain_slide(self, value: float) -> None:
        self.settings.speaker_gain = float(value)
        self._spk_gain_lbl.configure(text=f"Call speaker boost: {int(self.settings.speaker_gain * 100)}%")
        self._on_settings_changed(self.settings)

    def _on_mic_gain_slide(self, value: float) -> None:
        self.settings.mic_gain = float(value)
        self._mic_gain_lbl.configure(text=f"Microphone boost: {int(self.settings.mic_gain * 100)}%")
        self._on_settings_changed(self.settings)

    def _save_inline_settings(self) -> None:
        self.settings.auto_start = bool(self._auto_start_var.get())
        self.settings.ring_enabled = bool(self._ring_var.get())
        mic = self._mic_menu.get()
        spk = self._spk_menu.get()
        self.settings.audio_input_name = "" if mic == "System Default" else mic
        self.settings.audio_output_name = "" if spk == "System Default" else spk
        self._on_settings_changed(self.settings)

    def _disconnect_google_clicked(self) -> None:
        disconnect_google()
        self.settings.google_last_sync = ""
        self._on_settings_changed(self.settings)
        self._refresh_settings_labels()

    def _show_google_help(self) -> None:
        messagebox.showinfo(
            "Google Contacts Guide",
            "Option 1 — Easiest (1 minute, no setup):\n"
            "1. Open contacts.google.com in your browser.\n"
            "2. Click 'Export' on the left menu.\n"
            "3. Choose 'Google CSV' (or 'vCard') and download.\n"
            "4. Click 'Import CSV / vCard' in JioCalls.\n\n"
            "Option 2 — Direct Google Sign-In Sync:\n"
            "1. Open console.cloud.google.com and enable 'People API'.\n"
            "2. Create an OAuth Client ID (type: Desktop app) and download the JSON.\n"
            "3. Click 'Set Google JSON' here, then 'Sync Google' in the Contacts tab.",
            parent=self,
        )

    def _refresh_settings_labels(self) -> None:
        if not hasattr(self, "_line_info_lbl"):
            return
        if self._current_creds:
            line = self._current_creds.landline_number or self._current_creds.public_id
            self._line_info_lbl.configure(
                text=f"Line: {line}\nRouter: {self._current_creds.registrar_host}:{self._current_creds.registrar_port}"
            )
        else:
            self._line_info_lbl.configure(text="Not set up yet. Click 'Setup / Re-enter OTP' to connect.")

        if is_google_connected():
            last = self.settings.google_last_sync or "never"
            self._google_status_lbl.configure(text=f"Connected to Google Contacts (Last sync: {last})")
            self._google_disconnect_btn.configure(state="normal")
        elif has_google_client_secret():
            self._google_status_lbl.configure(text="OAuth JSON saved. Click 'Sync Google' in Contacts tab to sign in.")
            self._google_disconnect_btn.configure(state="disabled")
        else:
            self._google_status_lbl.configure(
                text="Easiest: Export from contacts.google.com and click 'Import CSV / vCard'."
            )
            self._google_disconnect_btn.configure(state="disabled")

    # ------------------------------------------------------------------
    # State updates pushed from main controller
    # ------------------------------------------------------------------

    def set_credentials_info(self, creds: SipCredentials | None) -> None:
        self._current_creds = creds
        self._refresh_settings_labels()

    def set_status(self, key: str, message: str) -> None:
        colors = {
            "online": ("#15803D", "#4ADE80"),
            "connecting": ("#CA8A04", "#FACC15"),
            "incall": ("#1D4ED8", "#60A5FA"),
            "offline": ("#DC2626", "#F87171"),
        }
        self._status_lbl.configure(text=f"●  {message}", text_color=colors.get(key, colors["offline"]))

    def set_call_active(self, peer_label: str, state: str, started_at: float) -> None:
        self._active_call_started = started_at
        self._active_call_connected = state == "connected"
        self._call_banner.pack(fill="x", padx=20, pady=(4, 4), before=self._pad_frame)
        labels = {
            "calling_out": f"Calling {peer_label}...",
            "ringing_out": f"Ringing {peer_label}...",
            "ringing_in": f"Incoming: {peer_label}",
            "connected": f"In call with {peer_label}",
        }
        self._call_state_lbl.configure(text=labels.get(state, peer_label))
        self._call_btn.configure(text="Hang Up", fg_color="#DC2626", hover_color="#B91C1C")
        self._tick_timer()

    def set_call_idle(self) -> None:
        self._active_call_started = None
        self._active_call_connected = False
        if self._timer_job is not None:
            try:
                self.after_cancel(self._timer_job)
            except Exception:
                pass
            self._timer_job = None
        self._call_banner.pack_forget()
        self._call_btn.configure(text="Call", fg_color="#16A34A", hover_color="#15803D")
        self._mute_btn.configure(
            text="Mute",
            fg_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
        )
        self._hold_btn.configure(
            text="Hold",
            fg_color=("#E2E8F0", "#334155"),
            text_color=("#0F172A", "#F8FAFC"),
        )

    def _tick_timer(self) -> None:
        if self._active_call_started is None:
            return
        if self._active_call_connected:
            elapsed = max(0, int(time.time() - self._active_call_started))
            self._call_timer_lbl.configure(text=_fmt_duration(elapsed))
        else:
            self._call_timer_lbl.configure(text="...")
        self._timer_job = self.after(500, self._tick_timer)

    def show_window(self) -> None:
        self.deiconify()
        self.lift()
        self.focus_force()
