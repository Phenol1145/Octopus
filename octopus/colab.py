"""Native Google Colab (`colab-cli`) execution, file sync, and runtime lifecycle transport for Octopus.

Uses documented `google-colab-cli` (`ColabRuntime` & `ContentsClient` + `colab stop`) so Octopus
can probe GPUs, sync files over HTTPS `/api/contents`, run detached `tmux`/`nohup` jobs, tail logs,
account Compute Units (`CU`), and release Colab runtimes cleanly even when `/colab/ssh` is disabled
on Tunnel-API accounts (`HTTP 403`).
"""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

from octopus.models import CommandResult, ComputeNode

_LOCK_GUARD = threading.Lock()
_SESSION_ASYNC_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}

_COLAB_EXEC_DRIVER = r"""
import base64
import json
import os
import sys
import time

from colab_cli.common import state
from colab_cli.runtime import ColabRuntime

req = json.loads(sys.stdin.read())
session_name = req["session"]
cmd = req["command"]
extra_env = req.get("env") or {}
stdin_b64 = req.get("stdin_b64")
timeout = float(req.get("timeout") or 60.0)

s = state.store.get(session_name)
if s is None:
    s = state.get_session(session_name, ignore_missing_session=True)
if s is None:
    print("__OCTOPUS_COLAB_ERR__" + json.dumps({"error": f"Colab session '{session_name}' not found"}))
    sys.exit(2)

remote_py = (
    "import base64, json, os, subprocess\n"
    f"_cmd = {cmd!r}\n"
    f"_extra = {extra_env!r}\n"
    f"_stdin_b64 = {stdin_b64!r}\n"
    f"_tmo = {max(5.0, timeout - 2.0)!r}\n"
    "_env = os.environ.copy()\n"
    "_env.update({str(k): str(v) for k, v in _extra.items()})\n"
    "_in = base64.b64decode(_stdin_b64) if _stdin_b64 else None\n"
    "os.makedirs('/content', exist_ok=True)\n"
    "try:\n"
    "    _p = subprocess.run(['bash', '-c', _cmd], input=_in, capture_output=True, env=_env, timeout=_tmo, close_fds=True)\n"
    "    _res = {'ec': int(_p.returncode), 'out': base64.b64encode(_p.stdout).decode('ascii'), 'err': base64.b64encode(_p.stderr).decode('ascii'), 'to': False}\n"
    "except subprocess.TimeoutExpired as _te:\n"
    "    _res = {'ec': 124, 'out': base64.b64encode(_te.stdout or b'').decode('ascii'), 'err': base64.b64encode((_te.stderr or b'') + b'\\nTimed out').decode('ascii'), 'to': True}\n"
    "print('__OCTOPUS_COLAB_RES__' + json.dumps(_res), flush=True)\n"
)

last_exc = None
for attempt in (1, 2):
    kid = s.kernel_id if attempt == 1 else None
    captured = []

    def _on_started(new_kid):
        if new_kid and new_kid != s.kernel_id:
            s.kernel_id = new_kid
            try:
                state.store.add(s)
            except Exception:
                pass

    rt = ColabRuntime(
        s.url,
        s.token,
        session_name=session_name,
        kernel_id=kid,
        session_id=None,
        on_kernel_started=_on_started,
    )
    try:
        outs = rt.execute_code(remote_py, allow_stdin=False, timeout=max(30.0, timeout))
        for item in outs:
            if item.get("output_type") == "stream":
                captured.append(item.get("text", ""))
            elif item.get("output_type") == "error":
                captured.append("ERR:" + str(item.get("ename")) + ":" + str(item.get("evalue")))
        joined = "".join(captured)
        marker = "__OCTOPUS_COLAB_RES__"
        if marker in joined:
            raw_json = joined.split(marker, 1)[1].splitlines()[0].strip()
            print(marker + raw_json, flush=True)
            sys.exit(0)
        last_exc = RuntimeError(f"Missing result marker in kernel output: {joined[-300:]}")
    except Exception as exc:
        last_exc = exc
    finally:
        try:
            rt.stop(shutdown_kernel=False)
        except Exception:
            pass
    time.sleep(1.0 * attempt)

print("__OCTOPUS_COLAB_ERR__" + json.dumps({"error": str(last_exc)}), flush=True)
sys.exit(1)
"""

