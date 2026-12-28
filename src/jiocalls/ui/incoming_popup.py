"""Always-on-top incoming call popup anchored at the bottom-right corner."""

from __future__ import annotations

from collections.abc import Callable

import customtkinter as ctk


class IncomingCallPopup(ctk.CTkToplevel):
    """Compact floating Answer / Decline card shown whenever a call arrives."""

    def __init__(
        self,
        master: ctk.CTk,
        *,
        caller_name: str,
        caller_number: str,
        on_answer: Callable[[], None],
        on_decline: Callable[[], None],
    ) -> None:
        super().__init__(master)
        self._on_answer = on_answer
        self._on_decline = on_decline

        self.title("Incoming Call")
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.resizable(False, False)

        width, height = 340, 152
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = max(12, sw - width - 22)
        y = max(12, sh - height - 62)
        self.geometry(f"{width}x{height}+{x}+{y}")

        card = ctk.CTkFrame(
            self,
            corner_radius=16,
            border_width=2,
            border_color=("#2563EB", "#3B82F6"),
            fg_color=("#FFFFFF", "#1E293B"),
        )
        card.pack(fill="both", expand=True, padx=2, pady=2)

        badge = ctk.CTkLabel(
            card,
            text="●  Incoming JioFiber Call",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#16A34A", "#4ADE80"),
        )
        badge.pack(anchor="w", padx=18, pady=(14, 2))

        title_text = caller_name.strip() or caller_number.strip() or "Unknown Caller"
        name_lbl = ctk.CTkLabel(
            card,
            text=title_text,
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=("#0F172A", "#F8FAFC"),
            anchor="w",
        )
        name_lbl.pack(fill="x", padx=18)

        sub_text = caller_number if caller_name and caller_name != caller_number else "Press Enter to answer · Esc to decline"
        num_lbl = ctk.CTkLabel(
            card,
            text=sub_text,
            font=ctk.CTkFont(size=12),
            text_color=("#64748B", "#94A3B8"),
            anchor="w",
        )
        num_lbl.pack(fill="x", padx=18, pady=(0, 12))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))
        btn_row.grid_columnconfigure((0, 1), weight=1, uniform="btns")

        decline_btn = ctk.CTkButton(
            btn_row,
            text="Decline",
            height=38,
            corner_radius=10,
            fg_color="#DC2626",
            hover_color="#B91C1C",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._decline,
        )
        decline_btn.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        answer_btn = ctk.CTkButton(
            btn_row,
            text="Answer",
            height=38,
            corner_radius=10,
            fg_color="#16A34A",
            hover_color="#15803D",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._answer,
        )
        answer_btn.grid(row=0, column=1, padx=(6, 0), sticky="ew")

        self.bind("<Return>", lambda _e: self._answer())
        self.bind("<Escape>", lambda _e: self._decline())
        self.update_idletasks()
        self.deiconify()
        self.attributes("-topmost", True)
        self.lift()
        self.focus_force()

    def _answer(self) -> None:
        self._on_answer()

    def _decline(self) -> None:
        self._on_decline()
