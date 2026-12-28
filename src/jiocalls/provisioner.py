"""JioFiber local router OTP provisioning client and XML credential parser.

Uses the router's local provisioning endpoint (HTTPS :8443) matching the
protocol verified against JFC-Group / sipserver v1.4.0.
"""

from __future__ import annotations

import html
import logging
import platform
import re
import socket
import ssl
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import requests
import urllib3
import xmltodict

from .config import SipCredentials

log = logging.getLogger(__name__)

# JioFiber routers use a self-signed certificate on the local LAN IP (:8443).
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def _decode_chunked(body: bytes) -> bytes:
    """Decode HTTP/1.1 Transfer-Encoding: chunked body cleanly."""
    out = bytearray()
    pos = 0
    while pos < len(body):
        end = body.find(b"\r\n", pos)
        if end == -1:
            end = body.find(b"\n", pos)
            if end == -1:
                break
            sep_len = 1
        else:
            sep_len = 2
        size_token = body[pos:end].split(b";", 1)[0].strip()
        if not size_token:
            break
        try:
            chunk_size = int(size_token, 16)
        except ValueError:
            break
        if chunk_size == 0:
            break
        pos = end + sep_len
        out.extend(body[pos : pos + chunk_size])
        pos += chunk_size
        if body[pos : pos + 2] == b"\r\n":
            pos += 2
        elif body[pos : pos + 1] == b"\n":
            pos += 1
    return bytes(out)


def parse_raw_http_response(raw_data: bytes) -> tuple[int, dict[str, str], str]:
    """Parse HTTP response tolerating JioFiber router quirks (e.g. \\r\\r\\n before Set-Cookie)."""
    if not raw_data:
        return 0, {}, ""
    # Normalize malformed CRLF variants such as \r\r\n emitted by JCOW411/JUICEJFV-2.2.
    normalized = raw_data.replace(b"\r\r\n", b"\r\n")
    sep = b"\r\n\r\n"
    idx = normalized.find(sep)
    if idx != -1:
        head_bytes, body_bytes = normalized[:idx], normalized[idx + 4 :]
    else:
        idx = normalized.find(b"\n\n")
        if idx == -1:
            return 0, {}, normalized.decode("utf-8", errors="replace")
        head_bytes, body_bytes = normalized[:idx], normalized[idx + 2 :]

    head_lines = head_bytes.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
    status_code = 0
    if head_lines:
        parts = head_lines[0].split(b" ", 2)
        if len(parts) >= 2:
            try:
                status_code = int(parts[1])
            except ValueError:
                status_code = 0

    headers: dict[str, str] = {}
    for line in head_lines[1:]:
        if b":" not in line:
            continue
        k, v = line.split(b":", 1)
        key = k.decode("latin-1").strip().lower()
        val = v.decode("latin-1").strip()
        if key == "set-cookie" and key in headers:
            headers[key] = f"{headers[key]}; {val}"
        else:
            headers[key] = val

    if headers.get("transfer-encoding", "").lower() == "chunked":
        body_bytes = _decode_chunked(body_bytes)

    return status_code, headers, body_bytes.decode("utf-8", errors="replace")


def raw_https_get(
    host: str,
    port: int,
    path_with_query: str,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], str]:
    """Perform a raw TLS HTTP/1.1 GET bypassing urllib3 strict header parsing."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    raw_sock = socket.create_connection((host, port), timeout=timeout)
    raw_sock.settimeout(timeout)
    tls_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
    try:
        lines = [
            f"GET {path_with_query} HTTP/1.1",
            f"Host: {host}",
            "User-Agent: JSEAndrd-1.0",
            "Connection: close",
        ]
        if headers:
            for k, v in headers.items():
                if k.lower() not in ("host", "connection", "user-agent"):
                    lines.append(f"{k}: {v}")
        lines.extend(["", ""])
        tls_sock.sendall("\r\n".join(lines).encode("latin-1"))

        chunks: list[bytes] = []
        while True:
            chunk = tls_sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        try:
            tls_sock.close()
        except OSError:
            pass

    return parse_raw_http_response(b"".join(chunks))


def _extract_juice_cookie(set_cookie_header: str) -> str:
    """Extract 'WITRCSeConfigCookie=<value>' from a Set-Cookie header value."""
    if not set_cookie_header:
        return ""
    first_pair = set_cookie_header.split(";", 1)[0].strip()
    m = re.search(r"WITRCSeConfigCookie\s*=\s*([^\s;,]+)", set_cookie_header, re.IGNORECASE)
    if m:
        return f"WITRCSeConfigCookie={m.group(1)}"
    return first_pair


class ProvisioningError(RuntimeError):
    """Raised when JioFiber router provisioning fails with a user-friendly message."""


@dataclass
class OtpChallenge:
    gateway_ip: str
    hostname: str
    mac_address: str
    uuid: str
    cookie: str
    masked_mobile: str = ""
    msisdn: str = ""


def mac_from_hostname(hostname: str) -> str:
    """Compute the deterministic virtual MAC matching JioFiber's expected scheme."""
    hval = 0
    for ch in hostname.encode("utf-8"):
        hval = ((hval * 33) + ch) & 0xFFFFFFFF
    hex_str = f"{hval:08X}"
    rev = (hex_str[6:8] + hex_str[4:6] + hex_str[2:4] + hex_str[0:2]).lower()
    return f"00:00:{rev[0:2]}:{rev[2:4]}:{rev[4:6]}:{rev[6:8]}"


