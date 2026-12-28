"""Filesystem and PyInstaller resource path helpers."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "JioCalls"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def bundle_root() -> Path:
    if is_frozen():
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[2]


def executable_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def asset_path(name: str) -> Path:
    return bundle_root() / "assets" / name


def bridge_executable_path() -> Path:
    """Return a STABLE path for b2bua_msvc.exe so Windows Firewall doesn't re-prompt.

    PyInstaller --onefile extracts bundled files into a new random %TEMP%\\_MEIxxxxx
    folder on every launch, causing Windows Firewall to treat b2bua_msvc.exe as a
    brand-new app every time JioCalls opens. When running frozen, we copy it once
    to %APPDATA%\\JioCalls\\bin\\b2bua_msvc.exe (updating only if bytes differ).
    """
    import shutil

    # 1. Prefer a co-located binary next to JioCalls.exe (stable across launches).
    beside_exe = executable_dir() / "b2bua_msvc.exe"
    if beside_exe.exists():
        return beside_exe

    bundled = bundle_root() / "third_party" / "bin" / "b2bua_msvc.exe"
    if is_frozen() and bundled.exists():
        stable_dir = app_data_dir() / "bin"
        stable_dir.mkdir(parents=True, exist_ok=True)
        stable_exe = stable_dir / "b2bua_msvc.exe"
        try:
            needs_copy = (
                not stable_exe.exists()
                or stable_exe.stat().st_size != bundled.stat().st_size
            )
            if needs_copy:
                tmp = stable_exe.with_suffix(".tmp")
                shutil.copy2(bundled, tmp)
                tmp.replace(stable_exe)
            return stable_exe
        except OSError:
            # If currently running/locked, fall back cleanly to the existing stable file.
            if stable_exe.exists():
                return stable_exe

    for path in (bundled, executable_dir() / "third_party" / "bin" / "b2bua_msvc.exe"):
        if path.exists():
            return path
    return bundled


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA")
    if base:
        root = Path(base) / APP_DIR_NAME
    else:
        root = Path.home() / f".{APP_DIR_NAME.lower()}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def settings_file() -> Path:
    return app_data_dir() / "settings.json"


def credentials_file() -> Path:
    return app_data_dir() / "credentials.dpapi"


def google_token_file() -> Path:
    return app_data_dir() / "google_token.dpapi"


def google_client_secret_file() -> Path:
    return app_data_dir() / "google_client_secret.json"


def contacts_db_file() -> Path:
    return app_data_dir() / "jiocalls.db"


def logs_dir() -> Path:
    path = app_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def runtime_env_file() -> Path:
    return app_data_dir() / "runtime_bridge.env"
