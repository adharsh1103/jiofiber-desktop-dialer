"""Comprehensive edge-case tests across provisioning, config, SIP, RTP, bridge, and contacts."""

import socket
import threading
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from jiocalls import autostart
from jiocalls.bridge_manager import BridgeManager
from jiocalls.call_log import LocalDatabase
from jiocalls.config import AppSettings, CredentialStore, SettingsStore, SipCredentials
from jiocalls.google_contacts import import_contacts_file, parse_vcard
from jiocalls.provisioner import (
    JioFiberProvisioner,
    OtpChallenge,
    ProvisioningError,
    _extract_juice_cookie,
    parse_provisioning_xml,
    parse_raw_http_response,
)
from jiocalls.router_discovery import detect_default_gateway
from jiocalls.rtp_audio import (
    PAYLOAD_PCMA,
    PAYLOAD_PCMU,
    decode_pcma,
    decode_pcmu,
    encode_pcma,
    encode_pcmu,
    pack_rtp_packet,
    unpack_rtp_packet,
)
from jiocalls.sip_client import LocalSipClient, build_sdp, parse_sip_message


# ---------------------------------------------------------------------------
# Provisioner edge cases
# ---------------------------------------------------------------------------

def test_raw_http_multiple_set_cookie_and_chunked_body():
    body = b"<wap-provisioningdoc>OK</wap-provisioningdoc>"
    chunked = f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"
    raw = (
        b"HTTP/1.1 200 OK\r\n"
        b"Transfer-Encoding: chunked\r\n"
        b"Set-Cookie: other=123\r\r\n"
        b"Set-Cookie:  WITRCSeConfigCookie=abc-999-xyz; Path=/\r\r\n"
        b"Set-Cookie: trailing=456\r\n"
        b"\r\n"
        + chunked
    )
    status, headers, parsed_body = parse_raw_http_response(raw)
    assert status == 200
    assert parsed_body == body.decode()
    assert _extract_juice_cookie(headers["set-cookie"]) == "WITRCSeConfigCookie=abc-999-xyz"


def test_parse_xml_unescapes_entities_and_uses_fallbacks():
    xml = """<wap-provisioningdoc>
      <parm name="home_network_domain_name" value="mh.wln.ims.jio.com"/>
      <parm name="private_user_identity" value="914000000009@mh.wln.ims.jio.com"/>
      <parm name="userpwd" value="p@ss&amp;word"/>
      <parm name="public_user_identity" value="sip:+914000000009@mh.wln.ims.jio.com"/>
    </wap-provisioningdoc>"""
    creds = parse_provisioning_xml(
        xml,
        hostname="H1",
        mac_address="00:00:11:22:33:44",
        uuid="00000000-0000-1000-8000-000011223344",
        gateway_ip="192.168.29.1",
    )
    assert creds.realm == "mh.wln.ims.jio.com"
    assert creds.auth_user == "914000000009@mh.wln.ims.jio.com"
    assert creds.password == "p@ss&word"


def test_provisioner_rejects_missing_cookie_and_bad_otp():
    # Missing cookie on request_otp
    prov = JioFiberProvisioner(raw_get_fn=lambda *a, **kw: (200, {}, "OK"))
    with pytest.raises(ProvisioningError, match="cookie"):
        prov.request_otp("192.168.29.1", device_hostname="TestPC")

    # Wrong OTP HTTP 400
    challenge = OtpChallenge("192.168.29.1", "TestPC", "00:00:aa:bb:cc:dd", "uuid", "WITRCSeConfigCookie=1")
    prov400 = JioFiberProvisioner(raw_get_fn=lambda *a, **kw: (400, {}, "Bad Request"))
    with pytest.raises(ProvisioningError, match="400"):
        prov400.verify_otp_and_provision(challenge, "123 456")

    # Non-numeric OTP rejected locally
    with pytest.raises(ProvisioningError, match="numeric"):
        prov400.verify_otp_and_provision(challenge, "abcdef")


