"""Looping incoming-call ringtone player."""

from __future__ import annotations

import logging
import threading
import wave
from pathlib import Path

import numpy as np

from . import paths
from .rtp_audio import resolve_device_index

try:
    import sounddevice as sd
except Exception:  # pragma: no cover
    sd = None  # type: ignore[assignment]

log = logging.getLogger(__name__)


def _load_wav(wav_path: Path) -> tuple[np.ndarray, int] | None:
    if not wav_path.exists():
        return None
    try:
        with wave.open(str(wav_path), "rb") as wf:
            rate = wf.getframerate()
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if width == 2:
            data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        elif width == 1:
            data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            return None
        if channels > 1:
            data = data.reshape(-1, channels).mean(axis=1)
        return data, rate
    except Exception as exc:
        log.warning("Failed to load ringtone %s: %s", wav_path, exc)
        return None


def _synthesize_fallback_ring(sample_rate: int = 24000) -> tuple[np.ndarray, int]:
    """Generate a gentle dual-tone phone ring pattern if wav is unavailable."""
    t_tone = np.linspace(0, 1.2, int(sample_rate * 1.2), endpoint=False)
    tone = 0.25 * (np.sin(2 * np.pi * 440 * t_tone) + np.sin(2 * np.pi * 554.37 * t_tone))
    fade = np.minimum(np.linspace(0, 1, int(sample_rate * 0.04)), 1.0)
    tone[: fade.size] *= fade
    tone[-fade.size :] *= fade[::-1]
    silence = np.zeros(int(sample_rate * 1.4), dtype=np.float32)
    return np.concatenate([tone.astype(np.float32), silence]), sample_rate


class RingManager:
    """Plays a looping ringtone asynchronously on the chosen speaker."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.enabled = True
        self.volume = 0.85
        self.output_device = ""
        self.custom_wav = ""

    @property
    def is_ringing(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start_ring(self, once: bool = False) -> None:
        if not self.enabled and not once:
            return
        self.stop_ring()
        with self._lock:
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop,
                args=(once,),
                daemon=True,
                name="ringtone-player",
            )
            self._thread.start()

    def stop_ring(self) -> None:
        self._stop.set()
        if sd is not None:
            try:
                sd.stop()
            except Exception:
                pass
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.8)

    def _get_audio(self) -> tuple[np.ndarray, int]:
        if self.custom_wav:
            loaded = _load_wav(Path(self.custom_wav))
            if loaded is not None:
                return loaded
        default_wav = paths.asset_path("ringtone.wav")
        loaded = _load_wav(default_wav)
        if loaded is not None:
            return loaded
        return _synthesize_fallback_ring()

    def _loop(self, once: bool) -> None:
        if sd is None:
            return
        samples, rate = self._get_audio()
        scaled = np.clip(samples * float(max(0.0, min(1.0, self.volume))), -1.0, 1.0)
        dev_idx = resolve_device_index(self.output_device, "output")

        while not self._stop.is_set():
            try:
                sd.play(scaled, samplerate=rate, device=dev_idx, blocking=False)
                duration = max(0.2, len(scaled) / float(rate))
                if self._stop.wait(duration):
                    try:
                        sd.stop()
                    except Exception:
                        pass
                    return
            except Exception as exc:
                log.warning("Ringtone playback error: %s", exc)
                return
            if once:
                return