def uuid_from_mac(mac_address: str) -> str:
    """Build the uppercase +sip.instance UUID required by Jio IMS."""
    cleaned = mac_address.replace(":", "").replace("-", "").upper()
    if len(cleaned) != 12:
        raise ValueError(f"Expected 12 hex characters in MAC, got: {mac_address!r}")
    return f"00000000-0000-1000-8000-{cleaned}"


def sanitize_hostname(raw: str | None = None) -> str:
    name = raw or platform.node() or "JioWinPC"
    safe = re.sub(r"[^A-Za-z0-9]", "", name)[:18]
    if not safe:
        safe = "JioWinPC"
    return f"JC{safe}" if len(safe) < 4 else safe


def _build_query_params(hostname: str, mac_address: str, include_add: bool) -> str:
    params = (
        f"terminal_sw_version=RCSAndrd"
        f"&terminal_vendor={quote(hostname)}"
        f"&terminal_model={quote(hostname)}"
        f"&SMS_port=0&act_type=volatile&IMSI=&msisdn=&IMEI=&vers=0&token="
        f"&rcs_state=0&rcs_version=5.1B&rcs_profile=joyn_blackbird"
        f"&client_vendor=JUIC&default_sms_app=2&default_vvm_app=0"
        f"&device_type=vvm&client_version=JSEAndrd-1.0"
        f"&mac_address={quote(mac_address)}"
        f"&alias={quote(hostname)}&nwk_intf=wifi"
    )
    if include_add:
        params += "&op_type=add"
    return params


def _extract_parm(node: Any, target_name: str) -> str:
    """Recursively search parsed wap-provisioningdoc dict for <parm name=... value=...>."""
    target = target_name.lower()
    if isinstance(node, dict):
        name = str(node.get("@name", "")).lower()
        if name == target and "@value" in node:
            return str(node["@value"])
        for val in node.values():
            found = _extract_parm(val, target)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _extract_parm(item, target)
            if found:
                return found
    return ""


def _extract_parm_regex(xml_text: str, parm_name: str) -> str:
    pattern = re.compile(
        rf'name=["\']{re.escape(parm_name)}["\'][^>]*value=["\']([^"\']*)["\']',
        re.IGNORECASE,
    )
    match = pattern.search(xml_text)
    if match:
        return match.group(1)
    # Fallback when value appears before name.
    alt = re.compile(
        rf'value=["\']([^"\']*)["\'][^>]*name=["\']{re.escape(parm_name)}["\']',
        re.IGNORECASE,
    )
    match = alt.search(xml_text)
    return match.group(1) if match else ""


def parse_provisioning_xml(
    xml_text: str,
    *,
    hostname: str,
    mac_address: str,
    uuid: str,
    gateway_ip: str,
    fallback_msisdn: str = "",
) -> SipCredentials:
    """Parse JioFiber wap-provisioningdoc XML into SipCredentials."""
    if not xml_text or not xml_text.strip():
        raise ProvisioningError("Router returned an empty SIP configuration response.")

    parsed: Any = None
    try:
        parsed = xmltodict.parse(xml_text)
    except Exception:
        parsed = None

    def get_val(key: str) -> str:
        if parsed is not None:
            v = _extract_parm(parsed, key)
            if v:
                return html.unescape(v.strip())
        return html.unescape(_extract_parm_regex(xml_text, key).strip())

    realm = get_val("realm") or get_val("home_network_domain_name") or "br.wln.ims.jio.com"
    username = get_val("username") or get_val("private_user_identity")
    password = get_val("userpwd")
    public_id = get_val("public_user_identity")

    if not public_id or not password:
        raise ProvisioningError(
            "Could not extract SIP credentials from the router response. "
            "Please verify the OTP was entered correctly and try again."
        )

    landline = fallback_msisdn
    if not landline:
        m = re.search(r"(\d{10,12})", public_id)
        if m:
            landline = m.group(1)

    return SipCredentials(
        hostname=hostname,
        mac_address=mac_address,
        uuid=uuid,
        public_id=public_id,
        auth_user=username or public_id,
        password=password,
        realm=realm,
        registrar_host=gateway_ip,
        registrar_port=5068,
        landline_number=landline,
    )


