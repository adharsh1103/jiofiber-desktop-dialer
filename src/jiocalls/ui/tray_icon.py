"""Windows system tray icon with live status dot and balloon notifications."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from PIL import Image, ImageDraw

try:
    import pystray
except Exception:  # pragma: no cover
    pystray = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

_STATUS_COLORS = {
    "online": (22, 163, 74, 255),
    "connecting": (234, 179, 8, 255),
    "incall": (37, 99, 235, 255),
    "offline": (220, 38, 38, 255),
}


def _make_tray_image(status: str = "offline") -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=16, fill=(15, 92, 229, 255))
    # Minimal white handset glyph.
    draw.rounded_rectangle((18, 17, 30, 30), radius=5, fill=(255, 255, 255, 255))
    draw.rounded_rectangle((33, 33, 46, 46), radius=5, fill=(255, 255, 255, 255))
    draw.line((23, 25, 38, 40), fill=(255, 255, 255, 255), width=7)
    # Status indicator badge dot bottom-right.
    dot = _STATUS_COLORS.get(status, _STATUS_COLORS["offline"])
    draw.ellipse((41, 41, 61, 61), fill=(255, 255, 255, 255))
    draw.ellipse((44, 44, 58, 58), fill=dot)
    return img


class TrayIconController:
    """Manages the pystray icon on a daemon thread."""

    def __init__(
        self,
        *,
        on_open: Callable[[], None],
        on_test_ring: Callable[[], None],
        on_reconnect: Callable[[], None],
        on_toggle_ring: Callable[[], None],
        on_quit: Callable[[], None],
        is_ring_enabled: Callable[[], bool],
    ) -> None:
        self._on_open = on_open
        self._on_test_ring = on_test_ring
        self._on_reconnect = on_reconnect
        self._on_toggle_ring = on_toggle_ring
        self._on_quit = on_quit
        self._is_ring_enabled = is_ring_enabled
        self._icon = None
        self._thread: threading.Thread | None = None
        self._status = "offline"

    def start(self) -> None:
        if pystray is None or self._icon is not None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Open JioCalls", lambda _icon, _item: self._on_open(), default=True),
            pystray.MenuItem("Test Ring", lambda _icon, _item: self._on_test_ring()),
            pystray.MenuItem("Reconnect Line", lambda _icon, _item: self._on_reconnect()),
            pystray.MenuItem(
                "Mute Ringtone",
                lambda _icon, _item: self._on_toggle_ring(),
                checked=lambda _item: not self._is_ring_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit JioCalls", lambda _icon, _item: self._on_quit()),
        )
        self._icon = pystray.Icon(
            "JioCalls",
            _make_tray_image(self._status),
            "JioCalls — Starting...",
            menu,
        )
        self._thread = threading.Thread(target=self._icon.run, daemon=True, name="tray-icon")
        self._thread.start()

    def update_status(self, status_key: str, tooltip: str) -> None:
        self._status = status_key
        if self._icon is None:
            return
        try:
            self._icon.icon = _make_tray_image(status_key)
            self._icon.title = f"JioCalls — {tooltip}"[:120]
        except Exception as exc:
            log.debug("Tray update error: %s", exc)

    def notify(self, title: str, message: str) -> None:
        if self._icon is None:
            return
        try:
            self._icon.notify(message, title)
        except Exception as exc:
            log.debug("Tray notification error: %s", exc)

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
