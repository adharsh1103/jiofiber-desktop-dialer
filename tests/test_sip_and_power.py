"""Unit tests for SIP parsing, SDP, loopback call flows, and sleep/wake debouncer."""

import socket
import threading
import time

from jiocalls.power_monitor import (
    PBT_APMRESUMEAUTOMATIC,
    PBT_APMRESUMESUSPEND,
    PBT_APMSUSPEND,
    PowerEventDebouncer,
)
from jiocalls.sip_client import (
    LocalSipClient,
    build_sdp,
    extract_sip_user,
    parse_sdp_audio,
    parse_sip_message,
)


def test_parse_sip_and_sdp():
    sdp = build_sdp("127.0.0.1", 52100)
    parsed_sdp = parse_sdp_audio(sdp)
    assert parsed_sdp == ("127.0.0.1", 52100, 0)
    assert extract_sip_user('"Mom" <sip:+919876543210@127.0.0.1>;tag=abc') == "+919876543210"

    raw = (
        "INVITE sip:jiocalls@127.0.0.1:5060 SIP/2.0\r\n"
        "v: SIP/2.0/UDP 127.0.0.1:5061;branch=z9hG4bK123\r\n"
        "f: <sip:+919876543210@127.0.0.1>;tag=t1\r\n"
        "t: <sip:jiocalls@127.0.0.1>\r\n"
        "i: call-1\r\n"
        "CSeq: 1 INVITE\r\n"
        f"Content-Length: {len(sdp)}\r\n\r\n{sdp}"
    ).encode("utf-8")
    msg = parse_sip_message(raw)
    assert msg is not None
    assert msg.method == "INVITE"
    assert msg.header("call-id") == "call-1"
    assert msg.header("from").startswith("<sip:+919876543210")


def test_power_debouncer():
    events: list[str] = []
    d = PowerEventDebouncer(
        on_suspend=lambda: events.append("suspend"),
        on_resume=lambda: events.append("resume"),
        resume_debounce_sec=3.0,
    )
    assert d.handle_event(PBT_APMSUSPEND, now=10.0) == "suspend"
    assert d.is_sleeping is True
    assert d.handle_event(PBT_APMRESUMEAUTOMATIC, now=20.0) == "resume"
    assert d.is_sleeping is False
    assert d.handle_event(PBT_APMRESUMESUSPEND, now=21.0) == "resume_debounced"
    assert d.handle_event(PBT_APMRESUMESUSPEND, now=25.0) == "resume"
    assert events == ["suspend", "resume", "resume"]


def test_sip_register_and_incoming_decline_loopback():
    """Spin up a tiny fake B2BUA on loopback to test REGISTER + incoming INVITE + decline."""
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(2.0)
    proxy_port = server.getsockname()[1]

    reg_ok = threading.Event()
    incoming_seen = threading.Event()
    ended_seen = threading.Event()
    got_486 = threading.Event()

    def fake_proxy():
        client_addr = None
        while not got_486.is_set():
            try:
                data, addr = server.recvfrom(4096)
            except socket.timeout:
                break
            msg = parse_sip_message(data)
            if msg is None:
                continue
            if msg.is_request and msg.method == "REGISTER":
                client_addr = addr
                ok = (
                    "SIP/2.0 200 OK\r\n"
                    f"Via: {msg.header('via')}\r\n"
                    f"From: {msg.header('from')}\r\n"
                    f"To: {msg.header('to')}\r\n"
                    f"Call-ID: {msg.header('call-id')}\r\n"
                    f"CSeq: {msg.header('cseq')}\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                server.sendto(ok.encode("utf-8"), addr)
                # Send a simulated incoming INVITE immediately after REGISTER.
                inv = (
                    f"INVITE sip:jiocalls@127.0.0.1:{client_addr[1]} SIP/2.0\r\n"
                    f"Via: SIP/2.0/UDP 127.0.0.1:{proxy_port};branch=z9hG4bK-test\r\n"
                    "From: <sip:+919876543210@127.0.0.1>;tag=rem1\r\n"
                    "To: <sip:jiocalls@127.0.0.1>\r\n"
                    "Call-ID: test-in-1\r\n"
                    "CSeq: 1 INVITE\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                server.sendto(inv.encode("utf-8"), client_addr)
            elif not msg.is_request and msg.status_code == 486:
                got_486.set()

    t = threading.Thread(target=fake_proxy, daemon=True)
    t.start()

    client = LocalSipClient(
        proxy_host="127.0.0.1",
        proxy_port=proxy_port,
        local_sip_port=0,
        local_rtp_port=53120,
        on_registered=lambda ok, _m: reg_ok.set() if ok else None,
        on_incoming_call=lambda _c: incoming_seen.set(),
        on_call_ended=lambda _c, _r: ended_seen.set(),
    )
    try:
        client.start()
        assert reg_ok.wait(timeout=2.0)
        assert incoming_seen.wait(timeout=2.0)
        client.decline()
        assert got_486.wait(timeout=2.0)
        assert ended_seen.wait(timeout=2.0)
    finally:
        client.stop()
        server.close()
        time.sleep(0.05)