class JioFiberProvisioner:
    """Two-step OTP provisioning client for JioFiber / AirFiber routers."""

    def __init__(
        self,
        session: requests.Session | None = None,
        timeout: float = 10.0,
        raw_get_fn=None,
    ) -> None:
        self._use_session = session is not None
        self.session = session or requests.Session()
        self.timeout = timeout
        self._raw_get = raw_get_fn or raw_https_get

    def _https_get(
        self,
        host: str,
        path_with_query: str,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], str]:
        if self._use_session:
            url = f"https://{host}:8443{path_with_query}"
            resp = self.session.get(
                url,
                headers=headers or {"User-Agent": "JSEAndrd-1.0"},
                verify=False,
                timeout=self.timeout,
            )
            norm_headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
            if "WITRCSeConfigCookie" in resp.cookies:
                norm_headers.setdefault(
                    "set-cookie",
                    f"WITRCSeConfigCookie={resp.cookies.get('WITRCSeConfigCookie')}",
                )
            return resp.status_code, norm_headers, resp.text
        return self._raw_get(host, 8443, path_with_query, headers=headers, timeout=self.timeout)

    def fetch_account_info(self, gateway_ip: str) -> dict[str, Any]:
        try:
            resp = self.session.get(
                f"http://{gateway_ip}:8080/request_account",
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            log.warning("request_account failed for %s: %s", gateway_ip, exc)
            return {}

    def request_otp(
        self,
        gateway_ip: str,
        device_hostname: str | None = None,
    ) -> OtpChallenge:
        """Start OTP registration on the JioFiber router and return the challenge."""
        gw = gateway_ip.strip() or "192.168.29.1"
        hostname = sanitize_hostname(device_hostname)
        mac = mac_from_hostname(hostname)
        uuid = uuid_from_mac(mac)
        account = self.fetch_account_info(gw)
        msisdn = str(account.get("msisdn", ""))

        path = f"/?{_build_query_params(hostname, mac, include_add=True)}"
        try:
            status_code, headers, _body = self._https_get(
                gw,
                path,
                headers={"User-Agent": "JSEAndrd-1.0"},
            )
        except Exception as exc:
            raise ProvisioningError(
                f"Could not connect to your JioFiber router at {gw}:8443. "
                "Make sure your laptop is connected to your JioFiber Wi-Fi."
            ) from exc

        if status_code != 200:
            raise ProvisioningError(
                f"Router rejected the OTP request (HTTP {status_code}). "
                "Check that you are on your home JioFiber Wi-Fi."
            )

        cookie_val = _extract_juice_cookie(headers.get("set-cookie", ""))
        if not cookie_val:
            raise ProvisioningError(
                "Router did not return a session cookie (WITRCSeConfigCookie). "
                "Please try sending OTP again."
            )

        masked_mobile = headers.get("x-amn", "").strip()
        return OtpChallenge(
            gateway_ip=gw,
            hostname=hostname,
            mac_address=mac,
            uuid=uuid,
            cookie=cookie_val,
            masked_mobile=masked_mobile,
            msisdn=msisdn,
        )

    def verify_otp_and_provision(
        self,
        challenge: OtpChallenge,
        otp_code: str,
    ) -> SipCredentials:
        """Verify SMS OTP and retrieve SIP credentials from the router."""
        otp = re.sub(r"[\s-]+", "", otp_code.strip())
        if not otp or not otp.isdigit():
            raise ProvisioningError("Please enter the numeric OTP sent to your Jio mobile number.")

        headers = {"User-Agent": "JSEAndrd-1.0"}
        if challenge.cookie:
            headers["Cookie"] = challenge.cookie

        otp_path = f"/?OTP={quote(otp)}"
        try:
            otp_status, _otp_headers, otp_body = self._https_get(
                challenge.gateway_ip,
                otp_path,
                headers=headers,
            )
        except Exception as exc:
            raise ProvisioningError("Lost connection to the JioFiber router while verifying OTP.") from exc

        if otp_status != 200:
            log.warning("OTP verify returned HTTP %s (body=%r)", otp_status, otp_body[:200])
            raise ProvisioningError(
                f"OTP verification failed (HTTP {otp_status}). "
                "Please double-check the latest code or click Resend OTP."
            )

        cfg_path = f"/?{_build_query_params(challenge.hostname, challenge.mac_address, include_add=False)}"
        try:
            cfg_status, _cfg_headers, cfg_body = self._https_get(
                challenge.gateway_ip,
                cfg_path,
                headers=headers,
            )
        except Exception as exc:
            raise ProvisioningError("Failed to download SIP settings from the router.") from exc

        if cfg_status != 200 or not cfg_body.strip():
            raise ProvisioningError(
                f"Router did not return SIP settings (HTTP {cfg_status}). "
                "The OTP may have expired—please try again."
            )

        return parse_provisioning_xml(
            cfg_body,
            hostname=challenge.hostname,
            mac_address=challenge.mac_address,
            uuid=challenge.uuid,
            gateway_ip=challenge.gateway_ip,
            fallback_msisdn=challenge.msisdn,
        )
