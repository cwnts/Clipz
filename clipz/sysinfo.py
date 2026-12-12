"""Small platform layer: OS detection, process helpers and bundled-tool lookup (Linux and Windows)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_PROCESS_TERMINATE = 0x0001


def is_frozen() -> bool:
    """True when running from a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def install_dir() -> Path:
    """Folder holding the executable (frozen) or the source checkout / package root."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    """Where bundled data files (icons) live: PyInstaller's extraction folder, or the source tree."""
    return Path(getattr(sys, "_MEIPASS", "")) if is_frozen() and getattr(sys, "_MEIPASS", "") else install_dir()


def setup_console() -> None:
    """Never crash on characters the console can't show (the Windows console is cp1252 by default)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


def setup_logging() -> Path | None:
    """A windowed Windows app has no console: send its output and any native crash trace to a log file instead."""
    import faulthandler

    log_file: Path | None = None
    if sys.stderr is None or sys.stdout is None:
        from .config import cache_dir

        try:
            directory = cache_dir()
            directory.mkdir(parents=True, exist_ok=True)
            log_file = directory / "clipz.log"
            if log_file.is_file() and log_file.stat().st_size > 512 * 1024:
                log_file.write_text("", encoding="utf-8")
            stream = log_file.open("a", encoding="utf-8", errors="replace", buffering=1)
        except OSError:
            return None
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
    try:
        faulthandler.enable(file=sys.stderr, all_threads=True)
    except (RuntimeError, ValueError, OSError):
        pass
    return log_file


def setup_bundled_tools() -> None:
    """Put a bundled ffmpeg (next to the Windows executable) first on PATH so every subprocess finds it."""
    candidates = [install_dir() / "ffmpeg", install_dir() / "ffmpeg" / "bin", install_dir() / "bin"]
    for folder in candidates:
        if (folder / ("ffmpeg.exe" if IS_WINDOWS else "ffmpeg")).is_file():
            current = os.environ.get("PATH", "")
            if str(folder) not in current.split(os.pathsep):
                os.environ["PATH"] = str(folder) + os.pathsep + current
            return


def no_window_kwargs() -> dict[str, Any]:
    """subprocess kwargs that stop a console window flashing up on Windows."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}  # type: ignore[attr-defined]
    return {}


def detached_kwargs() -> dict[str, Any]:
    """subprocess kwargs that start a child which outlives this process."""
    if IS_WINDOWS:
        flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
            | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
            | 0x00000008  # DETACHED_PROCESS
        )
        return {"creationflags": flags}
    return {"start_new_session": True}


# --------------------------------------------------------------------------------------------------
# Processes
# --------------------------------------------------------------------------------------------------


def _kernel32() -> Any:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.c_void_p,
    ]
    return kernel32


def pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if not IS_WINDOWS:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    import ctypes

    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_uint32(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def process_image_path(pid: int) -> str:
    """Full path of the process's executable, or ''."""
    if IS_WINDOWS:
        import ctypes

        kernel32 = _kernel32()
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
        if not handle:
            return ""
        try:
            size = ctypes.c_uint32(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
            return ""
        finally:
            kernel32.CloseHandle(handle)
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""


def process_argv(pid: int) -> list[str] | None:
    """The process's command line (Linux), or [image path] (Windows). None if the process is gone."""
    if IS_WINDOWS:
        image = process_image_path(pid)
        return [image] if image else None
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return raw.decode("utf-8", errors="ignore").split("\0")


def terminate_process(pid: int, *, force: bool = False) -> bool:
    """Ask a process to stop (SIGTERM/SIGKILL on Linux; hard terminate on Windows). True if it was signalled."""
    if not IS_WINDOWS:
        import signal

        try:
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        except OSError:
            return False
        return True
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_PROCESS_TERMINATE, 0, pid)
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


def list_pids() -> list[int]:
    """PIDs of every running process."""
    if not IS_WINDOWS:
        try:
            return [int(entry.name) for entry in Path("/proc").iterdir() if entry.name.isdigit()]
        except OSError:
            return []
    import ctypes
    from ctypes import wintypes

    class _ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry)]
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return []
    pids: list[int] = []
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            pids.append(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return pids


def foreground_window() -> tuple[int, str] | None:
    """(pid, title) of the window that has focus (Windows), or None."""
    if not IS_WINDOWS:
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    buffer = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buffer, 512)
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return (int(pid.value), buffer.value) if pid.value else None
