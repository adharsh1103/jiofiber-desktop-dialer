"""Silently manage the bundled JioFiber B2BUA child process (b2bua_msvc.exe)."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import paths
from .config import SipCredentials
from .router_discovery import detect_local_ipv4
from .tls_relay import SipTlsRelay

log = logging.getLogger(__name__)


def _create_kill_on_close_job():
    """Create a Windows Job Object so child processes die if JioCalls crashes."""
    try:
        import win32job  # type: ignore[import-untyped]

        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        return job
    except Exception:
        return None


def _assign_process_to_job(job, pid: int) -> None:
    if job is None:
        return
    try:
        import win32api  # type: ignore[import-untyped]
        import win32con  # type: ignore[import-untyped]
        import win32job  # type: ignore[import-untyped]

        handle = win32api.OpenProcess(win32con.PROCESS_ALL_ACCESS, False, pid)
        try:
            win32job.AssignProcessToJobObject(job, handle)
        finally:
            win32api.CloseHandle(handle)
    except Exception as exc:
        log.debug("Could not assign bridge PID %s to job object: %s", pid, exc)


class BridgeManager:
    """Runs b2bua_msvc.exe headlessly on loopback to bridge Jio IMS TLS:5068 <-> UDP:5061."""

    def __init__(
        self,
        *,
        on_status: Callable[[str, str], None] | None = None,
        on_reauth_required: Callable[[str], None] | None = None,
        bridge_path: Path | None = None,
        env_path: Path | None = None,
    ) -> None:
        self._on_status = on_status
        self._on_reauth_required = on_reauth_required
        self.bridge_path = bridge_path or paths.bridge_executable_path()
        self.env_path = env_path or paths.runtime_env_file()
        self._proc: subprocess.Popen[str] | None = None
        self._relay: SipTlsRelay | None = None
        self._job = _create_kill_on_close_job()
        self._reader_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stopping = False
        self._state = "stopped"  # stopped | starting | registered | error | reauth
        self._last_message = ""
        self._recent_logs: list[str] = []
        self._last_incoming_caller: tuple[str, float] | None = None

    @property
    def state(self) -> str:
        return self._state

    @property
    def last_message(self) -> str:
        return self._last_message

    @property
    def recent_logs(self) -> list[str]:
        return list(self._recent_logs)

    def _record_incoming_caller(self, number: str) -> None:
        if number:
            self._last_incoming_caller = (number, time.monotonic())
            log.info("Captured real incoming caller ID from Jio IMS INVITE")

    def consume_incoming_caller(self, max_age_sec: float = 15.0) -> str:
        """Return and clear the most recent real caller ID captured by the TLS relay."""
        entry = self._last_incoming_caller
        self._last_incoming_caller = None
        if entry is None:
            return ""
        number, ts = entry
        if (time.monotonic() - ts) <= max_age_sec:
            return number
        return ""

    def is_available(self) -> bool:
        return self.bridge_path.exists()

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _emit_status(self, state: str, message: str) -> None:
        self._state = state
        self._last_message = message
        if self._on_status:
            try:
                self._on_status(state, message)
            except Exception:
                log.exception("on_status callback failed")

    def _write_runtime_env(
        self,
        creds: SipCredentials,
        local_sip_port: int,
        rtp_port: int,
        proxy_host: str | None = None,
        proxy_port: int | None = None,
    ) -> None:
        local_ip = detect_local_ipv4(creds.registrar_host)
        content = creds.to_env_content(
            local_ipv4=local_ip,
            local_sip_port=local_sip_port,
            rtp_port=rtp_port,
            proxy_host=proxy_host,
            proxy_port=proxy_port,
        )
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        self.env_path.write_text(content, encoding="utf-8")

    def _cleanup_runtime_env(self) -> None:
        try:
            if self.env_path.exists():
                self.env_path.unlink()
        except OSError:
            pass

    def start(self, creds: SipCredentials, local_sip_port: int = 5061, rtp_port: int = 52000) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if not self.bridge_path.exists():
                self._emit_status("error", f"Bridge executable missing: {self.bridge_path.name}")
                return False

            self._stopping = False
            self._recent_logs.clear()

            local_ip = detect_local_ipv4(creds.registrar_host)
            relay = SipTlsRelay(
                router_host=creds.registrar_host,
                router_port=creds.registrar_port,
                local_ip=local_ip,
                on_incoming_caller=self._record_incoming_caller,
            )
            if relay.start():
                self._relay = relay
                p_host = "127.0.0.1"
                p_port = relay.local_tls_port
            else:
                self._relay = None
                p_host = creds.registrar_host
                p_port = creds.registrar_port

            self._write_runtime_env(
                creds,
                local_sip_port=local_sip_port,
                rtp_port=rtp_port,
                proxy_host=p_host,
                proxy_port=p_port,
            )

            env = os.environ.copy()
            env["B2BUA_ENV_FILE"] = str(self.env_path)
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

            self._emit_status("starting", "Connecting to JioFiber router...")
            try:
                self._proc = subprocess.Popen(
                    [str(self.bridge_path), "--console", "--env", str(self.env_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    errors="replace",
                    bufsize=1,
                    env=env,
                    cwd=str(self.env_path.parent),
                    creationflags=creation_flags,
                )
            except Exception as exc:
                self._cleanup_runtime_env()
                self._emit_status("error", f"Could not start JioFiber bridge: {exc}")
                return False

            _assign_process_to_job(self._job, self._proc.pid)
            self._reader_thread = threading.Thread(
                target=self._read_output,
                args=(self._proc,),
                daemon=True,
                name="bridge-log-reader",
            )
            self._reader_thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            proc = self._proc
            self._proc = None
            relay = self._relay
            self._relay = None

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        if relay is not None:
            relay.stop()
        self._cleanup_runtime_env()
        if self._state != "error":
            self._emit_status("stopped", "Bridge stopped.")

    def restart(self, creds: SipCredentials, local_sip_port: int = 5061, rtp_port: int = 52000) -> bool:
        self.stop()
        time.sleep(0.35)
        return self.start(creds, local_sip_port=local_sip_port, rtp_port=rtp_port)

    def _read_output(self, proc: subprocess.Popen[str]) -> None:
        reauth_notified = False
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                self._recent_logs.append(line)
                if len(self._recent_logs) > 200:
                    del self._recent_logs[:-200]
                log.debug("[b2bua] %s", line)
                self._inspect_line(line, reauth_notified)
                low = line.lower()
                if (
                    "registered with jio ims" in low
                    or re.search(r"reg status:\s*200\b", low)
                    or re.search(r"status\s*=\s*200\b", low)
                ):
                    reauth_notified = False
                elif re.search(r"reg status:\s*403\b", low) or (
                    "403" in low and ("forbidden" in low or "re-auth" in low or "otp" in low)
                ):
                    reauth_notified = True
        except Exception as exc:
            log.debug("Bridge output reader ended: %s", exc)
        finally:
            if not self._stopping and proc.poll() is not None:
                code = proc.returncode
                self._cleanup_runtime_env()
                self._emit_status("error", f"JioFiber bridge exited (code {code}).")

    def _inspect_line(self, line: str, already_reauth: bool) -> None:
        low = line.lower()
        # Exact strings emitted by b2bua.cpp on_reg_state() and PJSIP logs.
        if (
            "registered with jio ims" in low
            or re.search(r"reg status:\s*200\b", low)
            or re.search(r"status\s*=\s*200\b", low)
            or "registration success" in low
        ):
            self._emit_status("registered", "Connected to JioFiber line")
        elif "port" in low and ("occupied" in low or "already in use" in low or ("bind" in low and "error" in low)):
            self._emit_status("error", "Local SIP port 5061 is already in use by another app.")
        elif (
            re.search(r"reg status:\s*403\b", low)
            or ("403" in low and ("forbidden" in low or "status=403" in low or "otp" in low))
            or "re-authentication required" in low
        ):
            self._emit_status("reauth", "JioFiber asked for a fresh OTP verification.")
            if not already_reauth and self._on_reauth_required:
                try:
                    self._on_reauth_required("Your JioFiber router rotated its SIP password. Please verify OTP again.")
                except Exception:
                    log.exception("on_reauth_required callback failed")
        elif "upstream account not registered" in low or ("503" in low and "upstream" in low):
            self._emit_status("starting", "Waiting for JioFiber line registration...")
