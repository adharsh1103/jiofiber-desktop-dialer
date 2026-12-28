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
    candidates = [
        bundle_root() / "third_party" / "bin" / "b2bua_msvc.exe",
        executable_dir() / "b2bua_msvc.exe",
        executable_dir() / "third_party" / "bin" / "b2bua_msvc.exe",
    ]
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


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
