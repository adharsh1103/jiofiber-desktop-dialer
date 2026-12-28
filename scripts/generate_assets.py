"""Generate clean default assets: assets/app.ico and assets/ringtone.wav."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def generate_icon(out_path: Path) -> None:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded blue badge background.
    draw.rounded_rectangle((12, 12, size - 12, size - 12), radius=58, fill=(15, 92, 229, 255))
    # Subtle inner highlight ring.
    draw.rounded_rectangle((22, 22, size - 22, size - 22), radius=50, outline=(96, 165, 250, 140), width=4)

    # Clean phone handset icon drawn with smooth arcs/capsules.
    white = (255, 255, 255, 255)
    # Build handset silhouette using a bold curved path approximated with circles.
    cx, cy = size // 2 + 8, size // 2 + 8
    radius = 68
    for deg in range(135, 316, 2):
        rad = math.radians(deg)
        px = cx + int(math.cos(rad) * radius)
        py = cy + int(math.sin(rad) * radius)
        r = 16
        draw.ellipse((px - r, py - r, px + r, py + r), fill=white)

    # Upper and lower ear/mouth caps.
    draw.rounded_rectangle((66, 72, 114, 124), radius=16, fill=white)
    draw.rounded_rectangle((144, 146, 196, 194), radius=16, fill=white)

    # Carve slight blue curve near center so handset silhouette pops cleanly.
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


def generate_ringtone(out_path: Path) -> None:
    """Create a warm, pleasant, modern marimba-like looping phone ringtone."""
    sample_rate = 24000
    notes = [
        (523.25, 0.00, 0.18),  # C5
        (659.25, 0.14, 0.18),  # E5
        (783.99, 0.28, 0.22),  # G5
        (1046.50, 0.44, 0.36), # C6
        (783.99, 0.88, 0.18),  # G5
        (659.25, 1.02, 0.28),  # E5
    ]
    total_sec = 2.6
    buf = np.zeros(int(sample_rate * total_sec), dtype=np.float32)

    for freq, start, dur in notes:
        n = int(sample_rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        env = np.minimum(t / 0.012, 1.0) * np.exp(-t * 5.2)
        wave_data = (
            0.65 * np.sin(2 * np.pi * freq * t)
            + 0.25 * np.sin(2 * np.pi * freq * 2.0 * t) * np.exp(-t * 9.0)
        ) * env
        idx = int(start * sample_rate)
        end = min(idx + n, buf.size)
        buf[idx:end] += wave_data[: end - idx]

    peak = float(np.max(np.abs(buf))) or 1.0
    pcm = np.clip((buf / peak) * 0.96 * 32767.0, -32767, 32767).astype(np.int16)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "assets"
    generate_icon(root / "app.ico")
    generate_ringtone(root / "ringtone.wav")
    print(f"Generated assets in {root}")
