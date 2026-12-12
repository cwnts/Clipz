"""Background daemon bookkeeping: single-instance lock, live status file, and start/stop helpers.

The daemon (`clipz daemon`) owns the replay buffer and the auto-clip engine. The desktop app and
CLI talk to it through the files here, so they never have to guess whether it is really running.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .config import cache_dir, runtime_dir

_STATUS_MAX_AGE_SEC = 8.0


def lock_path() -> Path:
    directory = runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "daemon.lock"


def status_path() -> Path:
    directory = runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "daemon_status.json"


class DaemonLock:
    """Exclusive advisory lock proving that exactly one daemon is alive (released if it crashes)."""

    def __init__(self) -> None:
        self._fh: Any = None

    def acquire(self) -> bool:
        fh = lock_path().open("a+")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        self._fh = fh
        return True

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            self._fh.seek(0)
            self._fh.truncate()
            self._fh.flush()
            fcntl.flock(self._fh, fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None
            status_path().unlink(missing_ok=True)


def _is_daemon_process(pid: int) -> bool:
    if not Path("/proc/self").exists():
        return True
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", errors="ignore").split("\0")
    except OSError:
        return False
    return "daemon" in argv and any(Path(arg).name.startswith("clipz") for arg in argv)


def read_daemon_pid() -> int | None:
    """PID of the running daemon, or None. The recorded PID must still be a live `clipz daemon`."""
    try:
        pid = int(lock_path().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid if _is_daemon_process(pid) else None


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
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


def spawn_daemon() -> subprocess.Popen[bytes]:
    """Start `clipz daemon` from this very installation (never a different `clipz` found on PATH)."""
    root = Path(__file__).resolve().parent.parent
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root), env.get("PYTHONPATH", "")]))
    log_dir = cache_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / "daemon.log").open("ab") as log:
        return subprocess.Popen(
            [sys.executable, "-m", "clipz", "daemon", "--no-ui"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )


def stop_daemon(timeout: float = 10.0) -> bool:
    """Stop the daemon (and with it the recorder). True once nothing is left running."""
    if service_is_active():
        subprocess.run(["systemctl", "--user", "stop", "clipz.service"], timeout=timeout + 5.0, check=False)
    pid = read_daemon_pid()
    if pid is not None:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError:
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and read_daemon_pid() is not None:
            time.sleep(0.1)
    return read_daemon_pid() is None
