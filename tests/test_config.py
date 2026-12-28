"""Unit tests for settings and DPAPI credential storage."""

from pathlib import Path

from jiocalls.config import AppSettings, CredentialStore, SettingsStore, SipCredentials


def test_settings_roundtrip_and_clamping(tmp_path: Path):
    store = SettingsStore(tmp_path / "settings.json")
    s = AppSettings(theme="dark", auto_start=True, start_minimized=True, ring_volume=1.5)
    store.save(s)
    loaded = store.load()
    assert loaded.theme == "dark"
    assert loaded.auto_start is True
    assert loaded.start_minimized is True
    assert loaded.ring_volume == 1.0  # clamped from 1.5

    # Invalid theme & out-of-range volume from hand-edited JSON.
    (tmp_path / "settings.json").write_text('{"theme":"neon","ring_volume":2.9}', encoding="utf-8")
    sanitized = store.load()
    assert sanitized.theme == "system"
    assert sanitized.ring_volume == 1.0


def test_credential_store_dpapi_roundtrip(tmp_path: Path):
    store = CredentialStore(tmp_path / "creds.dpapi")
    creds = SipCredentials(
        hostname="JioWinPC123",
        mac_address="00:00:aa:bb:cc:dd",
        uuid="00000000-0000-1000-8000-0000AABBCCDD",
        public_id="sip:+914000000001@br.wln.ims.jio.com",
        auth_user="914000000001@br.wln.ims.jio.com",
        password="secret_password",
        realm="br.wln.ims.jio.com",
        registrar_host="192.168.29.1",
        landline_number="4000000001",
    )
    store.save(creds)
    raw = (tmp_path / "creds.dpapi").read_bytes()
    assert b"secret_password" not in raw  # Must be encrypted!

    loaded = store.load()
    assert loaded is not None
    assert loaded.password == "secret_password"
    assert loaded.public_id == creds.public_id

    env_text = loaded.to_env_content(local_ipv4="192.168.29.8", local_sip_port=5061)
    assert "IPV4_ADDRESS=192.168.29.8" in env_text
    assert "LOCAL_PORT=5061" in env_text
    assert "TLS_PORT=5068" in env_text

    store.clear()
    assert store.load() is None
