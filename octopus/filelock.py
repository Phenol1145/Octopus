"""Re-entrant cross-process file locking for shared Octopus persistence directories.

Multiple concurrent `octopus-mcp` and `octopus-web` OS processes may share a single
`--data-dir` (e.g., `~/.octopus` across Antigravity, Codex/GPT, Claude Code, and the
Standalone Web Console).

Important POSIX `flock(2)` subtlety:
On Linux, macOS, and BSD, `flock` locks belong to an *open file description* rather
than a PID. Opening the same lockfile twice within the same thread produces two
distinct file descriptors whose second `flock(LOCK_EX)` call would self-deadlock!
To prevent both intra-process thread races and same-thread re-entrant deadlocks,
`interprocess_lock` guards each resolved path with a process-global `threading.RLock`
plus a thread-local recursion depth counter so `flock(LOCK_EX)` is acquired strictly
on depth `0 -> 1` and released on `1 -> 0`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import threading

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

if os.name == "nt":  # pragma: no cover - Windows runners
    import msvcrt

_REGISTRY_GUARD = threading.Lock()
_PATH_RLOCKS: dict[str, threading.RLock] = {}
_THREAD_STATE = threading.local()


def _get_path_rlock(canonical_key: str) -> threading.RLock:
    with _REGISTRY_GUARD:
        lock = _PATH_RLOCKS.get(canonical_key)
        if lock is None:
            lock = threading.RLock()
            _PATH_RLOCKS[canonical_key] = lock
        return lock


def _thread_maps() -> tuple[dict[str, int], dict[str, int]]:
    depths: dict[str, int] | None = getattr(_THREAD_STATE, "depths", None)
    if depths is None:
        depths = {}
        _THREAD_STATE.depths = depths
    fds: dict[str, int] | None = getattr(_THREAD_STATE, "fds", None)
    if fds is None:
        fds = {}
        _THREAD_STATE.fds = fds
    return depths, fds


@contextmanager
def interprocess_lock(lock_path: str | Path) -> Iterator[Path]:
    """Acquire a thread-reentrant and cross-process exclusive lock on `lock_path`."""
    path = Path(lock_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())

    rlock = _get_path_rlock(key)
    rlock.acquire()
    opened_fd: int | None = None
    entered_outer = False
    try:
        depths, fds = _thread_maps()
        depth = depths.get(key, 0)
        if depth == 0:
            opened_fd = os.open(key, os.O_CREAT | os.O_RDWR, 0o600)
            if fcntl is not None:
                fcntl.flock(opened_fd, fcntl.LOCK_EX)
            elif os.name == "nt":
                # Each new descriptor starts at offset zero. Windows permits
                # locking a byte beyond EOF, so the lock file can remain empty.
                msvcrt.locking(opened_fd, msvcrt.LK_LOCK, 1)
            fds[key] = opened_fd
            entered_outer = True

        depths[key] = depth + 1
        try:
            yield path
        finally:
            depths[key] -= 1
            if depths[key] == 0:
                del depths[key]
                active_fd = fds.pop(key, None)
                if active_fd is not None:
                    try:
                        if fcntl is not None:
                            fcntl.flock(active_fd, fcntl.LOCK_UN)
                        elif os.name == "nt":
                            msvcrt.locking(active_fd, msvcrt.LK_UNLCK, 1)
                    finally:
                        os.close(active_fd)
    except BaseException:
        if not entered_outer and opened_fd is not None:
            os.close(opened_fd)
        raise
    finally:
        rlock.release()
