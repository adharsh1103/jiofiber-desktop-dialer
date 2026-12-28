"""Transparent local SIP-TLS relay to fix JCOW411 inbound TLS 'no shared cipher'.

b2bua_msvc.exe creates its upstream TLS transport with no server certificate,
so when JioFiber routers (e.g. JCOW411/JUICEJFV-2.2) open a new inbound TLS
connection back to the registered Contact IP:port for incoming calls, OpenSSL
rejects the handshake with 'no shared cipher'.

This relay sits between b2bua_msvc.exe (loopback TLS) and the JioFiber router:
- Generates a persistent self-signed RSA-2048 certificate in %APPDATA%\\JioCalls
- Accepts b2bua_msvc.exe's TLS connection on 127.0.0.1:<local_port>
- Opens an outbound TLS connection to <router_ip>:5068
- Accepts inbound TLS connections from the router on 0.0.0.0:<lan_port>
- Rewrites Via/Contact host:port on outbound SIP messages to <local_ip>:<lan_port>
- Forwards all inbound SIP messages (from either the outbound socket OR a new
  inbound router TLS connection) straight into b2bua_msvc.exe's TLS session.
"""

from __future__ import annotations

import datetime
import ipaddress
import logging
import re
import socket
import ssl
import threading
from collections.abc import Callable
from pathlib import Path

from . import paths

log = logging.getLogger(__name__)


def ensure_self_signed_cert(
    cert_path: Path | None = None,
    key_path: Path | None = None,
    local_ip: str = "192.168.29.8",
) -> tuple[Path, Path]:
    """Generate (if missing) a self-signed RSA-2048 cert/key for the local TLS relay."""
    c_path = cert_path or (paths.app_data_dir() / "relay_cert.pem")
    k_path = key_path or (paths.app_data_dir() / "relay_key.pem")
    if c_path.exists() and k_path.exists():
        return c_path, k_path

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "JioCalls Local Relay")])
    now = datetime.datetime.now(datetime.timezone.utc)
    sans = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
    ]
    try:
        ip_obj = ipaddress.IPv4Address(local_ip)
        if str(ip_obj) != "127.0.0.1":
            sans.append(x509.IPAddress(ip_obj))
    except ValueError:
        pass

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .sign(key, hashes.SHA256())
    )

    c_path.parent.mkdir(parents=True, exist_ok=True)
    k_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    c_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return c_path, k_path


def rewrite_outbound_sip(raw_msg: bytes, *, local_ip: str, lan_port: int) -> tuple[bytes, int | None]:
    """Rewrite Via/Contact port (and host) on outbound SIP messages to our LAN TLS listener.

    Returns (rewritten_bytes, detected_b2bua_port).
    """
    sep = b"\r\n\r\n"
    idx = raw_msg.find(sep)
    if idx == -1:
        return raw_msg, None
    head = raw_msg[:idx].decode("latin-1")
    body = raw_msg[idx + 4 :]

    detected_port: int | None = None
    out_lines: list[str] = []
    for line in head.split("\r\n"):
        low = line.lower()
        if low.startswith("via:"):
            # Match SIP/2.0/TLS <host>:<port>...
            m = re.search(r"(SIP/2\.0/TLS\s+)([^\s;:]+):(\d+)", line, re.IGNORECASE)
            if m:
                if detected_port is None:
                    detected_port = int(m.group(3))
                line = f"{line[:m.start()]}{m.group(1)}{local_ip}:{lan_port}{line[m.end():]}"
            line = re.sub(r";\s*alias\b", "", line, flags=re.IGNORECASE)
        elif low.startswith("contact:"):
            m = re.search(r"(sips?:[^@>;]+@)([^\s;:>]+):(\d+)", line, re.IGNORECASE)
            if m:
                if detected_port is None:
                    detected_port = int(m.group(3))
                line = f"{line[:m.start()]}{m.group(1)}{local_ip}:{lan_port}{line[m.end():]}"
        out_lines.append(line)

    rebuilt = ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1") + body
    return rebuilt, detected_port


def extract_caller_id_from_invite(raw_msg: bytes) -> str:
    """Extract the real caller phone number from an inbound Jio IMS INVITE."""
    if not raw_msg.startswith(b"INVITE "):
        return ""
    sep = b"\r\n\r\n"
    idx = raw_msg.find(sep)
    head = (raw_msg[:idx] if idx != -1 else raw_msg).decode("latin-1", errors="replace")

    def pick_from_value(val: str) -> str:
        m_tel = re.search(r"tel:\s*(\+?\d[\d\-]*)", val, re.IGNORECASE)
        if m_tel:
            return m_tel.group(1)
        m_sip = re.search(r"sips?:\s*([^@;>\s]+)", val, re.IGNORECASE)
        if m_sip:
            cand = m_sip.group(1).strip()
            if cand.lower() not in ("anonymous", "unknown", "b2bua", ""):
                return cand
        return ""

    pai_vals: list[str] = []
    rpid_vals: list[str] = []
    from_vals: list[str] = []
    for line in head.split("\r\n")[1:]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        low = k.strip().lower()
        if low == "p-asserted-identity":
            pai_vals.append(v.strip())
        elif low == "remote-party-id":
            rpid_vals.append(v.strip())
        elif low in ("from", "f"):
            from_vals.append(v.strip())

    for group in (pai_vals, rpid_vals, from_vals):
        for val in group:
            num = pick_from_value(val)
            if num:
                return num
    return ""


def rewrite_inbound_sip(raw_msg: bytes, *, local_ip: str, lan_port: int, b2bua_port: int | None) -> bytes:
    """Point inbound Request-URI / To / Route from relay's lan_port back to b2bua's port."""
    if not b2bua_port:
        return raw_msg
    sep = b"\r\n\r\n"
    idx = raw_msg.find(sep)
    if idx == -1:
        return raw_msg
    head = raw_msg[:idx].decode("latin-1")
    body = raw_msg[idx + 4 :]
    target = f"{local_ip}:{lan_port}"
    replacement = f"{local_ip}:{b2bua_port}"

    lines = head.split("\r\n")
    out_lines: list[str] = []
    for i, line in enumerate(lines):
        if i == 0 and target in line:
            line = line.replace(target, replacement)
        elif line.lower().startswith("via:") and target in line:
            line = line.replace(target, replacement)
        out_lines.append(line)
    return ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1") + body


