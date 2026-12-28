"""Google Contacts support: CSV/vCard import (1-click offline) + optional live OAuth2 sync."""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from datetime import datetime
from pathlib import Path

from . import paths
from .call_log import LocalDatabase
from .config import dpapi_protect, dpapi_unprotect

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/contacts.readonly"]


def _split_google_multi(val: str) -> list[str]:
    return [part.strip() for part in val.split(":::") if part.strip()]


def parse_google_csv(text: str) -> list[tuple[str, str, str, str]]:
    """Parse a Google Contacts CSV export into (name, phone, email, 'csv') tuples."""
    if not text:
        return []
    # Strip UTF-8 BOM if present.
    cleaned = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        return []

    results: list[tuple[str, str, str, str]] = []
    for row in reader:
        name = (
            row.get("Name")
            or " ".join(
                p.strip()
                for p in (row.get("First Name", ""), row.get("Middle Name", ""), row.get("Last Name", ""))
                if p and p.strip()
            )
            or row.get("Given Name", "")
            or row.get("Organization Name", "")
        ).strip()

        email = ""
        for k, v in row.items():
            if not k or not v:
                continue
            low = k.lower()
            if "e-mail" in low and "value" in low:
                emails = _split_google_multi(v)
                if emails:
                    email = emails[0]
                    break

        phones: list[str] = []
        for k, v in row.items():
            if not k or not v:
                continue
            low = k.lower()
            if "phone" in low and ("value" in low or low == "phone"):
                phones.extend(_split_google_multi(v))

        for phone in phones:
            results.append((name or phone, phone, email, "csv"))
    return results


def parse_vcard(text: str) -> list[tuple[str, str, str, str]]:
    """Parse a vCard (.vcf) file into (name, phone, email, 'vcard') tuples."""
    if not text:
        return []
    # Unfold folded vCard lines (CRLF/LF followed by space or tab).
    unfolded = re.sub(r"\r?\n[ \t]", "", text)
    cards = re.split(r"BEGIN:VCARD", unfolded, flags=re.IGNORECASE)
    results: list[tuple[str, str, str, str]] = []

    for card in cards[1:]:
        name = ""
        email = ""
        phones: list[str] = []
        for line in card.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            key_part, val = line.split(":", 1)
            key = key_part.split(";", 1)[0].upper()
            val = val.strip()
            if not val:
                continue
            if key == "FN" and not name:
                name = val.replace("\\,", ",").replace("\\;", ";")
            elif key == "N" and not name:
                parts = [p.strip() for p in val.split(";")]
                last = parts[0] if len(parts) > 0 else ""
                first = parts[1] if len(parts) > 1 else ""
                middle = parts[2] if len(parts) > 2 else ""
                assembled = " ".join(p for p in (first, middle, last) if p)
                if assembled:
                    name = assembled
            elif key == "EMAIL" and not email:
                email = val
            elif key == "TEL":
                phone = re.sub(r"^tel:", "", val, flags=re.IGNORECASE).strip()
                if phone:
                    phones.append(phone)
        for phone in phones:
            results.append((name or phone, phone, email, "vcard"))
    return results


def _decode_contacts_bytes(raw_bytes: bytes) -> str:
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_bytes.decode("utf-16", errors="replace")
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw_bytes.decode("latin-1", errors="replace")


def import_contacts_file(file_path: Path, db: LocalDatabase) -> int:
    """Import Google CSV or vCard (.vcf) file into the local SQLite database."""
    raw_bytes = file_path.read_bytes()
    text = _decode_contacts_bytes(raw_bytes)
    suffix = file_path.suffix.lower()
    if suffix == ".vcf":
        items = parse_vcard(text)
    else:
        items = parse_google_csv(text)
        if not items and "BEGIN:VCARD" in text.upper():
            items = parse_vcard(text)
    return db.bulk_upsert_contacts(items)


def has_google_client_secret() -> bool:
    return paths.google_client_secret_file().exists()


def is_google_connected() -> bool:
    return paths.google_token_file().exists()


def save_google_client_secret(source_path: Path) -> None:
    """Validate and copy a user-provided Google OAuth Desktop client_secret JSON."""
    data = json.loads(source_path.read_text(encoding="utf-8"))
    if "installed" not in data and "web" not in data:
        raise ValueError("This file does not look like a Google OAuth client secret JSON.")
    target = paths.google_client_secret_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2), encoding="utf-8")


def disconnect_google() -> None:
    tok = paths.google_token_file()
    if tok.exists():
        tok.unlink()


def sync_google_contacts(db: LocalDatabase) -> tuple[int, str]:
    """Run OAuth2 (if needed) and sync read-only contacts from Google People API.

    Returns (imported_count, timestamp_str).
    """
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    secret_file = paths.google_client_secret_file()
    token_file = paths.google_token_file()

    creds: Credentials | None = None
    if token_file.exists():
        try:
            raw_json = dpapi_unprotect(token_file.read_bytes()).decode("utf-8")
            creds = Credentials.from_authorized_user_info(json.loads(raw_json), SCOPES)
        except Exception as exc:
            log.warning("Stored Google token invalid, re-authorizing: %s", exc)
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not secret_file.exists():
                raise FileNotFoundError(
                    "To sync directly with Google, first select your Google OAuth "
                    "Desktop client_secret.json file in Settings — or use the 1-click "
                    "Google CSV / vCard import right next to it (no setup needed!)."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(secret_file), SCOPES)
            creds = flow.run_local_server(port=0, prompt="consent")
        token_file.write_bytes(dpapi_protect(creds.to_json().encode("utf-8")))

    service = build("people", "v1", credentials=creds, cache_discovery=False)
    items: list[tuple[str, str, str, str]] = []
    page_token: str | None = None
    while True:
        resp = (
            service.people()
            .connections()
            .list(
                resourceName="people/me",
                pageSize=500,
                personFields="names,phoneNumbers,emailAddresses",
                pageToken=page_token,
            )
            .execute()
        )
        for person in resp.get("connections", []):
            names = person.get("names", [])
            display_name = names[0].get("displayName", "") if names else ""
            emails = person.get("emailAddresses", [])
            email = emails[0].get("value", "") if emails else ""
            for ph in person.get("phoneNumbers", []):
                val = str(ph.get("value", "")).strip()
                if val:
                    items.append((display_name or val, val, email, "google"))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    count = db.bulk_upsert_contacts(items)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    return count, ts
