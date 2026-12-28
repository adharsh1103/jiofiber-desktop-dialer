"""Unit tests for G.711 PCMU/PCMA codecs and RTP packet framing."""

import numpy as np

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


def test_pcmu_roundtrip_sine_wave():
    t = np.linspace(0, 0.02, 160, endpoint=False)
    pcm = (np.sin(2 * np.pi * 440 * t) * 16000).astype(np.int16)
    encoded = encode_pcmu(pcm)
    assert len(encoded) == 160
    decoded = decode_pcmu(encoded)
    assert decoded.shape == pcm.shape
    corr = np.corrcoef(pcm.astype(np.float64), decoded.astype(np.float64))[0, 1]
    assert corr > 0.999


def test_pcma_roundtrip_sine_wave():
    t = np.linspace(0, 0.02, 160, endpoint=False)
    pcm = (np.sin(2 * np.pi * 880 * t) * 16000).astype(np.int16)
    encoded = encode_pcma(pcm)
    assert len(encoded) == 160
    decoded = decode_pcma(encoded)
    corr = np.corrcoef(pcm.astype(np.float64), decoded.astype(np.float64))[0, 1]
    assert corr > 0.999


def test_rtp_pack_unpack_wraparound():
    payload = b"\x7f" * 160
    pkt = pack_rtp_packet(payload, payload_type=PAYLOAD_PCMU, seq=65536, timestamp=0xFFFFFFFF, ssrc=12345)
    parsed = unpack_rtp_packet(pkt)
    assert parsed is not None
    pt, seq, ts, ssrc, body = parsed
    assert pt == PAYLOAD_PCMU
    assert seq == 0
    assert ts == 0xFFFFFFFF
    assert ssrc == 12345
    assert body == payload


def test_rtp_unpack_rejects_short_or_bad_version():
    assert unpack_rtp_packet(b"\x00" * 4) is None
    assert unpack_rtp_packet(b"\x40\x00" + b"\x00" * 20) is None  # version 1
    assert PAYLOAD_PCMA == 8