_COLAB_SYNC_DRIVER = r"""
import base64
import fnmatch
import json
import os
from pathlib import Path
import sys

from colab_cli.common import state
from colab_cli.contents import ContentsClient

req = json.loads(sys.stdin.read())
session_name = req["session"]
local_path = req["local_path"]
remote_path = req["remote_path"]
direction = req["direction"]
excludes = req.get("excludes") or []
dry_run = bool(req.get("dry_run", False))

s = state.store.get(session_name)
if s is None:
    s = state.get_session(session_name, ignore_missing_session=True)
if s is None:
    print("__OCTOPUS_SYNC_RES__" + json.dumps({"ok": False, "exit_code": 2, "stdout": "", "stderr": f"Colab session '{session_name}' not found"}))
    sys.exit(0)

client = ContentsClient(s)

def _excluded(rel_path: str, name: str) -> bool:
    for pat in excludes:
        p = pat.strip("/")
        if not p:
            continue
        if fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel_path, p):
            return True
        if any(fnmatch.fnmatch(part, p) for part in rel_path.split("/")):
            return True
    return False

def _ensure_remote_dir(rdir: str, ensured: set) -> None:
    clean = "/" + rdir.strip("/")
    if clean in ("/", "") or clean in ensured:
        return
    parts = [p for p in clean.strip("/").split("/") if p]
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}"
        if cur in ensured:
            continue
        try:
            info = client.list_dir(cur)
            if info.get("type") == "directory":
                ensured.add(cur)
                continue
        except FileNotFoundError:
            pass
        if not dry_run:
            client._request("PUT", cur, json_data={"type": "directory"})
        ensured.add(cur)

def _remote_is_dir(rpath: str) -> bool:
    clean = "/" + rpath.strip("/")
    if clean == "/":
        return True
    try:
        info = client.list_dir(clean)
        return info.get("type") == "directory"
    except Exception:
        return False

transferred = []
ensured_dirs = {"/", "/content"}

try:
    local_exp = os.path.expanduser(local_path)
    if direction == "push":
        if os.path.isfile(local_exp):
            if remote_path.endswith("/") or _remote_is_dir(remote_path):
                dst = f"{remote_path.rstrip('/')}/{os.path.basename(local_exp)}"
            else:
                dst = remote_path
            parent = os.path.dirname(dst.rstrip("/")) or "/"
            _ensure_remote_dir(parent, ensured_dirs)
            if not dry_run:
                client.upload(local_exp, dst)
            transferred.append(f"{local_exp} -> {dst}")
        elif os.path.isdir(local_exp):
            base_dir = Path(local_exp)
            if local_path.endswith("/"):
                target_root = remote_path.rstrip("/") or "/"
            else:
                target_root = f"{remote_path.rstrip('/')}/{base_dir.name}"
            _ensure_remote_dir(target_root, ensured_dirs)
            for root, dirs, files in os.walk(base_dir):
                rel_root = Path(root).relative_to(base_dir).as_posix()
                rel_root = "" if rel_root == "." else rel_root
                dirs[:] = [
                    d for d in dirs
                    if not _excluded(f"{rel_root}/{d}".strip("/"), d)
                ]
                for fname in sorted(files):
                    rel_file = f"{rel_root}/{fname}".strip("/")
                    if _excluded(rel_file, fname):
                        continue
                    src_file = os.path.join(root, fname)
                    dst_file = f"{target_root.rstrip('/')}/{rel_file}"
                    _ensure_remote_dir(os.path.dirname(dst_file), ensured_dirs)
                    if not dry_run:
                        client.upload(src_file, dst_file)
                    transferred.append(f"{rel_file} -> {dst_file}")
        else:
            raise FileNotFoundError(f"Local path not found: {local_exp}")
    else:
        clean_rem = "/" + remote_path.strip("/")
        info = client._request("GET", clean_rem, params={"content": "0"})
        if info.get("type") != "directory":
            if local_path.endswith("/") or os.path.isdir(local_exp):
                os.makedirs(local_exp, exist_ok=True)
                dst_local = os.path.join(local_exp, os.path.basename(clean_rem))
            else:
                os.makedirs(os.path.dirname(os.path.abspath(local_exp)) or ".", exist_ok=True)
                dst_local = local_exp
            if not dry_run:
                client.download(clean_rem, dst_local)
            transferred.append(f"{clean_rem} -> {dst_local}")
        else:
            if remote_path.endswith("/"):
                target_local_root = Path(local_exp)
            else:
                target_local_root = Path(local_exp) / os.path.basename(clean_rem.rstrip("/"))

            def _walk_pull(r_dir: str, rel_prefix: str) -> None:
                listing = client.list_dir(r_dir)
                for entry in listing.get("content") or []:
                    ename = entry.get("name", "")
                    etype = entry.get("type", "")
                    rel_item = f"{rel_prefix}/{ename}".strip("/")
                    if _excluded(rel_item, ename):
                        continue
                    r_child = f"{r_dir.rstrip('/')}/{ename}"
                    if etype == "directory":
                        _walk_pull(r_child, rel_item)
                    else:
                        l_child = target_local_root / rel_item
                        if not dry_run:
                            l_child.parent.mkdir(parents=True, exist_ok=True)
                            client.download(r_child, str(l_child))
                        transferred.append(f"{r_child} -> {l_child}")

            _walk_pull(clean_rem, "")

    out_msg = f"Synced {len(transferred)} item(s) via colab_contents\n" + "\n".join(transferred[:50])
    print("__OCTOPUS_SYNC_RES__" + json.dumps({"ok": True, "exit_code": 0, "stdout": out_msg, "stderr": ""}))
except Exception as exc:
    print("__OCTOPUS_SYNC_RES__" + json.dumps({"ok": False, "exit_code": 1, "stdout": "", "stderr": str(exc)}))
"""