def test_provisioner_strips_spaces_and_hyphens_from_otp():
    seen_paths: list[str] = []
    xml = (
        '<wap-provisioningdoc>'
        '<parm name="public_user_identity" value="sip:+914000000001@br.wln.ims.jio.com"/>'
        '<parm name="userpwd" value="sec123"/>'
        '</wap-provisioningdoc>'
    )

    def fake_get(host, port, path, headers=None, timeout=10.0):
        seen_paths.append(path)
        if "OTP=" in path:
            assert headers and headers.get("Cookie") == "WITRCSeConfigCookie=tok"
            return 200, {}, "OK"
        return 200, {}, xml

    prov = JioFiberProvisioner(raw_get_fn=fake_get)
    ch = OtpChallenge("192.168.29.1", "TestPC", "00:00:aa:bb:cc:dd", "uuid", "WITRCSeConfigCookie=tok")
    creds = prov.verify_otp_and_provision(ch, "123-456 ")
    assert any("OTP=123456" in p for p in seen_paths)
    assert creds.password == "sec123"


# ---------------------------------------------------------------------------
# Config & Bridge edge cases
# ---------------------------------------------------------------------------

def test_config_recovers_from_corrupt_files_and_bad_ports(tmp_path: Path):
    s_path = tmp_path / "settings.json"
    s_path.write_text("{not valid json", encoding="utf-8")
    assert SettingsStore(s_path).load() == AppSettings()

    s_path.write_text('{"local_sip_port": 99999, "local_rtp_port": "bad", "theme": "invalid"}', encoding="utf-8")
    loaded = SettingsStore(s_path).load()
    assert loaded.local_sip_port == 5061
    assert loaded.local_rtp_port == 52100
    assert loaded.theme == "system"

    c_path = tmp_path / "creds.dpapi"
    c_path.write_bytes(b"corrupt_not_dpapi")
    assert CredentialStore(c_path).load() is None


def test_bridge_missing_binary_and_env_cleanup(tmp_path: Path):
    statuses: list[str] = []
    env_file = tmp_path / "runtime.env"
    env_file.write_text("SECRET=1", encoding="utf-8")
    mgr = BridgeManager(
        on_status=lambda s, _m: statuses.append(s),
        bridge_path=tmp_path / "does_not_exist.exe",
        env_path=env_file,
    )
    creds = SipCredentials("H", "00:00:aa:bb:cc:dd", "u", "sip:+91@ims", "u@ims", "pw", "ims", "192.168.29.1")
    assert mgr.start(creds) is False
    assert statuses[-1] == "error"
    mgr.stop()
    assert not env_file.exists()


# ---------------------------------------------------------------------------
# RTP & Contacts & Router & Autostart edge cases
# ---------------------------------------------------------------------------

def test_rtp_padding_and_extreme_pcm_values():
    extreme = np.array([-32768, -16384, -1, 0, 1, 16384, 32767], dtype=np.int16)
    assert decode_pcmu(encode_pcmu(extreme)).shape == extreme.shape
    assert decode_pcma(encode_pcma(extreme)).shape == extreme.shape

    payload = b"\x55" * 160
    pad_len = 4
    padded_payload = payload + b"\x00" * (pad_len - 1) + bytes([pad_len])
    raw = pack_rtp_packet(padded_payload, payload_type=PAYLOAD_PCMA, seq=10, timestamp=160, ssrc=7)
    # Set RTP padding bit (0x20).
    raw_padded = bytes([raw[0] | 0x20]) + raw[1:]
    parsed = unpack_rtp_packet(raw_padded)
    assert parsed is not None
    assert parsed[0] == PAYLOAD_PCMA
    assert parsed[4] == payload


def test_vcard_v4_tel_uri_and_utf16_and_dedup_email(tmp_path: Path):
    vcf = (
        "BEGIN:VCARD\r\n"
        "VERSION:4.0\r\n"
        "N:Sharma;Riya;K.;;\r\n"
        "TEL;VALUE=uri:tel:+919876543211\r\n"
        "EMAIL:riya@example.com\r\n"
        "END:VCARD\r\n"
    )
    items = parse_vcard(vcf)
    assert items == [("Riya K. Sharma", "+919876543211", "riya@example.com", "vcard")]

    # Disguised vCard inside a UTF-16 .csv file
    f = tmp_path / "export.csv"
    f.write_bytes(vcf.encode("utf-16"))
    db = LocalDatabase(tmp_path / "c.db")
    assert import_contacts_file(f, db) == 1
    assert db.lookup_name("9876543211") == "Riya K. Sharma"
    # Upsert without email should keep existing email.
    db.upsert_contact("Riya K. Sharma", "+919876543211", email="", source="manual")
    contacts = db.search_contacts("Riya")
    assert len(contacts) == 1
    assert contacts[0].email == "riya@example.com"
    db.close()


def test_detect_default_gateway_prefers_jio_subnet():
    fake_ipconfig = (
        "Wireless LAN adapter Wi-Fi:\n"
        "   Default Gateway . . . . . . . . . : 10.0.0.1\n"
        "   Default Gateway . . . . . . . . . : 192.168.29.1\n"
    )
    with patch("jiocalls.router_discovery.subprocess.check_output", return_value=fake_ipconfig):
        assert detect_default_gateway() == "192.168.29.1"


def test_autostart_command_contains_minimized_flag():
    assert "--minimized" in autostart.build_startup_command(minimized=True)
    assert "--minimized" not in autostart.build_startup_command(minimized=False)


def test_bridge_path_uses_stable_copy_when_frozen(tmp_path: Path):
    """Frozen PyInstaller builds must copy b2bua_msvc.exe to a stable path (no _MEI re-prompts)."""
    from jiocalls import paths

    mei = tmp_path / "_MEI99999" / "third_party" / "bin"
    mei.mkdir(parents=True)
    bundled = mei / "b2bua_msvc.exe"
    bundled.write_bytes(b"FAKE_B2BUA_BYTES_V1")

    appdata = tmp_path / "appdata"
    exe_dir = tmp_path / "exedir"
    exe_dir.mkdir()

    with (
        patch.object(paths, "is_frozen", return_value=True),
        patch.object(paths, "bundle_root", return_value=tmp_path / "_MEI99999"),
        patch.object(paths, "executable_dir", return_value=exe_dir),
        patch.object(paths, "app_data_dir", return_value=appdata),
    ):
        resolved = paths.bridge_executable_path()
        assert resolved == appdata / "bin" / "b2bua_msvc.exe"
        assert "_MEI" not in str(resolved)
        assert resolved.read_bytes() == b"FAKE_B2BUA_BYTES_V1"


# ---------------------------------------------------------------------------
# Full SIP loopback call state machines
# ---------------------------------------------------------------------------

def test_sip_dial_before_start_returns_none():
    client = LocalSipClient()
    assert client.dial("+919876543210") is None


def test_sip_outgoing_invite_ack_contact_and_bye():
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(2.0)
    proxy_port = server.getsockname()[1]

    connected = threading.Event()
    ack_seen = threading.Event()
    bye_seen = threading.Event()
    ended = threading.Event()
    ack_start_line: list[str] = []
    bye_from_to: list[tuple[str, str]] = []

    def fake_proxy():
        sdp = build_sdp("127.0.0.1", 53200)
        deadline = time.time() + 4.0
        while time.time() < deadline and not bye_seen.is_set():
            try:
                data, addr = server.recvfrom(4096)
            except socket.timeout:
                break
            msg = parse_sip_message(data)
            if msg is None:
                continue
            if msg.is_request and msg.method == "INVITE":
                ring = (
                    "SIP/2.0 180 Ringing\r\n"
                    f"Via: {msg.header('via')}\r\n"
                    f"From: {msg.header('from')}\r\n"
                    f"To: {msg.header('to')};tag=rem99\r\n"
                    f"Call-ID: {msg.header('call-id')}\r\n"
                    f"CSeq: {msg.header('cseq')}\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                server.sendto(ring.encode(), addr)
                ok = (
                    "SIP/2.0 200 OK\r\n"
                    f"Via: {msg.header('via')}\r\n"
                    f"From: {msg.header('from')}\r\n"
                    f"To: {msg.header('to')};tag=rem99\r\n"
                    f"Call-ID: {msg.header('call-id')}\r\n"
                    f"CSeq: {msg.header('cseq')}\r\n"
                    f"Contact: <sip:remote@127.0.0.1:{proxy_port}>\r\n"
                    "Content-Type: application/sdp\r\n"
                    f"Content-Length: {len(sdp)}\r\n\r\n{sdp}"
                )
                server.sendto(ok.encode(), addr)
            elif msg.is_request and msg.method == "ACK":
                ack_start_line.append(msg.start_line)
                ack_seen.set()
            elif msg.is_request and msg.method == "BYE":
                bye_from_to.append((msg.header("from"), msg.header("to")))
                bye_seen.set()
                ok = (
                    "SIP/2.0 200 OK\r\n"
                    f"Via: {msg.header('via')}\r\n"
                    f"From: {msg.header('from')}\r\n"
                    f"To: {msg.header('to')}\r\n"
                    f"Call-ID: {msg.header('call-id')}\r\n"
                    f"CSeq: {msg.header('cseq')}\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                server.sendto(ok.encode(), addr)

    t = threading.Thread(target=fake_proxy, daemon=True)
    t.start()

    client = LocalSipClient(
        proxy_host="127.0.0.1",
        proxy_port=proxy_port,
        local_sip_port=0,
        local_rtp_port=53201,
        on_call_state=lambda c: connected.set() if c.state == "connected" else None,
        on_call_ended=lambda _c, _r: ended.set(),
    )
    try:
        client.start()
        assert client.dial("+919876543210") is not None
        assert connected.wait(timeout=2.0)
        assert ack_seen.wait(timeout=2.0)
        assert f"sip:remote@127.0.0.1:{proxy_port}" in ack_start_line[0]
        client.hangup()
        assert bye_seen.wait(timeout=2.0)
        assert ended.wait(timeout=2.0)
        # Ensure no duplicate ';tag=' in BYE headers.
        assert bye_from_to[0][0].lower().count("tag=") == 1
        assert bye_from_to[0][1].lower().count("tag=") == 1
    finally:
        client.stop()
        server.close()


def test_sip_incoming_options_busy_and_cancel():
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(2.0)
    proxy_port = server.getsockname()[1]

    responses: list[int] = []
    incoming_seen = threading.Event()
    ended_seen = threading.Event()
    stop_rx = threading.Event()

    def recv_loop():
        while not stop_rx.is_set():
            try:
                data, _ = server.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = parse_sip_message(data)
            if msg and not msg.is_request:
                responses.append(msg.status_code)

    rt = threading.Thread(target=recv_loop, daemon=True)
    rt.start()

    client = LocalSipClient(
        proxy_host="127.0.0.1",
        proxy_port=proxy_port,
        local_sip_port=0,
        local_rtp_port=53211,
        on_incoming_call=lambda _c: incoming_seen.set(),
        on_call_ended=lambda _c, _r: ended_seen.set(),
    )
    try:
        client.start()
        dest = ("127.0.0.1", client.local_sip_port)

        # 1) OPTIONS ping -> 200 OK
        opt = (
            f"OPTIONS sip:jiocalls@127.0.0.1:{client.local_sip_port} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{proxy_port};branch=z9hG4bK-opt\r\n"
            "From: <sip:probe@127.0.0.1>;tag=p1\r\n"
            "To: <sip:jiocalls@127.0.0.1>\r\n"
            "Call-ID: opt-1\r\nCSeq: 1 OPTIONS\r\nContent-Length: 0\r\n\r\n"
        )
        server.sendto(opt.encode(), dest)

        # 2) First incoming INVITE -> 180 Ringing
        inv1 = (
            f"INVITE sip:jiocalls@127.0.0.1:{client.local_sip_port} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{proxy_port};branch=z9hG4bK-i1\r\n"
            "From: <sip:+919111111111@127.0.0.1>;tag=a1\r\n"
            "To: <sip:jiocalls@127.0.0.1>\r\n"
            "Call-ID: in-call-1\r\nCSeq: 1 INVITE\r\nContent-Length: 0\r\n\r\n"
        )
        server.sendto(inv1.encode(), dest)
        assert incoming_seen.wait(timeout=2.0)

        # 3) Second concurrent INVITE -> 486 Busy Here
        inv2 = (
            f"INVITE sip:jiocalls@127.0.0.1:{client.local_sip_port} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{proxy_port};branch=z9hG4bK-i2\r\n"
            "From: <sip:+919222222222@127.0.0.1>;tag=a2\r\n"
            "To: <sip:jiocalls@127.0.0.1>\r\n"
            "Call-ID: in-call-2\r\nCSeq: 1 INVITE\r\nContent-Length: 0\r\n\r\n"
        )
        server.sendto(inv2.encode(), dest)

        # 4) CANCEL first INVITE -> 200 OK + 487 Request Terminated
        can = (
            f"CANCEL sip:jiocalls@127.0.0.1:{client.local_sip_port} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{proxy_port};branch=z9hG4bK-c1\r\n"
            "From: <sip:+919111111111@127.0.0.1>;tag=a1\r\n"
            "To: <sip:jiocalls@127.0.0.1>\r\n"
            "Call-ID: in-call-1\r\nCSeq: 1 CANCEL\r\nContent-Length: 0\r\n\r\n"
        )
        server.sendto(can.encode(), dest)
        assert ended_seen.wait(timeout=2.0)
        time.sleep(0.2)
        assert 200 in responses
        assert 180 in responses
        assert 486 in responses
        assert 487 in responses
    finally:
        stop_rx.set()
        client.stop()
        server.close()
