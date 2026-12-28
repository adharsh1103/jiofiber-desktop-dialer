"""Friendly step-by-step first-run setup wizard for non-technical users."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from ..config import AppSettings, SipCredentials
from ..google_contacts import import_contacts_file
from ..provisioner import JioFiberProvisioner, OtpChallenge, ProvisioningError
from ..router_discovery import RouterStatus, check_router


class SetupWizard(ctk.CTkToplevel):
    """Guided 4-step wizard: Welcome -> OTP -> Contacts -> Done."""

    def __init__(
        self,
        master: ctk.CTk,
        *,
        settings: AppSettings,
        db,
        bridge_available: bool,
        existing_creds: SipCredentials | None,
        on_provisioned: Callable[[SipCredentials], None],
        on_test_ring: Callable[[], None],
        on_contacts_changed: Callable[[], None],
        on_finish: Callable[[bool], None],
    ) -> None:
        super().__init__(master)
        self.settings = settings
        self.db = db
        self.bridge_available = bridge_available
        self.existing_creds = existing_creds
        self._on_provisioned = on_provisioned
        self._on_test_ring = on_test_ring
        self._on_contacts_changed = on_contacts_changed
        self._on_finish = on_finish

        self._provisioner = JioFiberProvisioner()
        self._challenge: OtpChallenge | None = None
        self._step = 0
        self._router_status: RouterStatus | None = None

        self.title("JioCalls Setup Wizard")
        self.geometry("500x480")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()

        self._header = ctk.CTkFrame(self, fg_color="transparent")
        self._header.pack(fill="x", padx=28, pady=(22, 6))
        self._step_lbl = ctk.CTkLabel(
            self._header,
            text="Step 1 of 4",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#2563EB", "#60A5FA"),
        )
        self._step_lbl.pack(anchor="w")

        self._progress = ctk.CTkProgressBar(self, height=6, corner_radius=3)
        self._progress.pack(fill="x", padx=28, pady=(0, 14))

        self._body = ctk.CTkFrame(
            self,
            corner_radius=14,
            fg_color=("#FFFFFF", "#1E293B"),
            border_width=1,
            border_color=("#E2E8F0", "#334155"),
        )
        self._body.pack(fill="both", expand=True, padx=28, pady=(0, 16))

        self._footer = ctk.CTkFrame(self, fg_color="transparent")
        self._footer.pack(fill="x", padx=28, pady=(0, 20))

        self._back_btn = ctk.CTkButton(
            self._footer,
            text="Back",
            width=96,
            height=36,
            fg_color="transparent",
            border_width=1,
            border_color=("#CBD5E1", "#475569"),
            text_color=("#334155", "#E2E8F0"),
            command=self._go_back,
        )
        self._back_btn.pack(side="left")

        self._next_btn = ctk.CTkButton(
            self._footer,
            text="Continue",
            width=130,
            height=36,
            fg_color="#0F5CE5",
            hover_color="#1D4ED8",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._go_next,
        )
        self._next_btn.pack(side="right")

        self._render_step()
        self.protocol("WM_DELETE_WINDOW", self._skip_and_close)

    def _clear_body(self) -> None:
        for w in self._body.winfo_children():
            w.destroy()

    def _render_step(self) -> None:
        self._clear_body()
        self._step_lbl.configure(text=f"Step {self._step + 1} of 4")
        self._progress.set((self._step + 1) / 4.0)
        self._back_btn.configure(state="normal" if self._step > 0 else "disabled")

        if self._step == 0:
            self._build_welcome()
        elif self._step == 1:
            self._build_otp_step()
        elif self._step == 2:
            self._build_contacts_step()
        else:
            self._build_finish_step()

    # --- Step 1: Welcome & System Check ---
    def _build_welcome(self) -> None:
        self._next_btn.configure(text="Next: Verify OTP", state="normal")
        ctk.CTkLabel(
            self._body,
            text="Welcome to JioCalls",
            font=ctk.CTkFont(size=22, weight="bold"),
            text_color=("#0F172A", "#F8FAFC"),
        ).pack(anchor="w", padx=22, pady=(22, 6))
        ctk.CTkLabel(
            self._body,
            text="Make and receive your JioFiber landline calls right on your laptop, with incoming ringing whenever your laptop is awake.",
            font=ctk.CTkFont(size=13),
            text_color=("#475569", "#CBD5E1"),
            wraplength=400,
            justify="left",
        ).pack(anchor="w", padx=22, pady=(0, 18))

        self._check_wifi_lbl = ctk.CTkLabel(self._body, text="⏳  Checking JioFiber Wi-Fi...", font=ctk.CTkFont(size=13))
        self._check_wifi_lbl.pack(anchor="w", padx=22, pady=4)

        bridge_txt = "✓  Calling engine ready" if self.bridge_available else "⚠  Calling engine missing (b2bua_msvc.exe)"
        bridge_color = ("#15803D", "#4ADE80") if self.bridge_available else ("#B45309", "#FBBF24")
        ctk.CTkLabel(self._body, text=bridge_txt, font=ctk.CTkFont(size=13), text_color=bridge_color).pack(
            anchor="w", padx=22, pady=4
        )

        self._gw_entry_frame = ctk.CTkFrame(self._body, fg_color="transparent")
        self._gw_entry_frame.pack(fill="x", padx=22, pady=(16, 0))
        ctk.CTkLabel(self._gw_entry_frame, text="JioFiber Router IP", font=ctk.CTkFont(size=12)).pack(anchor="w")
        self._gw_entry = ctk.CTkEntry(self._gw_entry_frame, height=34)
        self._gw_entry.insert(0, self.settings.gateway_ip or "192.168.29.1")
        self._gw_entry.pack(fill="x", pady=(4, 0))

        threading.Thread(target=self._probe_router_bg, daemon=True).start()

    def _safe_after(self, fn) -> None:
        try:
            if self.winfo_exists():
                self.after(0, fn)
        except Exception:
            pass

    def _probe_router_bg(self) -> None:
        status = check_router(self.settings.gateway_ip)
        self._router_status = status

        def update() -> None:
            if self._step != 0 or not self.winfo_exists():
                return
            self._gw_entry.delete(0, "end")
            self._gw_entry.insert(0, status.gateway_ip)
            if status.is_jiofiber:
                line = f" (Landline: {status.msisdn})" if status.msisdn else ""
                self._check_wifi_lbl.configure(
                    text=f"✓  JioFiber router detected at {status.gateway_ip}{line}",
                    text_color=("#15803D", "#4ADE80"),
                )
            elif status.https_8443_ok:
                self._check_wifi_lbl.configure(
                    text=f"✓  Router reachable at {status.gateway_ip}:8443",
                    text_color=("#15803D", "#4ADE80"),
                )
            else:
                self._check_wifi_lbl.configure(
                    text=f"⚠  Could not reach {status.gateway_ip} — connect to JioFiber Wi-Fi",
                    text_color=("#B45309", "#FBBF24"),
                )

        self._safe_after(update)

    # --- Step 2: OTP Verification ---
    def _build_otp_step(self) -> None:
        self._next_btn.configure(
            text="Next: Contacts",
            state="normal" if self.existing_creds else "disabled",
        )
        ctk.CTkLabel(
            self._body,
            text="Connect Your JioFiber Line",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=("#0F172A", "#F8FAFC"),
        ).pack(anchor="w", padx=22, pady=(20, 6))
        ctk.CTkLabel(
            self._body,
            text="Click Send OTP to receive a one-time code on your registered Jio mobile number. Your login is encrypted locally on this laptop only.",
            font=ctk.CTkFont(size=12),
            text_color=("#475569", "#CBD5E1"),
            wraplength=400,
            justify="left",
        ).pack(anchor="w", padx=22, pady=(0, 14))

        self._send_otp_btn = ctk.CTkButton(
            self._body,
            text="Send OTP to Registered Mobile",
            height=36,
            fg_color="#0F5CE5",
            hover_color="#1D4ED8",
            command=self._send_otp,
        )
        self._send_otp_btn.pack(fill="x", padx=22, pady=(0, 12))

        ctk.CTkLabel(self._body, text="Enter OTP", font=ctk.CTkFont(size=12)).pack(anchor="w", padx=22)
        otp_row = ctk.CTkFrame(self._body, fg_color="transparent")
        otp_row.pack(fill="x", padx=22, pady=(4, 10))
        self._otp_entry = ctk.CTkEntry(otp_row, height=36, placeholder_text="6-digit OTP")
        self._otp_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._verify_btn = ctk.CTkButton(
            otp_row,
            text="Verify OTP",
            width=110,
            height=36,
            fg_color="#16A34A",
            hover_color="#15803D",
            state="disabled",
            command=self._verify_otp,
        )
        self._verify_btn.pack(side="right")

        msg = (
            f"✓  Already connected: {self.existing_creds.landline_number or self.existing_creds.public_id}"
            if self.existing_creds
            else ""
        )
        self._otp_status_lbl = ctk.CTkLabel(
            self._body,
            text=msg,
            font=ctk.CTkFont(size=12),
            text_color=("#15803D", "#4ADE80"),
            wraplength=400,
            justify="left",
        )
        self._otp_status_lbl.pack(anchor="w", padx=22, pady=(6, 0))

    def _send_otp(self) -> None:
        gw = self.settings.gateway_ip or "192.168.29.1"
        self._send_otp_btn.configure(state="disabled", text="Requesting OTP...")
        self._otp_status_lbl.configure(text="Contacting your JioFiber router...", text_color=("#475569", "#CBD5E1"))

        def worker() -> None:
            try:
                challenge = self._provisioner.request_otp(gw)
            except ProvisioningError as exc:
                err = str(exc)
                self._safe_after(lambda e=err: self._on_otp_send_fail(e))
                return
            except Exception as exc:
                err = f"Unexpected error requesting OTP: {exc}"
                self._safe_after(lambda e=err: self._on_otp_send_fail(e))
                return
            self._safe_after(lambda c=challenge: self._on_otp_send_ok(c))

        threading.Thread(target=worker, daemon=True).start()

    def _on_otp_send_ok(self, challenge: OtpChallenge) -> None:
        self._challenge = challenge
        self._send_otp_btn.configure(state="normal", text="Resend OTP")
        self._verify_btn.configure(state="normal")
        target = f" ({challenge.masked_mobile})" if challenge.masked_mobile else ""
        self._otp_status_lbl.configure(
            text=f"OTP sent to your registered Jio mobile{target}. Enter it above and click Verify OTP.",
            text_color=("#15803D", "#4ADE80"),
        )
        self._otp_entry.focus_set()

    def _on_otp_send_fail(self, err: str) -> None:
        self._send_otp_btn.configure(state="normal", text="Send OTP to Registered Mobile")
        self._otp_status_lbl.configure(text=err, text_color=("#DC2626", "#F87171"))

    def _verify_otp(self) -> None:
        if self._challenge is None:
            return
        code = self._otp_entry.get().strip()
        if not code:
            self._otp_status_lbl.configure(text="Please type the OTP first.", text_color=("#DC2626", "#F87171"))
            return
        self._verify_btn.configure(state="disabled", text="Verifying...")
        challenge = self._challenge

        def worker() -> None:
            try:
                creds = self._provisioner.verify_otp_and_provision(challenge, code)
            except ProvisioningError as exc:
                err = str(exc)
                self._safe_after(lambda e=err: self._on_verify_fail(e))
                return
            except Exception as exc:
                err = f"Unexpected error verifying OTP: {exc}"
                self._safe_after(lambda e=err: self._on_verify_fail(e))
                return
            self._safe_after(lambda cr=creds: self._on_verify_ok(cr))

        threading.Thread(target=worker, daemon=True).start()

    def _on_verify_ok(self, creds: SipCredentials) -> None:
        self.existing_creds = creds
        self._verify_btn.configure(state="disabled", text="Verified ✓")
        self._otp_status_lbl.configure(
            text=f"✓  Success! Line {creds.landline_number or creds.public_id} is ready.",
            text_color=("#15803D", "#4ADE80"),
        )
        self._next_btn.configure(state="normal")
        self._on_provisioned(creds)

    def _on_verify_fail(self, err: str) -> None:
        self._verify_btn.configure(state="normal", text="Verify OTP")
        self._otp_status_lbl.configure(text=err, text_color=("#DC2626", "#F87171"))

    # --- Step 3: Contacts Import ---
    def _build_contacts_step(self) -> None:
        self._next_btn.configure(text="Next: Finish", state="normal")
        ctk.CTkLabel(
            self._body,
            text="Add Your Google Contacts",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=("#0F172A", "#F8FAFC"),
        ).pack(anchor="w", padx=22, pady=(20, 6))
        ctk.CTkLabel(
            self._body,
            text="Export your contacts from contacts.google.com (CSV or vCard) and import them in one click. You can also set up direct Google account sync later inside Settings.",
            font=ctk.CTkFont(size=12),
            text_color=("#475569", "#CBD5E1"),
            wraplength=400,
            justify="left",
        ).pack(anchor="w", padx=22, pady=(0, 16))

        ctk.CTkButton(
            self._body,
            text="Import Google Contacts (CSV / vCard)",
            height=40,
            fg_color="#0F5CE5",
            hover_color="#1D4ED8",
            command=self._import_csv,
        ).pack(fill="x", padx=22, pady=(0, 10))

        self._contacts_lbl = ctk.CTkLabel(
            self._body,
            text=f"Currently saved contacts: {self.db.contact_count()}",
            font=ctk.CTkFont(size=12),
            text_color=("#475569", "#CBD5E1"),
        )
        self._contacts_lbl.pack(anchor="w", padx=22, pady=(4, 0))

    def _import_csv(self) -> None:
        path_str = filedialog.askopenfilename(
            parent=self,
            title="Select Google Contacts export",
            filetypes=[("Contacts files", "*.csv *.vcf"), ("All files", "*.*")],
        )
        if not path_str:
            return
        try:
            added = import_contacts_file(Path(path_str), self.db)
            self._contacts_lbl.configure(
                text=f"✓  Imported {added} numbers! Total contacts: {self.db.contact_count()}",
                text_color=("#15803D", "#4ADE80"),
            )
            self._on_contacts_changed()
        except Exception as exc:
            self._contacts_lbl.configure(
                text=f"Could not import file: {exc}",
                text_color=("#DC2626", "#F87171"),
            )

    # --- Step 4: Test Ring & Auto-Start ---
    def _build_finish_step(self) -> None:
        self._next_btn.configure(text="Finish & Open", state="normal")
        ctk.CTkLabel(
            self._body,
            text="You're All Set!",
            font=ctk.CTkFont(size=22, weight="bold"),
            text_color=("#0F172A", "#F8FAFC"),
        ).pack(anchor="w", padx=22, pady=(22, 6))
        ctk.CTkLabel(
            self._body,
            text="JioCalls stays quietly in your Windows system tray and rings immediately whenever a call arrives and your laptop is awake.",
            font=ctk.CTkFont(size=13),
            text_color=("#475569", "#CBD5E1"),
            wraplength=400,
            justify="left",
        ).pack(anchor="w", padx=22, pady=(0, 18))

        self._autostart_var = ctk.BooleanVar(value=self.settings.auto_start)
        ctk.CTkCheckBox(
            self._body,
            text="Start JioCalls automatically with Windows (minimized to tray)",
            variable=self._autostart_var,
            font=ctk.CTkFont(size=13),
        ).pack(anchor="w", padx=22, pady=(0, 18))

        ctk.CTkButton(
            self._body,
            text="🔔  Test Incoming Ringtone",
            height=38,
            fg_color="transparent",
            border_width=1,
            border_color=("#2563EB", "#60A5FA"),
            text_color=("#1D4ED8", "#93C5FD"),
            command=self._on_test_ring,
        ).pack(fill="x", padx=22)

    def _go_back(self) -> None:
        if self._step > 0:
            self._step -= 1
            self._render_step()

    def _go_next(self) -> None:
        if self._step == 0:
            self.settings.gateway_ip = self._gw_entry.get().strip() or "192.168.29.1"
        if self._step < 3:
            self._step += 1
            self._render_step()
            return
        auto_start = bool(self._autostart_var.get()) if hasattr(self, "_autostart_var") else True
        self._on_finish(auto_start)
        self.destroy()

    def _skip_and_close(self) -> None:
        self.destroy()
