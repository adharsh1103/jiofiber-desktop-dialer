"""Detect JioFiber router gateway, local LAN IP, and service reachability."""

from __future__ import annotations

import logging
import re
import socket
import subprocess
from dataclasses import dataclass

import requests

log = logging.getLogger(__name__)


@dataclass
class RouterStatus:
    gateway_ip: str
    local_ipv4: str
    is_jiofiber: bool
    http_8080_ok: bool
    https_8443_ok: bool
    msisdn: str = ""
    mode: str = ""
    error: str = ""


def detect_default_gateway() -> str:
    """Return the active IPv4 default gateway using ipconfig (no admin/CIM needed)."""
    try:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(
            ["ipconfig"],
            text=True,
            errors="ignore",
            timeout=5,
            creationflags=creation_flags,
        )
    except Exception as exc:
        log.debug("ipconfig failed: %s", exc)
        return "192.168.29.1"

    candidates = re.findall(r"Default Gateway[ .]*:\s*(\d+\.\d+\.\d+\.\d+)", out)
    # Prefer JioFiber default subnet first.
    for ip in candidates:
        if ip.startswith("192.168.29."):
            return ip
    for ip in candidates:
        if ip != "0.0.0.0":
            return ip
    return "192.168.29.1"


def detect_local_ipv4(target_host: str = "192.168.29.1") -> str:
    """Detect the local IPv4 address used to reach the JioFiber router."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((target_host, 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


def _tcp_open(host: str, port: int, timeout: float = 2.0) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def check_router(gateway_ip: str | None = None, timeout: float = 3.0) -> RouterStatus:
    """Probe the local gateway to verify JioFiber Wi-Fi connectivity."""
    gw = (gateway_ip or detect_default_gateway()).strip()
    local_ip = detect_local_ipv4(gw)
    http_ok = False
    msisdn = ""
    mode = ""
    error = ""

    try:
        resp = requests.get(f"http://{gw}:8080/request_account", timeout=timeout)
        if resp.status_code == 200:
            http_ok = True
            data = resp.json()
            if isinstance(data, dict):
                msisdn = str(data.get("msisdn", ""))
                mode = str(data.get("mode", ""))
    except Exception as exc:
        error = str(exc)

    https_ok = _tcp_open(gw, 8443, timeout=timeout)
    is_jio = http_ok and (mode.upper().startswith("JF") or bool(msisdn))

    if not http_ok and not https_ok and not error:
        error = f"Could not reach JioFiber router at {gw}."

    return RouterStatus(
        gateway_ip=gw,
        local_ipv4=local_ip,
        is_jiofiber=is_jio,
        http_8080_ok=http_ok,
        https_8443_ok=https_ok,
        msisdn=msisdn,
        mode=mode,
        error=error,
    )
