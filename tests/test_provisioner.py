"""Unit tests for JioFiber OTP provisioning and XML credential parsing."""

from unittest.mock import MagicMock

import pytest

from jiocalls.provisioner import (
    JioFiberProvisioner,
    ProvisioningError,
    _extract_juice_cookie,
    mac_from_hostname,
    parse_provisioning_xml,
    parse_raw_http_response,
    sanitize_hostname,
    uuid_from_mac,
)

SAMPLE_XML = """<?xml version="1.0"?>
<wap-provisioningdoc version="1.1">
  <characteristic type="APPLICATION">
    <parm name="realm" value="br.wln.ims.jio.com"/>
    <parm name="username" value="914000000001@br.wln.ims.jio.com"/>
    <parm name="userpwd" value="dummy_sip_secret_123"/>
    <parm name="public_user_identity" value="sip:+914000000001@br.wln.ims.jio.com"/>
  </characteristic>
</wap-provisioningdoc>
"""


def test_mac_and_uuid_deterministic():
    mac1 = mac_from_hostname("JioWinPC101")
    mac2 = mac_from_hostname("JioWinPC101")
    assert mac1 == mac2
    assert mac1.startswith("00:00:")
    uuid = uuid_from_mac(mac1)
    assert uuid.startswith("00000000-0000-1000-8000-")
    assert len(uuid) == 36


def test_uuid_invalid_mac_raises():
    with pytest.raises(ValueError):
        uuid_from_mac("00:11")


def test_sanitize_hostname():
    assert sanitize_hostname("My-Laptop!").isalnum()
    assert sanitize_hostname("!!!").startswith("JioWinPC")
    assert len(sanitize_hostname("")) >= 4


def test_parse_provisioning_xml_ok():
    creds = parse_provisioning_xml(
        SAMPLE_XML,
        hostname="JioWinPC101",
        mac_address="00:00:aa:bb:cc:dd",
        uuid="00000000-0000-1000-8000-0000AABBCCDD",
        gateway_ip="192.168.29.1",
        fallback_msisdn="4000000001",
    )
    assert creds.public_id == "sip:+914000000001@br.wln.ims.jio.com"
    assert creds.auth_user == "914000000001@br.wln.ims.jio.com"
    assert creds.password == "dummy_sip_secret_123"
    assert creds.realm == "br.wln.ims.jio.com"
    assert creds.registrar_host == "192.168.29.1"
    assert creds.landline_number == "4000000001"
    assert creds.is_valid()


def test_parse_provisioning_xml_missing_password():
    bad_xml = '<wap-provisioningdoc><parm name="public_user_identity" value="sip:+91123@ims"/></wap-provisioningdoc>'
    with pytest.raises(ProvisioningError):
        parse_provisioning_xml(
            bad_xml,
            hostname="H",
            mac_address="00:00:00:00:00:01",
            uuid="00000000-0000-1000-8000-000000000001",
            gateway_ip="192.168.29.1",
        )


def test_two_step_otp_flow_mocked():
    session = MagicMock()

    acct_resp = MagicMock(status_code=200)
    acct_resp.json.return_value = {"msisdn": "4000000001", "mode": "JFV"}
    acct_resp.raise_for_status.return_value = None

    otp_req_resp = MagicMock(status_code=200)
    otp_req_resp.cookies = {"WITRCSeConfigCookie": "abc-123-cookie"}
    otp_req_resp.headers = {"x-amn": "+91******01"}

    verify_resp = MagicMock(status_code=200)
    cfg_resp = MagicMock(status_code=200, text=SAMPLE_XML)

    session.get.side_effect = [acct_resp, otp_req_resp, verify_resp, cfg_resp]

    prov = JioFiberProvisioner(session=session)
    challenge = prov.request_otp("192.168.29.1", device_hostname="TestPC")
    assert challenge.cookie == "WITRCSeConfigCookie=abc-123-cookie"
    assert challenge.masked_mobile == "+91******01"

    creds = prov.verify_otp_and_provision(challenge, "123456")
    assert creds.password == "dummy_sip_secret_123"
    assert creds.is_valid()


def test_parse_raw_http_response_handles_double_cr_and_cookie():
    # Exact malformed header style returned by JioFiber JCOW411/JUICEJFV-2.2.
    raw = (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: text/plain\r\n"
        b"x-amn: +91******01\r\r\n"
        b"Set-Cookie:  WITRCSeConfigCookie=deadbeef-1111-2222-3333-444455556666\r\r\n"
        b"Server: JCOW411/JUICEJFV-2.2\r\n"
        b"\r\n"
        b"OK"
    )
    status, headers, body = parse_raw_http_response(raw)
    assert status == 200
    assert body == "OK"
    assert headers["x-amn"] == "+91******01"
    cookie = _extract_juice_cookie(headers["set-cookie"])
    assert cookie == "WITRCSeConfigCookie=deadbeef-1111-2222-3333-444455556666"

