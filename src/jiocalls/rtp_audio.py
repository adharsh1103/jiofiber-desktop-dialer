"""G.711 PCMU/PCMA codec, RTP media engine, DTMF sender, and audio device helper."""

from __future__ import annotations

import logging
import random
import select
import socket
import struct
import threading
import time
from collections import deque

import numpy as np

try:
    import sounddevice as sd
except Exception:  # pragma: no cover
    sd = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

SAMPLE_RATE = 8000
FRAME_SAMPLES = 160  # 20 ms at 8 kHz
FRAME_DURATION = 0.020
PAYLOAD_PCMU = 0
PAYLOAD_PCMA = 8
PAYLOAD_TELEPHONE_EVENT = 101

_DTMF_CODES = {
    "0": 0, "1": 1, "2": 2, "3": 3, "4": 4,
    "5": 5, "6": 6, "7": 7, "8": 8, "9": 9,
    "*": 10, "#": 11, "A": 12, "B": 13, "C": 14, "D": 15,
}


# ---------------------------------------------------------------------------
# Fast vectorized ITU-T G.711 mu-law (PCMU) and A-law (PCMA) codecs
# ---------------------------------------------------------------------------

def _build_ulaw_decode_table() -> np.ndarray:
    u = (~np.arange(256, dtype=np.int32)) & 0xFF
    sign = u & 0x80
    exponent = (u >> 4) & 0x07
    mantissa = u & 0x0F
    sample = ((mantissa << 3) + 0x84) << exponent
    sample -= 0x84
    sample = np.where(sign != 0, -sample, sample)
    return np.clip(sample, -32768, 32767).astype(np.int16)


def _build_alaw_decode_table() -> np.ndarray:
    a = np.arange(256, dtype=np.int32) ^ 0x55
    sign = a & 0x80
    exponent = (a >> 4) & 0x07
    mantissa = a & 0x0F
    sample = np.where(
        exponent == 0,
        (mantissa << 4) + 8,
        ((mantissa << 4) + 0x108) << np.maximum(exponent - 1, 0),
    )
    sample = np.where(sign != 0, sample, -sample)
    return np.clip(sample, -32768, 32767).astype(np.int16)


_ULAW_DEC = _build_ulaw_decode_table()
_ALAW_DEC = _build_alaw_decode_table()


def encode_pcmu(pcm16: np.ndarray) -> bytes:
    """Encode signed 16-bit PCM array into G.711 mu-law bytes."""
    s = pcm16.astype(np.int32, copy=False)
    sign = np.where(s < 0, 0x80, 0x00)
    mag = np.abs(s)
    mag = np.minimum(mag, 32635) + 0x84

    exp = np.zeros_like(mag)
    for e, mask in enumerate((0x4000, 0x2000, 0x1000, 0x0800, 0x0400, 0x0200, 0x0100)):
        level = 7 - e
        exp = np.where((exp == 0) & ((mag & mask) != 0), level, exp)

    mantissa = (mag >> (exp + 3)) & 0x0F
    ulaw = ~(sign | (exp << 4) | mantissa) & 0xFF
    return ulaw.astype(np.uint8).tobytes()


def decode_pcmu(data: bytes) -> np.ndarray:
    """Decode G.711 mu-law bytes into signed 16-bit PCM array."""
    if not data:
        return np.empty(0, dtype=np.int16)
    idx = np.frombuffer(data, dtype=np.uint8)
    return _ULAW_DEC[idx]


def encode_pcma(pcm16: np.ndarray) -> bytes:
    """Encode signed 16-bit PCM array into G.711 A-law bytes."""
    s = pcm16.astype(np.int32, copy=False)
    sign = np.where(s >= 0, 0x80, 0x00)
    mag = np.abs(s)
    mag = np.minimum(mag, 32767)

    exp = np.zeros_like(mag)
    for level in range(7, 0, -1):
        threshold = 1 << (level + 7)
        exp = np.where((exp == 0) & (mag >= threshold), level, exp)

    shift = np.where(exp == 0, 4, exp + 3)
    mantissa = (mag >> shift) & 0x0F
    alaw = (sign | (exp << 4) | mantissa) ^ 0x55
    return (alaw & 0xFF).astype(np.uint8).tobytes()


def decode_pcma(data: bytes) -> np.ndarray:
    """Decode G.711 A-law bytes into signed 16-bit PCM array."""
    if not data:
        return np.empty(0, dtype=np.int16)
    idx = np.frombuffer(data, dtype=np.uint8)
    return _ALAW_DEC[idx]


