"""Windows login auto-start toggle (HKCU Run registry key, no admin required)."""

from __future__ import annotations

import logging
import sys

from . import paths

log = logging.getLogger(__name__)

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "JioCalls"

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows
    winreg = None  # type: ignore[assignment]


def build_startup_command(minimized: bool = True) -> str:
    flag = " --minimized" if minimized else ""
    if paths.is_frozen():
        return f'"{sys.executable}"{flag}'
    return f'"{sys.executable}" -m jiocalls.main{flag}'


def is_autostart_enabled() -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return bool(val)
    except OSError:
        return False


def set_autostart(enabled: bool, minimized: bool = True) -> bool:
    """Enable or disable starting JioCalls at Windows sign-in."""
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, build_startup_command(minimized))
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError as exc:
        log.warning("Failed to update auto-start registry key: %s", exc)
        return False
