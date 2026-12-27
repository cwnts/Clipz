"""Background daemon bookkeeping: single-instance lock, live status file, and start/stop helpers.

The daemon (`clipz daemon`) owns the replay buffer and the auto-clip engine. The desktop app and
CLI talk to it through the files here, so they never have to guess whether it is really running.
Works on Linux, macOS and Windows (a stop-request file stands in for signals, which Windows lacks).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import sysinfo
from .config import cache_dir, runtime_dir

if sysinfo.IS_WINDOWS:
    import msvcrt
else:
    import fcntl

_STATUS_MAX_AGE_SEC = 8.0
_WINDOWS_DAEMON_IMAGES = {"python.exe", "pythonw.exe", "clipz.exe", "clipz-cli.exe", "clipz-app.exe"}


def _runtime_file(name: str) -> Path:
    directory = runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / name


def lock_path() -> Path:
    return _runtime_file("daemon.lock")


def pid_path() -> Path:
    return _runtime_file("daemon.pid")


def stop_path() -> Path:
    return _runtime_file("daemon.stop")


def status_path() -> Path:
    return _runtime_file("daemon_status.json")


def stop_requested() -> bool:
    return stop_path().exists()


class DaemonLock:
    """Exclusive advisory lock proving that exactly one daemon is alive (released if it crashes)."""

    def __init__(self) -> None:
        self._fh: Any = None

    def acquire(self) -> bool:
        fh = lock_path().open("a+")
        try:
            if sysinfo.IS_WINDOWS:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
            else:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        stop_path().unlink(missing_ok=True)  # a stale stop request must not kill the new daemon
        pid_path().write_text(str(os.getpid()), encoding="utf-8")
        return True

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if sysinfo.IS_WINDOWS:
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
            else:
                fcntl.flock(self._fh, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self._fh.close()
            self._fh = None
            pid_path().unlink(missing_ok=True)
            status_path().unlink(missing_ok=True)


def _is_daemon_process(pid: int) -> bool:
    if sysinfo.IS_WINDOWS:
        image = sysinfo.process_image_path(pid)
        return bool(image) and Path(image).name.lower() in _WINDOWS_DAEMON_IMAGES
    argv = sysinfo.process_argv(pid)
    if argv is None:
        return False
    return "daemon" in argv and any(Path(arg).name.lower().startswith("clipz") for arg in argv)


def read_daemon_pid() -> int | None:
    """PID of the running daemon, or None. The recorded PID must still be a live Clipz daemon."""
    for candidate in (pid_path(), lock_path()):  # older versions wrote the PID into the lock file
        try:
            pid = int(candidate.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if _is_daemon_process(pid):
            return pid
    return None


def write_status(payload: dict[str, Any]) -> None:
    path = status_path()
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps({**payload, "pid": os.getpid(), "updated": time.time()}),
            encoding="utf-8",
        )
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)


def read_status() -> dict[str, Any] | None:
    """Latest daemon status, or None when no live daemon is publishing one."""
    pid = read_daemon_pid()
    if pid is None:
        return None
    try:
        data = json.loads(status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"pid": pid, "recorder": {"state": "starting"}}
    if not isinstance(data, dict) or data.get("pid") != pid:
        return {"pid": pid, "recorder": {"state": "starting"}}
    try:
        age = time.time() - float(data.get("updated", 0.0))
    except (TypeError, ValueError):
        age = _STATUS_MAX_AGE_SEC + 1
    if age > _STATUS_MAX_AGE_SEC:
        data = {**data, "stale": True}
    return data


def service_is_active() -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", "clipz.service"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


def daemon_command() -> list[str]:
    """Command line that starts this very installation's daemon (never a different `clipz` found on PATH)."""
    if appimage := sysinfo.appimage_path():
        return [appimage, "daemon", "--no-ui"]
    if sysinfo.is_frozen():
        cli = sysinfo.install_dir() / ("clipz-cli.exe" if sysinfo.IS_WINDOWS else "clipz-cli")
        return [str(cli if cli.is_file() else Path(sys.executable)), "daemon", "--no-ui"]
    return [sys.executable, "-m", "clipz", "daemon", "--no-ui"]


def spawn_daemon() -> subprocess.Popen[bytes]:
    """Start `clipz daemon` detached from this process."""
    root = Path(__file__).resolve().parent.parent
    env = os.environ.copy()
    if not sysinfo.is_frozen():
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root), env.get("PYTHONPATH", "")]))
    log_dir = cache_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / "daemon.log").open("ab") as log:
        return subprocess.Popen(
            daemon_command(),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            **sysinfo.detached_kwargs(),
        )


def stop_daemon(timeout: float = 10.0) -> bool:
    """Stop the daemon (and with it the recorder). True once nothing is left running."""
    if service_is_active():
        subprocess.run(["systemctl", "--user", "stop", "clipz.service"], timeout=timeout + 5.0, check=False)
    pid = read_daemon_pid()
    if pid is not None:
        stop_path().write_text("stop", encoding="utf-8")  # graceful, works on every platform
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and read_daemon_pid() is not None:
            time.sleep(0.1)
        if read_daemon_pid() is not None:
            sysinfo.terminate_process(pid)
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and read_daemon_pid() is not None:
                time.sleep(0.1)
        if read_daemon_pid() is not None:
            sysinfo.terminate_process(pid, force=True)
            time.sleep(0.3)
        stop_path().unlink(missing_ok=True)
    return read_daemon_pid() is None