def is_colab_cli_node(node: ComputeNode) -> bool:
    """Return True if `node` should be operated through `colab-cli` rather than OpenSSH."""
    return node.auth_type == "colab_cli" or node.host.lower().startswith("colab://")


def resolve_colab_session(node: ComputeNode) -> str:
    """Resolve the `colab-cli` session name from a `ComputeNode`."""
    host = (node.host or "").strip()
    if host.lower().startswith("colab://"):
        sess = host[len("colab://") :].strip().strip("/")
        if sess:
            return sess
    if node.ssh_config_alias:
        return node.ssh_config_alias.strip()
    if host.lower().endswith(".colab.local"):
        base = host[: -len(".colab.local")].strip()
        if base:
            return base
    if host:
        return host
    return node.node_id


def find_colab_binary() -> str:
    """Locate the `colab` CLI executable."""
    env_bin = os.environ.get("OCTOPUS_COLAB_BIN", "").strip()
    if env_bin:
        return env_bin
    which_bin = shutil.which("colab")
    if which_bin:
        return which_bin
    default_bin = Path.home() / ".local" / "bin" / "colab"
    if default_bin.exists():
        return str(default_bin)
    return "colab"


def find_colab_python() -> str:
    """Locate the Python interpreter with `colab_cli` installed (e.g. uv tool venv)."""
    env_py = os.environ.get("OCTOPUS_COLAB_PYTHON", "").strip()
    if env_py:
        return env_py
    uv_py = Path.home() / ".local" / "share" / "uv" / "tools" / "google-colab-cli" / "bin" / "python"
    if uv_py.exists():
        return str(uv_py)
    colab_bin = Path(find_colab_binary())
    if colab_bin.is_file():
        try:
            first = colab_bin.read_text(encoding="utf-8", errors="ignore").splitlines()[0]
            if first.startswith("#!"):
                interp = first[2:].strip().split()[0]
                if Path(interp).exists():
                    return interp
        except OSError:
            pass
    return sys.executable


def _get_session_lock(session_name: str) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    key = (loop_id, session_name)
    with _LOCK_GUARD:
        lock = _SESSION_ASYNC_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _SESSION_ASYNC_LOCKS[key] = lock
        return lock