class SipMessageReader:
    """Incremental framing reader for SIP over stream sockets (TLS/TCP)."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buf.extend(data)
        messages: list[bytes] = []
        while True:
            # Skip leading CRLF keep-alive pings emitted by RFC 5626 clients/servers.
            if self._buf.startswith(b"\r\n\r\n"):
                del self._buf[:4]
                messages.append(b"\r\n\r\n")
                continue
            if self._buf.startswith(b"\r\n"):
                del self._buf[:2]
                continue

            sep_idx = self._buf.find(b"\r\n\r\n")
            if sep_idx == -1:
                break
            head = bytes(self._buf[:sep_idx])
            m = re.search(rb"\r\n(?:content-length|l)\s*:\s*(\d+)", head, re.IGNORECASE)
            content_len = int(m.group(1)) if m else 0
            total_len = sep_idx + 4 + content_len
            if len(self._buf) < total_len:
                break
            messages.append(bytes(self._buf[:total_len]))
            del self._buf[:total_len]
        return messages


class SipTlsRelay:
    """Bi-directional SIP/TLS relay terminating JCOW411 inbound TLS with a real RSA cert."""

    def __init__(
        self,
        *,
        router_host: str,
        router_port: int = 5068,
        local_ip: str,
        local_tls_port: int = 15068,
        lan_tls_port: int = 5069,
        on_incoming_caller: Callable[[str], None] | None = None,
    ) -> None:
        self.router_host = router_host
        self.router_port = router_port
        self.local_ip = local_ip
        self.local_tls_port = local_tls_port
        self.lan_tls_port = lan_tls_port
        self._on_incoming_caller = on_incoming_caller

        self._stop = threading.Event()
        self._local_srv: socket.socket | None = None
        self._lan_srv: socket.socket | None = None
        self._b2bua_sock: ssl.SSLSocket | None = None
        self._upstream_sock: ssl.SSLSocket | None = None
        self._b2bua_write_lock = threading.Lock()
        self._upstream_write_lock = threading.Lock()
        self._b2bua_port: int | None = None
        self._threads: list[threading.Thread] = []
        self._server_ctx: ssl.SSLContext | None = None
        self._client_ctx: ssl.SSLContext | None = None

    def start(self) -> bool:
        if self._local_srv is not None:
            return True
        self._stop.clear()
        try:
            cert_path, key_path = ensure_self_signed_cert(local_ip=self.local_ip)
            srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            srv_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
            srv_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            try:
                srv_ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
            except ssl.SSLError:
                pass
            self._server_ctx = srv_ctx

            cli_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            cli_ctx.check_hostname = False
            cli_ctx.verify_mode = ssl.CERT_NONE
            cli_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            try:
                cli_ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
            except ssl.SSLError:
                pass
            self._client_ctx = cli_ctx

            local_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            local_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            local_srv.bind(("127.0.0.1", self.local_tls_port))
            local_srv.listen(4)
            local_srv.settimeout(0.5)
            self._local_srv = local_srv
            self.local_tls_port = local_srv.getsockname()[1]

            lan_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            lan_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            lan_srv.bind(("0.0.0.0", self.lan_tls_port))
            lan_srv.listen(8)
            lan_srv.settimeout(0.5)
            self._lan_srv = lan_srv
            self.lan_tls_port = lan_srv.getsockname()[1]
        except Exception as exc:
            log.error("Failed to start SIP TLS relay: %s", exc)
            self.stop()
            return False

        for target, name in (
            (self._accept_local_loop, "tls-relay-local"),
            (self._accept_lan_loop, "tls-relay-lan"),
        ):
            t = threading.Thread(target=target, daemon=True, name=name)
            t.start()
            self._threads.append(t)

        log.info(
            "SIP TLS relay listening: loopback=127.0.0.1:%d, lan=%s:%d -> router=%s:%d",
            self.local_tls_port,
            self.local_ip,
            self.lan_tls_port,
            self.router_host,
            self.router_port,
        )
        return True

    def stop(self) -> None:
        self._stop.set()
        for s in (self._local_srv, self._lan_srv, self._b2bua_sock, self._upstream_sock):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        self._local_srv = None
        self._lan_srv = None
        self._b2bua_sock = None
        self._upstream_sock = None

    def _send_to_b2bua(self, data: bytes) -> None:
        with self._b2bua_write_lock:
            sock = self._b2bua_sock
            if sock is None:
                return
            try:
                sock.sendall(data)
            except OSError as exc:
                log.debug("Relay send to b2bua failed: %s", exc)

    def _ensure_upstream(self) -> ssl.SSLSocket | None:
        with self._upstream_write_lock:
            if self._upstream_sock is not None:
                return self._upstream_sock
            assert self._client_ctx is not None
            try:
                raw = socket.create_connection((self.router_host, self.router_port), timeout=5.0)
                raw.settimeout(None)
                tls = self._client_ctx.wrap_socket(raw, server_hostname=self.router_host)
                self._upstream_sock = tls
                threading.Thread(
                    target=self._read_router_socket,
                    args=(tls, True),
                    daemon=True,
                    name="tls-relay-upstream",
                ).start()
                log.info("Relay connected upstream to %s:%d (%s)", self.router_host, self.router_port, tls.version())
                return tls
            except Exception as exc:
                log.warning("Relay failed connecting upstream to %s:%d: %s", self.router_host, self.router_port, exc)
                return None

    def _send_to_router(self, data: bytes) -> None:
        sock = self._ensure_upstream()
        if sock is None:
            return
        with self._upstream_write_lock:
            try:
                sock.sendall(data)
            except OSError as exc:
                log.warning("Relay send to router failed (%s); resetting socket", exc)
                try:
                    sock.close()
                except OSError:
                    pass
                if self._upstream_sock is sock:
                    self._upstream_sock = None

    def _accept_local_loop(self) -> None:
        assert self._local_srv is not None and self._server_ctx is not None
        while not self._stop.is_set():
            try:
                conn, addr = self._local_srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                tls = self._server_ctx.wrap_socket(conn, server_side=True)
            except Exception as exc:
                log.debug("Relay local TLS handshake failed from %s: %s", addr, exc)
                try:
                    conn.close()
                except OSError:
                    pass
                continue

            old = self._b2bua_sock
            self._b2bua_sock = tls
            if old is not None:
                try:
                    old.close()
                except OSError:
                    pass
            log.info("b2bua connected to local TLS relay from %s", addr)
            threading.Thread(
                target=self._read_b2bua_socket,
                args=(tls,),
                daemon=True,
                name="tls-relay-b2bua-rx",
            ).start()

    def _accept_lan_loop(self) -> None:
        assert self._lan_srv is not None and self._server_ctx is not None
        while not self._stop.is_set():
            try:
                conn, addr = self._lan_srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            # Only accept inbound TLS from the local JioFiber router (or local host).
            if addr[0] not in (self.router_host, self.local_ip) and not addr[0].startswith("127."):
                log.warning("Relay ignored unexpected inbound TLS connection from %s", addr[0])
                conn.close()
                continue
            try:
                tls = self._server_ctx.wrap_socket(conn, server_side=True)
            except Exception as exc:
                log.warning("Relay inbound router TLS handshake failed from %s: %s", addr, exc)
                try:
                    conn.close()
                except OSError:
                    pass
                continue

            log.info("Accepted inbound router TLS connection from %s (%s)", addr, tls.version())
            threading.Thread(
                target=self._read_router_socket,
                args=(tls, False),
                daemon=True,
                name="tls-relay-inbound-rx",
            ).start()

    def _read_b2bua_socket(self, sock: ssl.SSLSocket) -> None:
        reader = SipMessageReader()
        try:
            while not self._stop.is_set():
                data = sock.recv(8192)
                if not data:
                    break
                for msg in reader.feed(data):
                    if msg in (b"\r\n", b"\r\n\r\n"):
                        self._send_to_router(msg)
                        continue
                    rewritten, port = rewrite_outbound_sip(
                        msg,
                        local_ip=self.local_ip,
                        lan_port=self.lan_tls_port,
                    )
                    if port is not None:
                        self._b2bua_port = port
                    self._send_to_router(rewritten)
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass
            if self._b2bua_sock is sock:
                self._b2bua_sock = None

    def _read_router_socket(self, sock: ssl.SSLSocket, is_primary_upstream: bool) -> None:
        reader = SipMessageReader()
        try:
            while not self._stop.is_set():
                data = sock.recv(8192)
                if not data:
                    break
                for msg in reader.feed(data):
                    if msg in (b"\r\n", b"\r\n\r\n"):
                        self._send_to_b2bua(msg)
                        continue
                    caller = extract_caller_id_from_invite(msg)
                    if msg.startswith(b"INVITE "):
                        log.info(
                            "Inbound INVITE received on %s socket (caller_id_present=%s)",
                            "upstream" if is_primary_upstream else "inbound-lan",
                            bool(caller),
                        )
                    if caller and self._on_incoming_caller:
                        try:
                            self._on_incoming_caller(caller)
                        except Exception:
                            log.debug("on_incoming_caller callback failed", exc_info=True)
                    rewritten = rewrite_inbound_sip(
                        msg,
                        local_ip=self.local_ip,
                        lan_port=self.lan_tls_port,
                        b2bua_port=self._b2bua_port,
                    )
                    self._send_to_b2bua(rewritten)
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass
            if is_primary_upstream and self._upstream_sock is sock:
                log.info("Relay primary upstream TLS socket closed")
                self._upstream_sock = None
