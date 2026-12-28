"""Local SQLite store for call history and contacts."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import paths


def normalize_phone(number: str) -> str:
    """Normalize a phone number to its trailing comparable digits."""
    if not number:
        return ""
    digits = re.sub(r"\D+", "", number)
    if len(digits) > 10:
        return digits[-10:]
    return digits


def format_phone_for_dial(number: str, country_prefix: str = "+91") -> str:
    """Clean a contact number or typed input for SIP dialing."""
    raw = number.strip()
    if not raw:
        return ""
    has_plus = raw.startswith("+")
    digits = re.sub(r"\D+", "", raw)
    if not digits:
        return ""
    if has_plus:
        return f"+{digits}"
    # Preserve short codes, landlines starting with 0, or 10-digit mobiles cleanly.
    if len(digits) == 10 and country_prefix:
        return f"{country_prefix}{digits}"
    return digits


@dataclass
class Contact:
    id: int | None
    name: str
    phone: str
    normalized_phone: str
    email: str = ""
    source: str = "manual"  # "manual" | "csv" | "vcard" | "google"


@dataclass
class CallRecord:
    id: int | None
    direction: str  # "incoming" | "outgoing" | "missed"
    number: str
    display_name: str
    started_at: float
    duration_sec: int = 0


class LocalDatabase:
    """Thread-safe SQLite database for contacts and call history."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.path = db_path or paths.contacts_db_file()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS contacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    normalized_phone TEXT NOT NULL,
                    email TEXT DEFAULT '',
                    source TEXT DEFAULT 'manual',
                    UNIQUE(normalized_phone, name)
                );
                CREATE INDEX IF NOT EXISTS idx_contacts_norm
                    ON contacts(normalized_phone);

                CREATE TABLE IF NOT EXISTS call_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    direction TEXT NOT NULL,
                    number TEXT NOT NULL,
                    display_name TEXT DEFAULT '',
                    started_at REAL NOT NULL,
                    duration_sec INTEGER DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_call_log_time
                    ON call_log(started_at DESC);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert_contact(
        self,
        name: str,
        phone: str,
        email: str = "",
        source: str = "manual",
    ) -> bool:
        clean_name = name.strip() or phone.strip()
        clean_phone = phone.strip()
        norm = normalize_phone(clean_phone)
        if not norm:
            return False
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO contacts(name, phone, normalized_phone, email, source)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(normalized_phone, name) DO UPDATE SET
                    phone = excluded.phone,
                    email = CASE WHEN excluded.email != '' THEN excluded.email ELSE contacts.email END,
                    source = excluded.source
                """,
                (clean_name, clean_phone, norm, email.strip(), source),
            )
            self._conn.commit()
        return True

    def bulk_upsert_contacts(self, items: list[tuple[str, str, str, str]]) -> int:
        """Insert/update list of (name, phone, email, source). Returns valid count."""
        rows = []
        for name, phone, email, source in items:
            clean_phone = phone.strip()
            norm = normalize_phone(clean_phone)
            if not norm:
                continue
            rows.append((name.strip() or clean_phone, clean_phone, norm, email.strip(), source))
        if not rows:
            return 0
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO contacts(name, phone, normalized_phone, email, source)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(normalized_phone, name) DO UPDATE SET
                    phone = excluded.phone,
                    email = CASE WHEN excluded.email != '' THEN excluded.email ELSE contacts.email END,
                    source = excluded.source
                """,
                rows,
            )
            self._conn.commit()
        return len(rows)

    def delete_contact(self, contact_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
            self._conn.commit()

    def search_contacts(self, query: str = "", limit: int = 200) -> list[Contact]:
        q = query.strip()
        with self._lock:
            if not q:
                cur = self._conn.execute(
                    "SELECT * FROM contacts ORDER BY name COLLATE NOCASE LIMIT ?",
                    (limit,),
                )
            else:
                like = f"%{q}%"
                norm_q = normalize_phone(q)
                if norm_q:
                    cur = self._conn.execute(
                        """
                        SELECT * FROM contacts
                        WHERE name LIKE ? OR phone LIKE ? OR normalized_phone LIKE ? OR email LIKE ?
                        ORDER BY name COLLATE NOCASE LIMIT ?
                        """,
                        (like, like, f"%{norm_q}%", like, limit),
                    )
                else:
                    cur = self._conn.execute(
                        """
                        SELECT * FROM contacts
                        WHERE name LIKE ? OR phone LIKE ? OR email LIKE ?
                        ORDER BY name COLLATE NOCASE LIMIT ?
                        """,
                        (like, like, like, limit),
                    )
            return [
                Contact(
                    id=r["id"],
                    name=r["name"],
                    phone=r["phone"],
                    normalized_phone=r["normalized_phone"],
                    email=r["email"],
                    source=r["source"],
                )
                for r in cur.fetchall()
            ]

    def lookup_name(self, number: str) -> str:
        norm = normalize_phone(number)
        if not norm:
            return ""
        with self._lock:
            cur = self._conn.execute(
                "SELECT name FROM contacts WHERE normalized_phone = ? ORDER BY id LIMIT 1",
                (norm,),
            )
            row = cur.fetchone()
            return str(row["name"]) if row else ""

    def contact_count(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) AS cnt FROM contacts")
            return int(cur.fetchone()["cnt"])

    def add_call(
        self,
        direction: str,
        number: str,
        display_name: str = "",
        duration_sec: int = 0,
        started_at: float | None = None,
    ) -> int:
        name = display_name.strip() or self.lookup_name(number) or number
        ts = started_at if started_at is not None else time.time()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO call_log(direction, number, display_name, started_at, duration_sec)
                VALUES (?, ?, ?, ?, ?)
                """,
                (direction, number, name, ts, int(max(0, duration_sec))),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_calls(self, limit: int = 100) -> list[CallRecord]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM call_log ORDER BY started_at DESC LIMIT ?",
                (limit,),
            )
            return [
                CallRecord(
                    id=r["id"],
                    direction=r["direction"],
                    number=r["number"],
                    display_name=r["display_name"],
                    started_at=r["started_at"],
                    duration_sec=r["duration_sec"],
                )
                for r in cur.fetchall()
            ]

    def clear_calls(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM call_log")
            self._conn.commit()