def pack_rtp_packet(
    payload: bytes,
    *,
    payload_type: int,
    seq: int,
    timestamp: int,
    ssrc: int,
    marker: bool = False,
) -> bytes:
    first = 0x80  # V=2, P=0, X=0, CC=0
    second = (0x80 if marker else 0x00) | (payload_type & 0x7F)
    header = struct.pack("!BBHII", first, second, seq & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc & 0xFFFFFFFF)
    return header + payload


def unpack_rtp_packet(data: bytes) -> tuple[int, int, int, int, bytes] | None:
    if len(data) < 12:
        return None
    first, second, seq, ts, ssrc = struct.unpack("!BBHII", data[:12])
    version = (first >> 6) & 0x03
    if version != 2:
        return None
    csrc_count = first & 0x0F
    offset = 12 + csrc_count * 4
    if first & 0x10:  # extension header present
        if len(data) < offset + 4:
            return None
        ext_len_words = struct.unpack("!H", data[offset + 2 : offset + 4])[0]
        offset += 4 + ext_len_words * 4
    if offset > len(data):
        return None
    payload = data[offset:]
    if first & 0x20:  # RFC 3550 padding bit present
        if not payload:
            return None
        pad_len = payload[-1]
        if pad_len == 0 or pad_len > len(payload):
            return None
        payload = payload[:-pad_len]
    payload_type = second & 0x7F
    return payload_type, seq, ts, ssrc, payload


# ---------------------------------------------------------------------------
# Audio device enumeration
# ---------------------------------------------------------------------------

def _apply_gain_soft_limit(pcm16: np.ndarray, gain: float) -> np.ndarray:
    """Amplify int16 PCM smoothly using tanh soft-limiting to prevent harsh clipping."""
    if abs(gain - 1.0) < 0.01 or pcm16.size == 0:
        return pcm16
    x = (pcm16.astype(np.float32) / 32768.0) * float(gain)
    # Linear up to 0.75, smooth tanh knee approaching 0.99.
    y = np.where(np.abs(x) <= 0.75, x, np.tanh(x * 1.15))
    return np.clip(y * 32767.0, -32767.0, 32767.0).astype(np.int16)


def list_audio_devices() -> tuple[list[str], list[str]]:
    """Return (input_device_names, output_device_names)."""
    if sd is None:
        return [], []
    inputs: list[str] = []
    outputs: list[str] = []
    try:
        for dev in sd.query_devices():
            name = str(dev.get("name", "")).strip()
            if not name:
                continue
            if dev.get("max_input_channels", 0) > 0 and name not in inputs:
                inputs.append(name)
            if dev.get("max_output_channels", 0) > 0 and name not in outputs:
                outputs.append(name)
    except Exception as exc:
        log.warning("Failed to list audio devices: %s", exc)
    return inputs, outputs


def resolve_device_index(name: str, kind: str) -> int | None:
    if sd is None or not name:
        return None
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    try:
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get(key, 0) > 0 and str(dev.get("name", "")).strip() == name:
                return idx
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# RTP bidirectional audio session
# ---------------------------------------------------------------------------

