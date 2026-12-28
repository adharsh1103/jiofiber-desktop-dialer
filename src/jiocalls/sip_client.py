"""Focused RFC 3261 UDP SIP User Agent talking to the local JioFiber B2BUA (127.0.0.1:5061)."""

from __future__ import annotations

import logging
import random
import re
import select
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from .rtp_audio import PAYLOAD_PCMA, PAYLOAD_PCMU, RtpMediaSession

log = logging.getLogger(__name__)


@dataclass
class SipMessage:
    start_line: str
    headers: dict[str, str]
    body: str
    raw_headers: list[tuple[str, str]]

    @property
    def is_request(self) -> bool:
        return not self.start_line.startswith("SIP/2.0 ")

    @property
    def method(self) -> str:
        return self.start_line.split(" ", 1)[0] if self.is_request else ""

    @property
    def status_code(self) -> int:
        if self.is_request:
            return 0
        parts = self.start_line.split(" ", 2)
        try:
            return int(parts[1])
        except (IndexError, ValueError):
            return 0

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)


def parse_sip_message(raw: bytes) -> SipMessage | None:
    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return None
    if "\r\n\r\n" in text:
        head, body = text.split("\r\n\r\n", 1)
        lines = head.split("\r\n")
    elif "\n\n" in text:
        head, body = text.split("\n\n", 1)
        lines = head.split("\n")
    else:
        return None

    if not lines or not lines[0].strip():
        return None
    start_line = lines[0].strip()
    headers: dict[str, str] = {}
    raw_headers: list[tuple[str, str]] = []
    compact = {
        "i": "call-id",
        "f": "from",
        "t": "to",
        "v": "via",
        "m": "contact",
        "l": "content-length",
        "c": "content-type",
    }
    for line in lines[1:]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        key = compact.get(key, key)
        val = v.strip()
        raw_headers.append((k.strip(), val))
        headers.setdefault(key, val)
    return SipMessage(start_line=start_line, headers=headers, body=body, raw_headers=raw_headers)


def extract_sip_user(header_val: str) -> str:
    """Extract caller number/user from a From/To SIP header."""
    m = re.search(r"sips?:([^@;>]+)", header_val, re.IGNORECASE)
    if m:
        return m.group(1)
    m_tel = re.search(r"tel:([^;>]+)", header_val, re.IGNORECASE)
    if m_tel:
        return m_tel.group(1)
    return header_val.strip()


def extract_tag(header_val: str) -> str:
    m = re.search(r";\s*tag=([^;>\s]+)", header_val, re.IGNORECASE)
    return m.group(1) if m else ""


def parse_sdp_audio(sdp: str) -> tuple[str, int, int] | None:
    """Return (remote_ip, remote_port, payload_type) from SDP body."""
    if not sdp:
        return None
    ip_match = re.search(r"^c=IN IP4\s+(\S+)", sdp, re.MULTILINE)
    m_match = re.search(r"^m=audio\s+(\d+)\s+\S+\s+(.+)$", sdp, re.MULTILINE)
    if not m_match:
        return None
    remote_ip = ip_match.group(1) if ip_match else "127.0.0.1"
    remote_port = int(m_match.group(1))
    pts = [int(x) for x in m_match.group(2).split() if x.isdigit()]
    if PAYLOAD_PCMU in pts:
        pt = PAYLOAD_PCMU
    elif PAYLOAD_PCMA in pts:
        pt = PAYLOAD_PCMA
    elif pts:
        pt = pts[0]
    else:
        pt = PAYLOAD_PCMU
    return remote_ip, remote_port, pt


def build_sdp(local_ip: str, local_rtp_port: int, send_only: bool = False) -> str:
    direction = "a=sendonly" if send_only else "a=sendrecv"
    sid = int(time.time())
    lines = [
        "v=0",
        f"o=JioCalls {sid} {sid} IN IP4 {local_ip}",
        "s=JioCalls",
        f"c=IN IP4 {local_ip}",
        "t=0 0",
        f"m=audio {local_rtp_port} RTP/AVP 0 8 101",
        "a=rtpmap:0 PCMU/8000",
        "a=rtpmap:8 PCMA/8000",
        "a=rtpmap:101 telephone-event/8000",
        "a=fmtp:101 0-15",
        "a=ptime:20",
        direction,
    ]
    return "\r\n".join(lines) + "\r\n"


