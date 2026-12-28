"""JioFiber local router OTP provisioning client and XML credential parser.

Uses the router's local provisioning endpoint (HTTPS :8443) matching the
protocol verified against JFC-Group / sipserver v1.4.0.
"""

from __future__ import annotations

import logging
import platform
import re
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
                return v.strip()
        return _extract_parm_regex(xml_text, key).strip()

    realm = get_val("realm") or "br.wln.ims.jio.com"
    username = get_val("username")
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

    def __init__(self, session: requests.Session | None = None, timeout: float = 10.0) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout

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

        url = f"https://{gw}:8443/?{_build_query_params(hostname, mac, include_add=True)}"
        try:
            resp = self.session.get(
                url,
                headers={"User-Agent": "JSEAndrd-1.0"},
                verify=False,
                timeout=self.timeout,
            )
        except Exception as exc:
            raise ProvisioningError(
                f"Could not connect to your JioFiber router at {gw}:8443. "
                "Make sure your laptop is connected to your JioFiber Wi-Fi."
            ) from exc

        if resp.status_code != 200:
            raise ProvisioningError(
                f"Router rejected the OTP request (HTTP {resp.status_code}). "
                "Check that you are on your home JioFiber Wi-Fi."
            )

        cookie_val = ""
        if "WITRCSeConfigCookie" in resp.cookies:
            cookie_val = f"WITRCSeConfigCookie={resp.cookies.get('WITRCSeConfigCookie')}"
        elif "Set-Cookie" in resp.headers:
            raw_cookie = resp.headers["Set-Cookie"]
            cookie_val = raw_cookie.split(";", 1)[0].strip()

        masked_mobile = resp.headers.get("x-amn", "").strip()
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
        otp = otp_code.strip()
        if not otp or not otp.isdigit():
            raise ProvisioningError("Please enter the numeric OTP sent to your Jio mobile number.")

        headers = {"User-Agent": "JSEAndrd-1.0"}
        if challenge.cookie:
            headers["Cookie"] = challenge.cookie

        otp_url = f"https://{challenge.gateway_ip}:8443/?OTP={quote(otp)}"
        try:
            otp_resp = self.session.get(
                otp_url,
                headers=headers,
                verify=False,
                timeout=self.timeout,
            )
        except Exception as exc:
            raise ProvisioningError("Lost connection to the JioFiber router while verifying OTP.") from exc

        if otp_resp.status_code != 200:
            raise ProvisioningError(
                f"OTP verification failed (HTTP {otp_resp.status_code}). "
                "Please double-check the code or request a new OTP."
            )

        cfg_url = (
            f"https://{challenge.gateway_ip}:8443/?"
            f"{_build_query_params(challenge.hostname, challenge.mac_address, include_add=False)}"
        )
        try:
            cfg_resp = self.session.get(
                cfg_url,
                headers=headers,
                verify=False,
                timeout=self.timeout,
            )
        except Exception as exc:
            raise ProvisioningError("Failed to download SIP settings from the router.") from exc

        if cfg_resp.status_code != 200 or not cfg_resp.text.strip():
            raise ProvisioningError(
                f"Router did not return SIP settings (HTTP {cfg_resp.status_code}). "
                "The OTP may have expired—please try again."
            )

        return parse_provisioning_xml(
            cfg_resp.text,
            hostname=challenge.hostname,
            mac_address=challenge.mac_address,
            uuid=challenge.uuid,
            gateway_ip=challenge.gateway_ip,
            fallback_msisdn=challenge.msisdn,
        )