async def run_colab_command(
    node: ComputeNode,
    command: str,
    timeout: float = 60.0,
    env: dict[str, str] | None = None,
    stdin_data: str | None = None,
    subprocess_runner: Any = None,
) -> CommandResult:
    """Execute a POSIX shell command on a Colab runtime via `colab_cli.runtime.ColabRuntime`."""
    session_name = resolve_colab_session(node)
    py_exe = find_colab_python()
    payload = json.dumps(
        {
            "session": session_name,
            "command": command,
            "env": env or {},
            "stdin_b64": base64.b64encode(stdin_data.encode("utf-8")).decode("ascii")
            if stdin_data is not None
            else None,
            "timeout": float(timeout),
        }
    ).encode("utf-8")

    argv = [py_exe, "-c", _COLAB_EXEC_DRIVER]
    lock = _get_session_lock(session_name)
    start_ts = time.monotonic()

    async with lock:
        proc: Any = None
        try:
            if subprocess_runner is None:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            else:
                maybe = subprocess_runner(
                    *argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                proc = await maybe if asyncio.iscoroutine(maybe) else maybe

            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(input=payload),
                timeout=max(10.0, float(timeout) + 15.0),
            )
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            return CommandResult(
                node_id=node.node_id,
                command=command,
                exit_code=124,
                stdout="",
                stderr=f"Colab command timed out after {timeout}s",
                duration_sec=time.monotonic() - start_ts,
                timed_out=True,
            )

    duration = time.monotonic() - start_ts
    out_text = (stdout_b or b"").decode("utf-8", errors="replace")
    err_text = (stderr_b or b"").decode("utf-8", errors="replace")

    if "__OCTOPUS_COLAB_RES__" in out_text:
        raw_json = out_text.split("__OCTOPUS_COLAB_RES__", 1)[1].splitlines()[0].strip()
        parsed = json.loads(raw_json)
        return CommandResult(
            node_id=node.node_id,
            command=command,
            exit_code=int(parsed.get("ec", 0)),
            stdout=base64.b64decode(parsed.get("out", "")).decode("utf-8", errors="replace"),
            stderr=base64.b64decode(parsed.get("err", "")).decode("utf-8", errors="replace"),
            duration_sec=duration,
            timed_out=bool(parsed.get("to", False)),
        )

    if "__OCTOPUS_COLAB_ERR__" in out_text:
        raw_err = out_text.split("__OCTOPUS_COLAB_ERR__", 1)[1].splitlines()[0].strip()
        try:
            err_msg = json.loads(raw_err).get("error", raw_err)
        except ValueError:
            err_msg = raw_err
        return CommandResult(
            node_id=node.node_id,
            command=command,
            exit_code=int(proc.returncode or 1),
            stdout="",
            stderr=str(err_msg),
            duration_sec=duration,
            timed_out=False,
        )

    return CommandResult(
        node_id=node.node_id,
        command=command,
        exit_code=int(proc.returncode if proc.returncode is not None else 1),
        stdout=out_text,
        stderr=err_text,
        duration_sec=duration,
        timed_out=False,
    )


async def sync_colab_files(
    node: ComputeNode,
    local_path: str,
    remote_path: str,
    direction: str = "push",
    excludes: list[str] | None = None,
    dry_run: bool = False,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Push or pull files/directories against a Colab runtime via HTTPS `/api/contents`."""
    if direction not in ("push", "pull"):
        raise ValueError(f"direction must be 'push' or 'pull', got {direction!r}")

    session_name = resolve_colab_session(node)
    py_exe = find_colab_python()
    payload = json.dumps(
        {
            "session": session_name,
            "local_path": local_path,
            "remote_path": remote_path,
            "direction": direction,
            "excludes": excludes or [],
            "dry_run": dry_run,
        }
    ).encode("utf-8")

    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        py_exe,
        "-c",
        _COLAB_SYNC_DRIVER,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(input=payload), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return {
            "ok": False,
            "method": "colab_contents",
            "direction": direction,
            "exit_code": 124,
            "stdout": "",
            "stderr": f"Colab file sync timed out after {timeout}s",
            "duration_sec": round(time.monotonic() - started, 4),
        }

    duration = round(time.monotonic() - started, 4)
    out_text = (stdout_b or b"").decode("utf-8", errors="replace")
    err_text = (stderr_b or b"").decode("utf-8", errors="replace")
    if "__OCTOPUS_SYNC_RES__" in out_text:
        raw_json = out_text.split("__OCTOPUS_SYNC_RES__", 1)[1].splitlines()[0].strip()
        res = json.loads(raw_json)
        return {
            "ok": bool(res.get("ok", False)),
            "method": "colab_contents",
            "direction": direction,
            "exit_code": int(res.get("exit_code", 0)),
            "stdout": str(res.get("stdout", "")),
            "stderr": str(res.get("stderr", "")),
            "duration_sec": duration,
        }

    return {
        "ok": proc.returncode == 0,
        "method": "colab_contents",
        "direction": direction,
        "exit_code": int(proc.returncode or 1),
        "stdout": out_text,
        "stderr": err_text,
        "duration_sec": duration,
    }


def stop_colab_session(node: ComputeNode, timeout: float = 45.0) -> dict[str, Any]:
    """Terminate a Google Colab runtime via `colab stop -s <session>` to halt CU billing."""
    session_name = resolve_colab_session(node)
    colab_bin = find_colab_binary()
    proc = subprocess.run(
        [colab_bin, "stop", "-s", session_name],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return {
        "session": session_name,
        "exit_code": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }
