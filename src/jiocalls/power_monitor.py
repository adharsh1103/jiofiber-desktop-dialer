"""Windows sleep/wake power event listener with debounced reconnect callbacks."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
WM_CLOSE = 0x0010


class PowerEventDebouncer:
    """Pure-Python state machine converting OS suspend/resume events into clean callbacks."""

    def __init__(
        self,
        *,
        on_suspend: Callable[[], None] | None = None,
        on_resume: Callable[[], None] | None = None,
        resume_debounce_sec: float = 3.0,
    ) -> None:
        self._on_suspend = on_suspend
        self._on_resume = on_resume
        self._debounce = resume_debounce_sec
        self._last_resume = 0.0
        self._sleeping = False

    @property
    def is_sleeping(self) -> bool:
        return self._sleeping

    def handle_event(self, wparam: int, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        if wparam == PBT_APMSUSPEND:
            self._sleeping = True
            if self._on_suspend:
                self._on_suspend()
            return "suspend"
        if wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
            self._sleeping = False
            if (ts - self._last_resume) < self._debounce:
                return "resume_debounced"
            self._last_resume = ts
            if self._on_resume:
                self._on_resume()
            return "resume"
        return "ignored"


class WindowsPowerMonitor:
    """Hidden Win32 window listening for WM_POWERBROADCAST so calls recover after sleep."""

    def __init__(
        self,
        *,
        on_suspend: Callable[[], None] | None = None,
        on_resume: Callable[[], None] | None = None,
    ) -> None:
        self._debouncer = PowerEventDebouncer(on_suspend=on_suspend, on_resume=on_resume)
        self._thread: threading.Thread | None = None
        self._hwnd = None
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="power-monitor")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._hwnd is not None:
            try:
                import win32gui  # type: ignore[import-untyped]

                win32gui.PostMessage(self._hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _run(self) -> None:
        try:
            import win32api  # type: ignore[import-untyped]
            import win32con  # type: ignore[import-untyped]
            import win32gui  # type: ignore[import-untyped]
        except ImportError:
            log.info("pywin32 unavailable; sleep/wake listener disabled.")
            return

        class_name = "JioCallsPowerMonitor"

        def wnd_proc(hwnd, msg, wparam, lparam):  # noqa: ANN001
            if msg == WM_POWERBROADCAST:
                action = self._debouncer.handle_event(int(wparam))
                log.debug("Power event wparam=0x%x -> %s", wparam, action)
                return True
            if msg == WM_CLOSE:
                win32gui.DestroyWindow(hwnd)
                return 0
            if msg == win32con.WM_DESTROY:
                win32gui.PostQuitMessage(0)
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = class_name
        wc.lpfnWndProc = wnd_proc
        try:
            win32gui.RegisterClass(wc)
        except Exception:
            pass

        try:
            self._hwnd = win32gui.CreateWindow(
                class_name,
                class_name,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                wc.hInstance,
                None,
            )
            win32gui.PumpMessages()
        except Exception as exc:
            log.warning("Power monitor stopped: %s", exc)
        finally:
            self._hwnd = None
            self._running = False
