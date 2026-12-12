"""Administrator rights for the window.

Settings live in a protected folder and the recorder runs as a Windows service, so changing them
needs administrator rights. The window never stores or asks for a password itself: "Unlock" asks
Windows (UAC) to start the window again as administrator, and Windows decides.

Hardening 2026-12-11 (review 2026-12-10: administrator mode never ended): the read-only window that asked
stays open, hidden, and waits for the administrator window to end. When it ends by being locked (Lock
settings, Lock this computer, Windows locked or the user switched, or 15 minutes without use) it exits with
:data:`EXIT_RELOCKED` and the read-only window comes back. When the administrator closes it, the read-only
window closes as well (as before).
"""

from __future__ import annotations

import os
import subprocess
import sys

from ...paths import is_frozen


def is_admin() -> bool:
    if sys.platform == "win32":
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (OSError, AttributeError):
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


def elevated_argv(extra: list[str]) -> tuple[str, list[str]]:
    """(program, arguments) that reopen this window: ``Sentinel.exe launch ...``."""
    if is_frozen():
        return sys.executable, ["launch", *extra]
    return sys.executable, ["-m", "sentinel.launcher", "launch", *extra]


EXIT_RELOCKED = 75            # the administrator window ended administrator mode (not closed by the person)
FROM_WINDOW_ARG = "--from-window"
# Set by ``launch --from-window``: a read-only window waits for this one; locking just exits.
returns_to_window = False
# Programs this window started that have their own windows (Notepad on the settings file); closed when
# administrator mode ends.
children: list = []


def end_children() -> list[str]:
    """Close the programs in :data:`children` that still run; their names."""
    ended = []
    for proc in list(children):
        try:
            if proc.poll() is None:
                proc.terminate()
                ended.append("Notepad")
        except OSError:
            pass
    children.clear()
    return ended


def children_running() -> list[str]:
    out = []
    for proc in children:
        try:
            if proc.poll() is None:
                out.append("Notepad (the settings file)")
        except OSError:
            pass
    return out


def uac_elevated() -> bool:
    """This process runs with a token Windows elevated through UAC (TokenElevationTypeFull): the account also has
    a standard token, so ending administrator mode means ending this process. False for an account that is
    always administrator (UAC off), for a standard token, and outside Windows."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                            ctypes.POINTER(wintypes.DWORD)]
        token = wintypes.HANDLE()
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
            return False
        try:
            kind, size = wintypes.DWORD(), wintypes.DWORD()
            if not adv.GetTokenInformation(token, 18, ctypes.byref(kind), ctypes.sizeof(kind),  # TokenElevationType
                                           ctypes.byref(size)):
                return False
            return kind.value == 2                                    # TokenElevationTypeFull
        finally:
            k32.CloseHandle(token)
    except (OSError, AttributeError):
        return False


class ElevatedWindow:
    """The administrator window Windows started for us (a process handle; Windows only)."""

    def __init__(self, handle: int) -> None:
        self.handle = handle

    def exit_code(self) -> int | None:
        """None while it runs; its exit code once it has ended."""
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        waited = k32.WaitForSingleObject(self.handle, 0)
        if waited == 0x102:                                             # WAIT_TIMEOUT: it still runs
            return None
        if waited != 0:                                                 # cannot tell: never wait (hidden) for ever
            return 1
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            return 1
        return int(code.value)

    def close(self) -> None:
        import ctypes

        if self.handle:
            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self.handle))
            self.handle = 0


def relaunch_elevated(extra: list[str]) -> ElevatedWindow | bool:
    """Ask Windows to start the window as administrator. The new window (to wait for), True if Windows started
    it but gave no handle to wait on, False if the person declined or this is not Windows."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE),
                    ("hProcess", wintypes.HANDLE)]

    program, args = elevated_argv([*extra, FROM_WINDOW_ARG])
    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040 | 0x00000100                  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb, info.lpFile = "runas", program
    info.lpParameters = subprocess.list2cmdline(args)
    info.nShow = 1                                        # SW_SHOWNORMAL
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return False
    return ElevatedWindow(int(info.hProcess)) if info.hProcess else True


def close_native_dialogs() -> int:
    """Close this thread's open Windows dialogs (for example a folder picker opened as administrator), which Qt
    cannot close: an operator must not be left one. Best effort; returns how many were asked to close."""
    if sys.platform != "win32":
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        found: list[int] = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def each(hwnd, _lp):  # noqa: ANN001, ANN202
            name = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, name, 64)
            if name.value == "#32770" and user32.IsWindowVisible(hwnd):      # a standard Windows dialog
                found.append(hwnd)
            return True

        user32.EnumThreadWindows(k32.GetCurrentThreadId(), proc(each), 0)
        for hwnd in found:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)                          # WM_CLOSE
        return len(found)
    except (OSError, AttributeError):
        return 0