@dataclass
class ActiveCall:
    call_id: str
    direction: str  # "incoming" | "outgoing"
    peer_number: str
    state: str  # "ringing_in" | "calling_out" | "ringing_out" | "connected" | "ended"
    started_at: float
    answered_at: float = 0.0
    local_tag: str = ""
    remote_tag: str = ""
    remote_from: str = ""
    remote_to: str = ""
    remote_contact: str = ""
    invite_msg: SipMessage | None = None
    invite_cseq: int = 1
    invite_branch: str = ""
    remote_rtp: tuple[str, int, int] | None = None
    media: RtpMediaSession | None = None
    muted: bool = False
    on_hold: bool = False


class LocalSipClient:
    """Thread-safe local SIP UA registered to the JioFiber B2BUA on loopback."""

    def __init__(
        self,
        *,
        proxy_host: str = "127.0.0.1",
        proxy_port: int = 5061,
        local_sip_port: int = 0,
        local_rtp_port: int = 52100,
        username: str = "jiocalls",
        input_device: str = "",
        output_device: str = "",
        speaker_gain: float = 2.5,
        mic_gain: float = 1.5,
        on_registered: Callable[[bool, str], None] | None = None,
        on_incoming_call: Callable[[ActiveCall], None] | None = None,
        on_call_state: Callable[[ActiveCall], None] | None = None,
        on_call_ended: Callable[[ActiveCall, str], None] | None = None,
    ) -> None:
        self.proxy_host = proxy_host
        self.proxy_port = proxy_port
        self.requested_sip_port = local_sip_port
        self.local_sip_port = local_sip_port
        self.local_rtp_port = local_rtp_port
        self.username = username
        self.input_device = input_device
        self.output_device = output_device
        self.speaker_gain = speaker_gain
        self.mic_gain = mic_gain

        self._on_registered = on_registered
        self._on_incoming_call = on_incoming_call
        self._on_call_state = on_call_state
        self._on_call_ended = on_call_ended

        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._rx_thread: threading.Thread | None = None
        self._keepalive_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._reg_call_id = f"reg-{uuid.uuid4().hex}@127.0.0.1"
        self._reg_cseq = 1
        self._registered = False
        self._call: ActiveCall | None = None

    @property
    def is_registered(self) -> bool:
        return self._registered

    @property
    def current_call(self) -> ActiveCall | None:
        return self._call

    def start(self) -> None:
        if self._sock is not None:
            return
        self._stop.clear()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", self.requested_sip_port))
        self.local_sip_port = sock.getsockname()[1]
        sock.setblocking(False)
        self._sock = sock

        self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True, name="sip-rx")
        self._rx_thread.start()
        self._keepalive_thread = threading.Thread(target=self._keepalive_loop, daemon=True, name="sip-ka")
        self._keepalive_thread.start()
        self.register()

    def stop(self) -> None:
        self._stop.set()
        if self._call is not None:
            self.hangup()
        if self._registered:
            try:
                self._send_register(expires=0)
            except Exception:
                pass
        if self._rx_thread is not None:
            self._rx_thread.join(timeout=1.5)
            self._rx_thread = None
        if self._keepalive_thread is not None:
            self._keepalive_thread.join(timeout=1.5)
            self._keepalive_thread = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._registered = False

    def set_audio_devices(self, input_device: str, output_device: str) -> None:
        self.input_device = input_device
        self.output_device = output_device

    def set_audio_gains(self, speaker_gain: float, mic_gain: float) -> None:
        self.speaker_gain = float(max(0.5, min(4.0, speaker_gain)))
        self.mic_gain = float(max(0.5, min(3.0, mic_gain)))
        with self._lock:
            if self._call is not None and self._call.media is not None:
                self._call.media.speaker_gain = self.speaker_gain
                self._call.media.mic_gain = self.mic_gain

    def register(self) -> None:
        self._send_register(expires=120)

    def _local_uri(self) -> str:
        return f"sip:{self.username}@127.0.0.1:{self.local_sip_port}"

    def _send_raw(self, text: str) -> None:
        if self._sock is None:
            return
        try:
            self._sock.sendto(text.encode("utf-8"), (self.proxy_host, self.proxy_port))
        except OSError as exc:
            log.debug("SIP send error: %s", exc)

    def _make_branch(self) -> str:
        return f"z9hG4bK-{uuid.uuid4().hex[:16]}"

    def _send_register(self, expires: int = 120) -> None:
        with self._lock:
            cseq = self._reg_cseq
            self._reg_cseq += 1
        tag = uuid.uuid4().hex[:10]
        proxy_uri = f"sip:{self.proxy_host}:{self.proxy_port}"
        aor = f"sip:{self.username}@{self.proxy_host}:{self.proxy_port}"
        msg = "\r\n".join(
            [
                f"REGISTER {proxy_uri} SIP/2.0",
                f"Via: SIP/2.0/UDP 127.0.0.1:{self.local_sip_port};rport;branch={self._make_branch()}",
                "Max-Forwards: 70",
                f"From: <{aor}>;tag={tag}",
                f"To: <{aor}>",
                f"Call-ID: {self._reg_call_id}",
                f"CSeq: {cseq} REGISTER",
                f"Contact: <{self._local_uri()}>",
                f"Expires: {expires}",
                "User-Agent: JioCalls/1.0",
                "Content-Length: 0",
                "",
                "",
            ]
        )
        self._send_raw(msg)

    def dial(self, number: str) -> ActiveCall | None:
        target = number.strip()
        if not target or self._sock is None:
            return None
        with self._lock:
            if self._call is not None and self._call.state != "ended":
                return None
            call_id = f"out-{uuid.uuid4().hex}@127.0.0.1"
            local_tag = uuid.uuid4().hex[:10]
            call = ActiveCall(
                call_id=call_id,
                direction="outgoing",
                peer_number=target,
                state="calling_out",
                started_at=time.time(),
                local_tag=local_tag,
                remote_to=f"<sip:{target}@{self.proxy_host}:{self.proxy_port}>",
                remote_from=f"<{self._local_uri()}>;tag={local_tag}",
                invite_cseq=1,
                invite_branch=self._make_branch(),
            )
            self._call = call

        sdp = build_sdp("127.0.0.1", self.local_rtp_port)
        req_uri = f"sip:{target}@{self.proxy_host}:{self.proxy_port}"
        msg = "\r\n".join(
            [
                f"INVITE {req_uri} SIP/2.0",
                f"Via: SIP/2.0/UDP 127.0.0.1:{self.local_sip_port};rport;branch={call.invite_branch}",
                "Max-Forwards: 70",
                f"From: {call.remote_from}",
                f"To: {call.remote_to}",
                f"Call-ID: {call.call_id}",
                f"CSeq: {call.invite_cseq} INVITE",
                f"Contact: <{self._local_uri()}>",
                "User-Agent: JioCalls/1.0",
                "Content-Type: application/sdp",
                f"Content-Length: {len(sdp.encode('utf-8'))}",
                "",
                sdp,
            ]
        )
        self._send_raw(msg)
        self._notify_call_state(call)
        return call

    def answer(self) -> bool:
        with self._lock:
            call = self._call
            if call is None or call.state != "ringing_in" or call.invite_msg is None:
                return False
            invite = call.invite_msg
            remote_sdp = parse_sdp_audio(invite.body)
            call.remote_rtp = remote_sdp
            call.state = "connected"
            call.answered_at = time.time()

        sdp = build_sdp("127.0.0.1", self.local_rtp_port)
        self._send_response(invite, 200, "OK", to_tag=call.local_tag, sdp=sdp)
        self._start_media(call)
        self._notify_call_state(call)
        return True

    def decline(self) -> None:
        with self._lock:
            call = self._call
            if call is None or call.state != "ringing_in" or call.invite_msg is None:
                return
            invite = call.invite_msg
            local_tag = call.local_tag
        self._send_response(invite, 486, "Busy Here", to_tag=local_tag)
        self._finish_call("Declined")

    def hangup(self) -> None:
        with self._lock:
            call = self._call
            if call is None or call.state == "ended":
                return
            state = call.state
            direction = call.direction
        if state == "ringing_in":
            self.decline()
            return
        if direction == "outgoing" and state in ("calling_out", "ringing_out"):
            self._send_cancel(call)
            self._finish_call("Cancelled")
            return
        self._send_bye(call)
        self._finish_call("Ended")

    def toggle_mute(self) -> bool:
        with self._lock:
            if self._call is None:
                return False
            self._call.muted = not self._call.muted
            if self._call.media is not None:
                self._call.media.muted = self._call.muted
            return self._call.muted

    def toggle_hold(self) -> bool:
        with self._lock:
            if self._call is None:
                return False
            self._call.on_hold = not self._call.on_hold
            if self._call.media is not None:
                self._call.media.on_hold = self._call.on_hold
            return self._call.on_hold

    def send_dtmf(self, digit: str) -> None:
        with self._lock:
            if self._call is not None and self._call.media is not None:
                self._call.media.send_dtmf(digit)

    def _start_media(self, call: ActiveCall) -> None:
        if call.media is not None:
            return
        remote_ip, remote_port, pt = call.remote_rtp or ("127.0.0.1", 52000, PAYLOAD_PCMU)
        session = RtpMediaSession(
            local_port=self.local_rtp_port,
            remote_ip=remote_ip,
            remote_port=remote_port,
            payload_type=pt,
            input_device=self.input_device,
            output_device=self.output_device,
            speaker_gain=self.speaker_gain,
            mic_gain=self.mic_gain,
        )
        try:
            session.start()
            call.media = session
        except Exception as exc:
            log.error("Failed to start RTP media session: %s", exc)

    def _finish_call(self, reason: str) -> None:
        with self._lock:
            call = self._call
            if call is None:
                return
            call.state = "ended"
            media = call.media
            call.media = None
            self._call = None
        if media is not None:
            media.stop()
        if self._on_call_ended:
            try:
                self._on_call_ended(call, reason)
            except Exception:
                log.exception("on_call_ended callback failed")

    def _notify_call_state(self, call: ActiveCall) -> None:
        if self._on_call_state:
            try:
                self._on_call_state(call)
            except Exception:
                log.exception("on_call_state callback failed")

    def _send_response(
        self,
        req: SipMessage,
        code: int,
        reason: str,
        *,
        to_tag: str = "",
        sdp: str = "",
    ) -> None:
        lines = [f"SIP/2.0 {code} {reason}"]
        for k, v in req.raw_headers:
            if k.lower() in ("via", "v"):
                lines.append(f"Via: {v}")
        lines.append(f"From: {req.header('from')}")
        to_val = req.header("to")
        if to_tag and "tag=" not in to_val.lower():
            to_val = f"{to_val};tag={to_tag}"
        lines.append(f"To: {to_val}")
        lines.append(f"Call-ID: {req.header('call-id')}")
        lines.append(f"CSeq: {req.header('cseq')}")
        lines.append(f"Contact: <{self._local_uri()}>")
        lines.append("User-Agent: JioCalls/1.0")
        if sdp:
            lines.append("Content-Type: application/sdp")
            lines.append(f"Content-Length: {len(sdp.encode('utf-8'))}")
            lines.append("")
            lines.append(sdp)
        else:
            lines.append("Content-Length: 0")
            lines.append("")
            lines.append("")
        self._send_raw("\r\n".join(lines))

    def _send_ack_for_msg(self, resp: SipMessage) -> None:
        cseq_num = resp.header("cseq").split()[0] if resp.header("cseq") else "1"
        to_hdr = resp.header("to")
        from_hdr = resp.header("from")
        target = extract_sip_user(to_hdr) or "unknown"
        req_uri = f"sip:{target}@{self.proxy_host}:{self.proxy_port}"
        msg = "\r\n".join(
            [
                f"ACK {req_uri} SIP/2.0",
                f"Via: SIP/2.0/UDP 127.0.0.1:{self.local_sip_port};rport;branch={self._make_branch()}",
                "Max-Forwards: 70",
                f"From: {from_hdr}",
                f"To: {to_hdr}",
                f"Call-ID: {resp.header('call-id')}",
                f"CSeq: {cseq_num} ACK",
                "User-Agent: JioCalls/1.0",
                "Content-Length: 0",
                "",
                "",
            ]
        )
        self._send_raw(msg)

    def _send_ack(self, call: ActiveCall, resp: SipMessage) -> None:
        contact = resp.header("contact")
        m_contact = re.search(r"<(sips?:[^>]+)>", contact, re.IGNORECASE)
        req_uri = m_contact.group(1) if m_contact else f"sip:{call.peer_number}@{self.proxy_host}:{self.proxy_port}"
        to_hdr = resp.header("to") or call.remote_to
        msg = "\r\n".join(
            [
                f"ACK {req_uri} SIP/2.0",
                f"Via: SIP/2.0/UDP 127.0.0.1:{self.local_sip_port};rport;branch={self._make_branch()}",
                "Max-Forwards: 70",
                f"From: {call.remote_from}",
                f"To: {to_hdr}",
                f"Call-ID: {call.call_id}",
                f"CSeq: {call.invite_cseq} ACK",
                "User-Agent: JioCalls/1.0",
                "Content-Length: 0",
                "",
                "",
            ]
        )
        self._send_raw(msg)

    def _send_cancel(self, call: ActiveCall) -> None:
        req_uri = f"sip:{call.peer_number}@{self.proxy_host}:{self.proxy_port}"
        branch = call.invite_branch or self._make_branch()
        msg = "\r\n".join(
            [
                f"CANCEL {req_uri} SIP/2.0",
                f"Via: SIP/2.0/UDP 127.0.0.1:{self.local_sip_port};rport;branch={branch}",
                "Max-Forwards: 70",
                f"From: {call.remote_from}",
                f"To: {call.remote_to}",
                f"Call-ID: {call.call_id}",
                f"CSeq: {call.invite_cseq} CANCEL",
                "User-Agent: JioCalls/1.0",
                "Content-Length: 0",
                "",
                "",
            ]
        )
        self._send_raw(msg)

    def _send_bye(self, call: ActiveCall) -> None:
        req_uri = f"sip:{call.peer_number}@{self.proxy_host}:{self.proxy_port}"
        if call.direction == "outgoing":
            from_hdr = call.remote_from
            to_hdr = (
                f"{call.remote_to};tag={call.remote_tag}"
                if call.remote_tag and "tag=" not in call.remote_to.lower()
                else call.remote_to
            )
        else:
            from_hdr = (
                f"{call.remote_to};tag={call.local_tag}"
                if call.local_tag and "tag=" not in call.remote_to.lower()
                else call.remote_to
            )
            to_hdr = call.remote_from
        cseq = call.invite_cseq + 1
        msg = "\r\n".join(
            [
                f"BYE {req_uri} SIP/2.0",
                f"Via: SIP/2.0/UDP 127.0.0.1:{self.local_sip_port};rport;branch={self._make_branch()}",
                "Max-Forwards: 70",
                f"From: {from_hdr}",
                f"To: {to_hdr}",
                f"Call-ID: {call.call_id}",
                f"CSeq: {cseq} BYE",
                "User-Agent: JioCalls/1.0",
                "Content-Length: 0",
                "",
                "",
            ]
        )
        self._send_raw(msg)

    def _keepalive_loop(self) -> None:
        while not self._stop.is_set():
            wait_sec = 45.0 if self._registered else 5.0
            if self._stop.wait(wait_sec):
                return
            try:
                self.register()
            except Exception as exc:
                log.debug("Periodic REGISTER failed: %s", exc)

    def _rx_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                readable, _, _ = select.select([self._sock], [], [], 0.2)
                if not readable:
                    continue
                data, _addr = self._sock.recvfrom(8192)
                msg = parse_sip_message(data)
                if msg is None:
                    continue
                if msg.is_request:
                    self._handle_request(msg)
                else:
                    self._handle_response(msg)
            except OSError:
                if self._stop.is_set():
                    break
            except Exception:
                log.exception("SIP rx error")

    def _handle_request(self, msg: SipMessage) -> None:
        method = msg.method.upper()
        call_id = msg.header("call-id")

        if method == "OPTIONS":
            self._send_response(msg, 200, "OK")
            return

        if method == "INVITE":
            with self._lock:
                existing = self._call
                if existing is not None and existing.state != "ended":
                    if existing.call_id != call_id:
                        busy = True
                        is_reinvite = False
                        is_retransmit = False
                    elif existing.state == "connected":
                        busy = False
                        is_reinvite = True
                        is_retransmit = False
                    else:
                        busy = False
                        is_reinvite = False
                        is_retransmit = True
                else:
                    busy = False
                    is_reinvite = False
                    is_retransmit = False

            if busy:
                self._send_response(msg, 486, "Busy Here", to_tag=uuid.uuid4().hex[:8])
                return

            if is_reinvite and existing is not None:
                # RFC 3261 in-dialog re-INVITE (e.g. PJSIP locking single codec PCMU).
                new_sdp = parse_sdp_audio(msg.body)
                if new_sdp is not None:
                    existing.remote_rtp = new_sdp
                    if existing.media is not None:
                        existing.media.remote_ip, existing.media.remote_port, pt = new_sdp
                        if pt in (0, 8):
                            existing.media.payload_type = pt
                sdp = build_sdp("127.0.0.1", self.local_rtp_port, send_only=existing.on_hold)
                self._send_response(msg, 200, "OK", to_tag=existing.local_tag, sdp=sdp)
                return

            if is_retransmit and existing is not None:
                self._send_response(msg, 180, "Ringing", to_tag=existing.local_tag)
                return

            caller = extract_sip_user(msg.header("from"))
            local_tag = uuid.uuid4().hex[:10]
            call = ActiveCall(
                call_id=call_id,
                direction="incoming",
                peer_number=caller,
                state="ringing_in",
                started_at=time.time(),
                local_tag=local_tag,
                remote_tag=extract_tag(msg.header("from")),
                remote_from=msg.header("from"),
                remote_to=msg.header("to"),
                remote_contact=msg.header("contact"),
                invite_msg=msg,
                remote_rtp=parse_sdp_audio(msg.body),
            )
            with self._lock:
                self._call = call
            self._send_response(msg, 180, "Ringing", to_tag=local_tag)
            if self._on_incoming_call:
                try:
                    self._on_incoming_call(call)
                except Exception:
                    log.exception("on_incoming_call callback failed")
            return

        if method == "ACK":
            return

        if method == "CANCEL":
            self._send_response(msg, 200, "OK")
            with self._lock:
                call = self._call
            if call is not None and call.call_id == call_id and call.invite_msg is not None:
                self._send_response(call.invite_msg, 487, "Request Terminated", to_tag=call.local_tag)
                self._finish_call("Missed")
            return

        if method == "BYE":
            self._send_response(msg, 200, "OK")
            with self._lock:
                call = self._call
            if call is not None and call.call_id == call_id:
                self._finish_call("Ended by caller")
            return

        self._send_response(msg, 200, "OK")

    def _handle_response(self, msg: SipMessage) -> None:
        cseq_hdr = msg.header("cseq")
        method = cseq_hdr.split()[-1].upper() if cseq_hdr else ""
        code = msg.status_code

        if method == "REGISTER":
            ok = 200 <= code < 300
            self._registered = ok
            if self._on_registered:
                try:
                    self._on_registered(ok, f"SIP {code}" if not ok else "Ready")
                except Exception:
                    log.exception("on_registered callback failed")
            return

        if method == "INVITE":
            with self._lock:
                call = self._call
            if call is None or msg.header("call-id") != call.call_id:
                # RFC 3261: Always ACK final error responses (e.g. 487 after CANCEL)
                # so the B2BUA stops retransmitting them for 32 seconds.
                if code >= 300:
                    self._send_ack_for_msg(msg)
                return
            if code in (180, 183):
                call.state = "ringing_out"
                self._notify_call_state(call)
            elif 200 <= code < 300:
                call.remote_tag = extract_tag(msg.header("to"))
                call.remote_to = msg.header("to") or call.remote_to
                call.remote_rtp = parse_sdp_audio(msg.body)
                call.state = "connected"
                call.answered_at = time.time()
                self._send_ack(call, msg)
                self._start_media(call)
                self._notify_call_state(call)
            elif code >= 400:
                self._send_ack(call, msg)
                reason = "Busy" if code == 486 else ("Unavailable" if code in (480, 503) else f"Call failed ({code})")
                self._finish_call(reason)