class RtpMediaSession:
    """Handles bidirectional 8 kHz G.711 RTP audio over UDP."""

    def __init__(
        self,
        *,
        local_port: int,
        remote_ip: str,
        remote_port: int,
        payload_type: int = PAYLOAD_PCMU,
        input_device: str = "",
        output_device: str = "",
        speaker_gain: float = 2.5,
        mic_gain: float = 1.5,
    ) -> None:
        self.local_port = local_port
        self.remote_ip = remote_ip
        self.remote_port = remote_port
        self.payload_type = payload_type if payload_type in (PAYLOAD_PCMU, PAYLOAD_PCMA) else PAYLOAD_PCMU
        self.input_device = input_device
        self.output_device = output_device
        self.speaker_gain = float(max(0.5, min(4.0, speaker_gain)))
        self.mic_gain = float(max(0.5, min(3.0, mic_gain)))

        self.muted = False
        self.on_hold = False

        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._rx_thread: threading.Thread | None = None
        self._stream = None
        self._rx_queue: deque[np.ndarray] = deque(maxlen=40)
        self._seq = random.randint(0, 0xFFFF)
        self._ts = random.randint(0, 0xFFFFFFFF)
        self._ssrc = random.randint(1, 0xFFFFFFFF)
        self._send_lock = threading.Lock()
        self._dtmf_queue: deque[tuple[int, int]] = deque()

    def start(self) -> None:
        self._stop.clear()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("0.0.0.0", self.local_port))
        self._sock.setblocking(False)

        self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True, name="rtp-rx")
        self._rx_thread.start()

        if sd is not None:
            in_idx = resolve_device_index(self.input_device, "input")
            out_idx = resolve_device_index(self.output_device, "output")
            try:
                self._stream = sd.Stream(
                    samplerate=SAMPLE_RATE,
                    blocksize=FRAME_SAMPLES,
                    dtype="int16",
                    channels=1,
                    device=(in_idx, out_idx),
                    callback=self._audio_callback,
                )
                self._stream.start()
            except Exception as exc:
                log.warning("Audio stream failed with selected devices, falling back to default: %s", exc)
                try:
                    self._stream = sd.Stream(
                        samplerate=SAMPLE_RATE,
                        blocksize=FRAME_SAMPLES,
                        dtype="int16",
                        channels=1,
                        callback=self._audio_callback,
                    )
                    self._stream.start()
                except Exception as exc2:
                    log.error("Could not open audio stream: %s", exc2)

    def stop(self) -> None:
        self._stop.set()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._rx_thread is not None:
            self._rx_thread.join(timeout=1.5)
            self._rx_thread = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._rx_queue.clear()

    def send_dtmf(self, digit: str) -> None:
        code = _DTMF_CODES.get(digit.upper())
        if code is None:
            return
        # Queue 5 frames (100 ms) of RFC 2833 telephone-event with end flag on last 2.
        with self._send_lock:
            base_ts = self._ts
            self._dtmf_queue.append((code, base_ts))

    def _rx_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                readable, _, _ = select.select([self._sock], [], [], 0.1)
                if not readable:
                    continue
                data, _ = self._sock.recvfrom(2048)
                pkt = unpack_rtp_packet(data)
                if pkt is None:
                    continue
                pt, _seq, _ts, _ssrc, payload = pkt
                if self.on_hold or not payload:
                    continue
                if pt == PAYLOAD_PCMU:
                    pcm = decode_pcmu(payload)
                elif pt == PAYLOAD_PCMA:
                    pcm = decode_pcma(payload)
                else:
                    continue
                if pcm.size > 0:
                    self._rx_queue.append(pcm)
            except OSError:
                if self._stop.is_set():
                    break
            except Exception as exc:
                log.debug("RTP rx error: %s", exc)

    def _audio_callback(self, indata, outdata, frames, _time_info, _status) -> None:  # noqa: ANN001
        # Output (received audio) with soft-knee gain boost for clear laptop speakers.
        if self.on_hold or not self._rx_queue:
            outdata.fill(0)
        else:
            pcm = self._rx_queue.popleft()
            boosted = _apply_gain_soft_limit(pcm, self.speaker_gain)
            if boosted.size >= frames:
                outdata[:, 0] = boosted[:frames]
            else:
                outdata[: boosted.size, 0] = boosted
                outdata[boosted.size :, 0] = 0

        # Input (transmit audio)
        if self._sock is None or self.on_hold:
            return
        try:
            with self._send_lock:
                if self._dtmf_queue:
                    code, base_ts = self._dtmf_queue.popleft()
                    self._send_rfc2833(code, base_ts)

                if self.muted:
                    pcm_tx = np.zeros(frames, dtype=np.int16)
                else:
                    raw_tx = np.asarray(indata[:, 0], dtype=np.int16)
                    pcm_tx = _apply_gain_soft_limit(raw_tx, self.mic_gain)

                payload = (
                    encode_pcmu(pcm_tx)
                    if self.payload_type == PAYLOAD_PCMU
                    else encode_pcma(pcm_tx)
                )
                pkt = pack_rtp_packet(
                    payload,
                    payload_type=self.payload_type,
                    seq=self._seq,
                    timestamp=self._ts,
                    ssrc=self._ssrc,
                )
                self._seq = (self._seq + 1) & 0xFFFF
                self._ts = (self._ts + frames) & 0xFFFFFFFF
                self._sock.sendto(pkt, (self.remote_ip, self.remote_port))
        except OSError:
            pass

    def _send_rfc2833(self, code: int, base_ts: int) -> None:
        if self._sock is None:
            return
        for idx in range(5):
            end_flag = 0x80 if idx >= 3 else 0x00
            duration = (idx + 1) * FRAME_SAMPLES
            payload = struct.pack("!BBH", code, end_flag | 10, duration)
            pkt = pack_rtp_packet(
                payload,
                payload_type=PAYLOAD_TELEPHONE_EVENT,
                seq=self._seq,
                timestamp=base_ts,
                ssrc=self._ssrc,
                marker=(idx == 0),
            )
            self._seq = (self._seq + 1) & 0xFFFF
            try:
                self._sock.sendto(pkt, (self.remote_ip, self.remote_port))
            except OSError:
                break
            time.sleep(0.002)
