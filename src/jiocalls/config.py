"""Persistent settings (JSON) and DPAPI-encrypted credential storage."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from . import paths

log = logging.getLogger(__name__)


try:
    import win32crypt  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - non-Windows fallback
    win32crypt = None


def dpapi_protect(data: bytes) -> bytes:
    """Encrypt bytes bound to the current Windows user profile."""
    if win32crypt is not None:
        return win32crypt.CryptProtectData(data, "JioCalls", None, None, None, 0)
    raise RuntimeError("Windows DPAPI (pywin32) is required to protect secrets.")


def dpapi_unprotect(blob: bytes) -> bytes:
    """Decrypt bytes protected by dpapi_protect."""
    if win32crypt is not None:
        _, decrypted = win32crypt.CryptUnprotectData(blob, None, None, None, 0)
        return decrypted
    raise RuntimeError("Windows DPAPI (pywin32) is required to decrypt secrets.")


@dataclass
class AppSettings:
    theme: str = "system"  # "light" | "dark" | "system"
    auto_start: bool = True
    start_minimized: bool = True
    ring_enabled: bool = True
    ring_volume: float = 0.95
    speaker_gain: float = 2.5
    mic_gain: float = 1.5
    custom_ringtone: str = ""
    audio_input_name: str = ""
    audio_output_name: str = ""
    gateway_ip: str = "192.168.29.1"
    local_sip_port: int = 5061
    local_rtp_port: int = 52100
    country_prefix: str = "+91"
    onboarding_completed: bool = False
    google_last_sync: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AppSettings":
        valid = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in raw.items() if k in valid}
        if filtered.get("theme") not in ("light", "dark", "system", None):
            filtered["theme"] = "system"
        try:
            vol = float(filtered.get("ring_volume", 0.85))
            filtered["ring_volume"] = max(0.0, min(1.0, vol))
        except (TypeError, ValueError):
            filtered["ring_volume"] = 0.85
        for port_key, default_port in (("local_sip_port", 5061), ("local_rtp_port", 52100)):
            if port_key in filtered:
                try:
                    pval = int(filtered[port_key])
                    filtered[port_key] = pval if 1 <= pval <= 65535 else default_port
                except (TypeError, ValueError):
                    filtered[port_key] = default_port
        for gain_key, lo, hi, default_g in (
            ("speaker_gain", 0.5, 4.0, 2.5),
            ("mic_gain", 0.5, 3.0, 1.5),
        ):
            if gain_key in filtered:
                try:
                    filtered[gain_key] = max(lo, min(hi, float(filtered[gain_key])))
                except (TypeError, ValueError):
                    filtered[gain_key] = default_g
        return cls(**filtered)


@dataclass
class SipCredentials:
    hostname: str
    mac_address: str
    uuid: str
    public_id: str
    auth_user: str
    password: str
    realm: str
    registrar_host: str
    registrar_port: int = 5068
    landline_number: str = ""

    def is_valid(self) -> bool:
        return bool(self.public_id and self.password and self.registrar_host)

    def to_env_content(
        self,
        local_ipv4: str,
        local_sip_port: int = 5061,
        rtp_port: int = 52000,
        proxy_host: str | None = None,
        proxy_port: int | None = None,
    ) -> str:
        """Render runtime .env content consumed by b2bua_msvc.exe."""
        eff_proxy_host = proxy_host or self.registrar_host
        eff_proxy_port = proxy_port or self.registrar_port
        lines = [
            "CONTAINER_NAME=jfc-pjsua",
            f"HOSTNAME_OVERRIDE={self.hostname}",
            f"UUID={self.uuid}",
            "USER_AGENT=JUICEJFV-1.3.32",
            f"IPV4_ADDRESS={local_ipv4}",
            f"LOCAL_PORT={local_sip_port}",
            f"TLS_PORT={eff_proxy_port}",
            f"RTP_PORT={rtp_port}",
            f"PUBLIC_ID={self.public_id}",
            f"SIP_AUTH_USER={self.auth_user or self.public_id}",
            f"SIP_PASSWORD={self.password}",
            f"SIP_REALM={self.realm}",
            f"REGISTRAR_HOST={eff_proxy_host}",
            f"REGISTRAR_PORT={eff_proxy_port}",
            f"PROXY_HOST={eff_proxy_host}",
            f"PROXY_PORT={eff_proxy_port}",
            f"UP_PROXY=sip:{eff_proxy_host}:{eff_proxy_port};transport=tls;lr",
            "UP_REG_CONTACT_URI_PARAMS=;ob",
            f"DNS_SERVERS={self.registrar_host}",
            "LOG_LEVEL=4",
            "KEEPALIVE=15",
            "MAX_CALLS=4",
            "TLS_VERIFY=0",
            f"DEST_TO_UPSTREAM_TMPL=sip:{{user}}@{self.realm};transport=tls",
        ]
        return "\n".join(lines) + "\n"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SipCredentials":
        valid = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in valid})


class SettingsStore:
    def __init__(self, file_path: Path | None = None) -> None:
        self.path = file_path or paths.settings_file()

    def load(self) -> AppSettings:
        if not self.path.exists():
            return AppSettings()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return AppSettings.from_dict(data)
        except Exception as exc:
            log.warning("Failed to load settings from %s: %s", self.path, exc)
        return AppSettings()

    def save(self, settings: AppSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(settings.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(self.path)


class CredentialStore:
    def __init__(
        self,
        file_path: Path | None = None,
        protect_fn=dpapi_protect,
        unprotect_fn=dpapi_unprotect,
    ) -> None:
        self.path = file_path or paths.credentials_file()
        self._protect = protect_fn
        self._unprotect = unprotect_fn

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> SipCredentials | None:
        if not self.path.exists():
            return None
        try:
            blob = self.path.read_bytes()
            plain = self._unprotect(blob).decode("utf-8")
            raw = json.loads(plain)
            creds = SipCredentials.from_dict(raw)
            return creds if creds.is_valid() else None
        except Exception as exc:
            log.warning("Failed to load encrypted credentials from %s: %s", self.path, exc)
            return None

    def save(self, creds: SipCredentials) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(creds.to_dict()).encode("utf-8")
        encrypted = self._protect(payload)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(encrypted)
        tmp.replace(self.path)

    def clear(self) -> None:
        if self.path.exists():
            self.path.unlink()
