"""Small platform layer: OS detection, process helpers and bundled-tool lookup (Linux, macOS and Windows)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
IS_MACOS = sys.platform == "darwin"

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


def appimage_path() -> str:
    """The AppImage file this program runs from, or "". The files inside sit on a mount that is gone after we exit."""
    path = os.environ.get("APPIMAGE", "")
    if not (IS_LINUX and is_frozen() and path):
        return ""
    # Programs started by some other AppImage inherit its variables; those must not be mistaken for ours.
    mount = os.environ.get("APPDIR", "")
    if mount and Path(mount).resolve() not in (install_dir(), *install_dir().parents):
        return ""
    return path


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


def _tool_folders() -> list[Path]:
    """Where a packaged or self-contained Clipz keeps ffmpeg and its other helper programs."""
    roots = [install_dir()]
    if IS_MACOS and is_frozen():
        roots += [resource_dir(), install_dir().parent / "Resources"]
    if IS_LINUX and not is_frozen():
        local_bundle = Path.home() / ".local" / "lib" / "clipz"
        if local_bundle.is_dir():
            roots.append(local_bundle)
    return [root / name for root in roots for name in ("bin", "ffmpeg", "ffmpeg/bin")]


def setup_bundled_tools() -> None:
    """Put the ffmpeg and helpers that ship with a packaged Clipz (Windows installer, Mac app, AppImage) first on PATH."""
    known = os.environ.get("PATH", "").split(os.pathsep)
    path = list(known)
    if IS_MACOS:
        # Apps opened from the Finder do not get the shell's PATH, so Homebrew and MacPorts would go unnoticed.
        extra = ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin")
        path += [folder for folder in extra if folder not in path and os.path.isdir(folder)]
    for folder in _tool_folders():
        if (folder / ("ffmpeg.exe" if IS_WINDOWS else "ffmpeg")).is_file():
            if str(folder) not in path:
                path.insert(0, str(folder))
            if IS_LINUX:
                lib_dir = folder.parent / "lib"
                if lib_dir.is_dir():
                    ld_known = [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep) if p]
                    if str(lib_dir) not in ld_known:
                        os.environ["LD_LIBRARY_PATH"] = os.pathsep.join([str(lib_dir), *ld_known])
            break
    if path != known:
        os.environ["PATH"] = os.pathsep.join(path)


_gpu_cache: tuple[float, dict[str, Any]] = (0.0, {})


def gpu_summary(*, max_age_sec: float = 5.0) -> dict[str, Any]:
    """Lightweight, cached GPU utilization & encoder telemetry (never blocks gameplay)."""
    global _gpu_cache
    import time

    now = time.monotonic()
    if _gpu_cache[1] and (now - _gpu_cache[0]) < max_age_sec:
        return dict(_gpu_cache[1])

    info: dict[str, Any] = {}
    if IS_LINUX:
        # Zero-subprocess sysfs path for AMD / Intel GPUs
        try:
            for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
                busy = card / "device" / "gpu_busy_percent"
                if busy.is_file():
                    info["gpu_percent"] = int(busy.read_text(encoding="utf-8").strip())
                    used = card / "device" / "mem_info_vram_used"
                    total = card / "device" / "mem_info_vram_total"
                    if used.is_file() and total.is_file():
                        info["vram_used_mb"] = int(used.read_text(encoding="utf-8").strip()) // (1024 * 1024)
                        info["vram_total_mb"] = int(total.read_text(encoding="utf-8").strip()) // (1024 * 1024)
                    break
        except (OSError, ValueError):
            pass

    if not info and shutil.which("nvidia-smi"):
        try:
            res = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,utilization.gpu,utilization.encoder,memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
                **no_window_kwargs(),
            )
            if res.returncode == 0 and res.stdout.strip():
                parts = [p.strip() for p in res.stdout.splitlines()[0].split(",")]
                if len(parts) >= 5:
                    info = {
                        "name": parts[0],
                        "gpu_percent": int(parts[1]) if parts[1].isdigit() else 0,
                        "encoder_percent": int(parts[2]) if parts[2].isdigit() else 0,
                        "vram_used_mb": int(parts[3]) if parts[3].isdigit() else 0,
                        "vram_total_mb": int(parts[4]) if parts[4].isdigit() else 0,
                    }
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    _gpu_cache = (now, info)
    return dict(info)


def ffmpeg_install_hint() -> str:
    """What to do when ffmpeg is missing. Every packaged Clipz brings its own."""
    if IS_WINDOWS:
        return "Reinstall Clipz, which comes with it, or run: winget install Gyan.FFmpeg"
    if IS_MACOS:
        return "Download Clipz again, which comes with it, or run: brew install ffmpeg"
    return "Install it with your package manager, for example: sudo pacman -S ffmpeg"


def no_window_kwargs() -> dict[str, Any]:
    """subprocess kwargs that stop a console window flashing up on Windows."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}  # type: ignore[attr-defined]
    return {}


def background_command(cmd: list[str]) -> tuple[list[str], dict[str, Any]]:
    """(command, subprocess kwargs) for optional work, like artwork, that must never compete with a running game."""
    if IS_WINDOWS:
        flags = subprocess.CREATE_NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS  # type: ignore[attr-defined]
        return cmd, {"creationflags": flags}
    return (["nice", "-n", "15", *cmd] if shutil.which("nice") else cmd), {}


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
    if IS_MACOS:
        from . import macos

        return macos.process_path(pid)
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""


def process_argv(pid: int) -> list[str] | None:
    """The process's command line, or just [image path] on Windows. None if the process is gone."""
    if IS_WINDOWS:
        image = process_image_path(pid)
        return [image] if image else None
    if IS_MACOS:
        from . import macos

        return macos.process_argv(pid)
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return raw.decode("utf-8", errors="ignore").split("\0")


def terminate_process(pid: int, *, force: bool = False) -> bool:
    """Ask a process to stop (SIGTERM or SIGKILL; a hard terminate on Windows). True if it was signalled."""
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
    if IS_MACOS:
        from . import macos

        return macos.list_pids()
    if not IS_WINDOWS:
        try:
            return [int(name) for name in os.listdir("/proc") if name.isdigit()]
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
    """(pid, title) of the window that has focus on Windows, or (pid, app name) of the app in front on macOS."""
    if IS_MACOS:
        from . import macos

        return macos.front_app()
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


def foreground_is_fullscreen() -> bool:
    """Whether the window in front covers a whole monitor on Windows, the way games do."""
    if not IS_WINDOWS:
        return False
    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("whole", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.MonitorFromWindow.argtypes, user32.MonitorFromWindow.restype = [wintypes.HWND, wintypes.DWORD], wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
    hwnd, window, monitor = user32.GetForegroundWindow(), wintypes.RECT(), MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    if not hwnd or not user32.GetWindowRect(hwnd, ctypes.byref(window)):
        return False
    if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(monitor)):  # MONITOR_DEFAULTTONEAREST
        return False
    whole = monitor.whole
    return window.left <= whole.left and window.top <= whole.top and window.right >= whole.right and window.bottom >= whole.bottom
