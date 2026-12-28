"""Regression tests for all 4 live call bugs: CANCEL branch, ringback, gain boost, and TLS relay."""

import re
import socket
import ssl
import threading
import time
from pathlib import Path

import numpy as np

from jiocalls.ring_manager import _synthesize_ringback
from jiocalls.rtp_audio import _apply_gain_soft_limit
from jiocalls.sip_client import LocalSipClient, parse_sip_message
from jiocalls.bridge_manager import BridgeManager
from jiocalls.tls_relay import (
    SipMessageReader,
    SipTlsRelay,
    ensure_self_signed_cert,
    extract_caller_id_from_invite,
    rewrite_inbound_sip,
    rewrite_outbound_sip,
)


def _extract_branch(via_hdr: str) -> str:
    m = re.search(r"branch=([^;\s]+)", via_hdr, re.IGNORECASE)
    return m.group(1) if m else ""


def test_cancel_reuses_exact_invite_branch():
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(2.0)
    proxy_port = server.getsockname()[1]

    invite_branch: list[str] = []
    cancel_branch: list[str] = []
    got_cancel = threading.Event()
    ringing = threading.Event()

    def fake_proxy():
        deadline = time.time() + 4.0
        while time.time() < deadline and not got_cancel.is_set():
            try:
                data, addr = server.recvfrom(4096)
            except socket.timeout:
                break
            msg = parse_sip_message(data)
            if msg is None:
                continue
            if msg.is_request and msg.method == "INVITE":
                invite_branch.append(_extract_branch(msg.header("via")))
                ring = (
                    "SIP/2.0 180 Ringing\r\n"
                    f"Via: {msg.header('via')}\r\n"
                    f"From: {msg.header('from')}\r\n"
                    f"To: {msg.header('to')};tag=r1\r\n"
                    f"Call-ID: {msg.header('call-id')}\r\n"
                    f"CSeq: {msg.header('cseq')}\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                server.sendto(ring.encode(), addr)
            elif msg.is_request and msg.method == "CANCEL":
                cancel_branch.append(_extract_branch(msg.header("via")))
                got_cancel.set()

    threading.Thread(target=fake_proxy, daemon=True).start()

    client = LocalSipClient(
        proxy_host="127.0.0.1",
        proxy_port=proxy_port,
        local_sip_port=0,
        local_rtp_port=53300,
        on_call_state=lambda c: ringing.set() if c.state == "ringing_out" else None,
    )
    try:
        client.start()
        assert client.dial("+919876543210") is not None
        assert ringing.wait(timeout=2.0)
        client.hangup()
        assert got_cancel.wait(timeout=2.0)
        assert invite_branch and cancel_branch
        assert cancel_branch[0] == invite_branch[0]
    finally:
        client.stop()
        server.close()


def test_ringback_synthesis_and_gain_soft_limit():
    samples, rate = _synthesize_ringback()
    assert rate == 24000
    assert samples.size > rate * 2
    assert float(np.max(np.abs(samples))) > 0.2

    quiet = np.array([2000, -2000, 4000], dtype=np.int16)
    boosted = _apply_gain_soft_limit(quiet, 2.5)
    assert int(boosted[0]) > 4500  # ~2.5x amplification
    assert int(boosted[1]) < -4500

    loud = np.array([30000, -30000], dtype=np.int16)
    limited = _apply_gain_soft_limit(loud, 3.5)
    assert -32767 <= int(limited[1]) < -25000
    assert 25000 < int(limited[0]) <= 32767


def test_sip_tls_relay_framing_and_rewrite(tmp_path: Path):
    cert, key = ensure_self_signed_cert(tmp_path / "c.pem", tmp_path / "k.pem", "192.168.29.8")
    assert cert.exists() and key.exists()

    out_msg = (
        b"REGISTER sip:tn.wln.ims.jio.com;transport=tls SIP/2.0\r\n"
        b"Via: SIP/2.0/TLS 127.0.0.1:65123;rport;branch=z9hG4bK1;alias\r\n"
        b"Contact: <sip:+914000000001@127.0.0.1:65123;transport=tls>;ob\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    rewritten, port = rewrite_outbound_sip(out_msg, local_ip="192.168.29.8", lan_port=5069)
    assert port == 65123
    assert b"192.168.29.8:5069" in rewritten
    assert b";alias" not in rewritten

    in_msg = (
        b"INVITE sip:+914000000001@192.168.29.8:5069;transport=tls SIP/2.0\r\n"
        b"Via: SIP/2.0/TLS 192.168.29.1:5068;branch=z9hG4bK2\r\n"
        b"Content-Length: 4\r\n\r\ntest"
    )
    in_rewritten = rewrite_inbound_sip(in_msg, local_ip="192.168.29.8", lan_port=5069, b2bua_port=65123)
    assert b"192.168.29.8:65123" in in_rewritten

    reader = SipMessageReader()
    assert reader.feed(b"\r\n\r\n" + in_msg[:25]) == [b"\r\n\r\n"]
    msgs = reader.feed(in_msg[25:])
    assert msgs == [in_msg]


def test_sip_tls_relay_accepts_new_inbound_router_connection():
    """Verify a brand-new inbound TLS connection from router delivers INVITE to b2bua."""
    relay = SipTlsRelay(
        router_host="127.0.0.1",
        router_port=59999,  # unused for this inbound test
        local_ip="127.0.0.1",
        local_tls_port=0,
        lan_tls_port=0,
    )
    assert relay.start()
    try:
        cli_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        cli_ctx.check_hostname = False
        cli_ctx.verify_mode = ssl.CERT_NONE

        # Simulated b2bua connects to loopback relay.
        b2bua_raw = socket.create_connection(("127.0.0.1", relay.local_tls_port), timeout=3.0)
        b2bua_tls = cli_ctx.wrap_socket(b2bua_raw, server_hostname="127.0.0.1")
        b2bua_tls.settimeout(3.0)
        time.sleep(0.1)

        # Simulated router opens a BRAND-NEW inbound TLS connection to relay's LAN listener!
        router_raw = socket.create_connection(("127.0.0.1", relay.lan_tls_port), timeout=3.0)
        router_tls = cli_ctx.wrap_socket(router_raw, server_hostname="127.0.0.1")
        inv = (
            b"INVITE sip:+914000000001@127.0.0.1:"
            + str(relay.lan_tls_port).encode()
            + b";transport=tls SIP/2.0\r\n"
            b"Via: SIP/2.0/TLS 127.0.0.1:5068;branch=z9hG4bK-in\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
        router_tls.sendall(inv)

        received = b2bua_tls.recv(4096)
        assert b"INVITE sip:+914000000001@" in received
        router_tls.close()
        b2bua_tls.close()
    finally:
        relay.stop()


def test_extract_caller_id_and_bridge_consume():
    inv = (
        b"INVITE sip:+914000000001@192.168.29.8:5069;transport=TLS;ob;user=phone SIP/2.0\r\n"
        b"From: <sip:anonymous@ims.mnc869.mcc405.3gppnetwork.org;user=phone>;tag=1\r\n"
        b"P-Asserted-Identity: <tel:+919876543210>\r\n"
        b"P-Asserted-Identity: <sip:+919876543210@ims.mnc869.mcc405.3gppnetwork.org;user=phone>\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    assert extract_caller_id_from_invite(inv) == "+919876543210"

    inv_from_only = (
        b"INVITE sip:+914000000001@192.168.29.8:5069 SIP/2.0\r\n"
        b"From: <sip:+919123456789@ims.mnc869.mcc405.3gppnetwork.org;user=phone>;tag=2\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    assert extract_caller_id_from_invite(inv_from_only) == "+919123456789"

    mgr = BridgeManager()
    mgr._record_incoming_caller("+919876543210")
    assert mgr.consume_incoming_caller() == "+919876543210"
    assert mgr.consume_incoming_caller() == ""  # consumed once


def test_sip_in_dialog_reinvite_updates_sdp_and_keeps_call_connected():
    """Verify PJSIP codec-lock re-INVITE does NOT reset the call or trigger a new ring."""
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(2.0)
    proxy_port = server.getsockname()[1]

    incoming_count = 0
    responses: list[tuple[str, int]] = []
    bye_seen = threading.Event()
    incoming_seen = threading.Event()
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
            if not msg:
                continue
            if not msg.is_request:
                responses.append((msg.header("cseq"), msg.status_code))
            elif msg.method == "BYE":
                bye_seen.set()

    threading.Thread(target=recv_loop, daemon=True).start()

    def on_in(_call):
        nonlocal incoming_count
        incoming_count += 1
        incoming_seen.set()

    client = LocalSipClient(
        proxy_host="127.0.0.1",
        proxy_port=proxy_port,
        local_sip_port=0,
        local_rtp_port=53310,
        on_incoming_call=on_in,
    )
    try:
        client.start()
        dest = ("127.0.0.1", client.local_sip_port)
        sdp1 = (
            "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=pjsip\r\n"
            "c=IN IP4 127.0.0.1\r\nt=0 0\r\n"
            "m=audio 4004 RTP/AVP 0 8\r\n"
        )
        inv1 = (
            f"INVITE sip:jiocalls@127.0.0.1:{client.local_sip_port} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{proxy_port};branch=z9hG4bK-a1\r\n"
            "From: <sip:b2bua@0.0.0.0>;tag=ft1\r\n"
            "To: <sip:jiocalls@127.0.0.1>\r\n"
            "Call-ID: dlg-reinv-1\r\n"
            "CSeq: 1 INVITE\r\n"
            "Content-Type: application/sdp\r\n"
            f"Content-Length: {len(sdp1)}\r\n\r\n{sdp1}"
        )
        server.sendto(inv1.encode(), dest)
        assert incoming_seen.wait(timeout=2.0)
        assert client.answer() is True
        local_tag = client.current_call.local_tag  # type: ignore[union-attr]

        # Simulate PJSIP codec-lock re-INVITE with same Call-ID, new CSeq, new RTP port.
        sdp2 = (
            "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=pjsip\r\n"
            "c=IN IP4 127.0.0.1\r\nt=0 0\r\n"
            "m=audio 4006 RTP/AVP 0\r\n"
        )
        reinv = (
            f"INVITE sip:jiocalls@127.0.0.1:{client.local_sip_port} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{proxy_port};branch=z9hG4bK-a2\r\n"
            "From: <sip:b2bua@0.0.0.0>;tag=ft1\r\n"
            f"To: <sip:jiocalls@127.0.0.1>;tag={local_tag}\r\n"
            "Call-ID: dlg-reinv-1\r\n"
            "CSeq: 32703 INVITE\r\n"
            "Content-Type: application/sdp\r\n"
            f"Content-Length: {len(sdp2)}\r\n\r\n{sdp2}"
        )
        server.sendto(reinv.encode(), dest)
        time.sleep(0.25)

        assert incoming_count == 1  # MUST NOT re-ring!
        assert client.current_call is not None
        assert client.current_call.state == "connected"
        assert client.current_call.remote_rtp == ("127.0.0.1", 4006, 0)
        assert ("32703 INVITE", 200) in responses

        # Now hangup must send real BYE and stop media!
        client.hangup()
        assert bye_seen.wait(timeout=2.0)
        assert client.current_call is None
    finally:
        stop_rx.set()
        client.stop()
        server.close()
