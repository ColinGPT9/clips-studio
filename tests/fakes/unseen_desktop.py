"""An unseen Windows desktop for the tests that open real browser windows: on
it no window can reach the person's screen or take their keyboard. It is there
as long as this process, or a program started on it, runs."""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
from ctypes import wintypes as w

# One for each test process, so two runs never close each other's windows.
NAME = f"clips-kitty-tests-{os.getpid()}"


class _Start(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                *[(n, w.DWORD) for n in ("x", "y", "width", "height", "columns", "rows", "fill", "flags")],
                ("show", w.WORD), ("reserved2", w.WORD), ("reserved3", ctypes.c_void_p),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]


class _Process(ctypes.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class UnseenDesktop:
    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user.CreateDesktopW.restype = w.HANDLE
        self.user.SetThreadDesktop.argtypes = [w.HANDLE]
        self.kernel.CloseHandle.argtypes = [w.HANDLE]
        self.handle = self.user.CreateDesktopW(NAME, None, None, 0, 0x10000000, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def start(self, command: list[str], env: dict[str, str]) -> int:
        """Starts a program on it, without a console, and returns its id."""
        start, made = _Start(), _Process()
        start.cb, start.desktop = ctypes.sizeof(start), f"winsta0\\{NAME}"
        block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items())) + "\0")
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
        if not self.kernel.CreateProcessW(None, line, None, None, False, 0x08000000 | 0x00000400, block, None,
                                          ctypes.byref(start), ctypes.byref(made)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.kernel.CloseHandle(made.process)
        self.kernel.CloseHandle(made.thread)
        return made.pid

    def windows(self, close: bool = False) -> list[int]:
        """The process ids behind the browser windows on it; `close` asks each
        window to close, as its X does."""
        found: list[int] = []

        def look() -> None:
            self.user.SetThreadDesktop(self.handle)

            @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
            def each(window, _):
                name = ctypes.create_unicode_buffer(80)
                self.user.GetClassNameW(window, name, 80)
                if name.value == "Chrome_WidgetWin_1" and self.user.IsWindowVisible(window):
                    pid = w.DWORD()
                    self.user.GetWindowThreadProcessId(window, ctypes.byref(pid))
                    found.append(pid.value)
                    if close:
                        self.user.PostMessageW(window, 0x0010, 0, 0)
                return True

            self.user.EnumDesktopWindows(w.HANDLE(self.handle), each, 0)

        thread = threading.Thread(target=look)
        thread.start()
        thread.join()
        return found
