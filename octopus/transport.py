"""SSH command runner, zero-leakage SSH_ASKPASS injector, multi-node fan-out, and local tunnel manager."""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import json
import math
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from typing import Any
import uuid

from octopus.colab import is_colab_cli_node, run_colab_command
from octopus.models import CommandResult, ComputeNode, compshare_instance_id, is_compshare_node
from octopus.ssh_parser import build_ssh_argv

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ASKPASS_SCRIPT_BYTES = b"#!/bin/sh\nprintf '%s\\n' \"$OCTOPUS_ASKPASS_SECRET\"\n"


def _parse_env_value(raw_val: str) -> str:
    val = raw_val.strip()
    if not val:
        return ""

    if val.startswith("'"):
        m = re.match(r"^'([^']*)'(?:\s+#.*)?$", val)
        if m:
            return m.group(1)
        if len(val) >= 2 and val.endswith("'"):
            return val[1:-1]
        end_idx = val.find("'", 1)
        if end_idx != -1:
            return val[1:end_idx]
        return val[1:]

    if val.startswith('"'):
        chars: list[str] = []
        idx = 1
        while idx < len(val):
            ch = val[idx]
            if ch == "\\" and idx + 1 < len(val):
                nxt = val[idx + 1]
                if nxt in {'"', "\\", "$", "`"}:
                    chars.append(nxt)
                elif nxt == "n":
                    chars.append("\n")
                elif nxt == "t":
                    chars.append("\t")
                else:
                    chars.append("\\" + nxt)
                idx += 2
                continue
            if ch == '"':
                break
            chars.append(ch)
            idx += 1
        return "".join(chars)

    # Unquoted value: strip trailing inline comment only when preceded by whitespace
    return re.split(r"\s+#", val, maxsplit=1)[0].strip()


def load_env_secrets(env_path: str | Path = "~/.env") -> dict[str, str]:
    """Parse KEY=VALUE pairs from a dotenv file without ever printing or logging values."""
    path = Path(env_path).expanduser()
    if not path.exists():
        return {}

    secrets: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        stripped = re.sub(r"^export\s+", "", stripped)
        if "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        key = key.strip()
        if not key:
            continue
        secrets[key] = _parse_env_value(raw_val)
    return secrets


def prepare_askpass_env(
    node: ComputeNode,
    env_path: str | Path = "~/.env",
    base_env: dict[str, str] | None = None,
) -> tuple[dict[str, str], Path | None]:
    """Prepare subprocess env and an ephemeral 0700 SSH_ASKPASS script without writing secrets to disk."""
    merged_env = dict(os.environ if base_env is None else base_env)
    if node.auth_type != "password_env":
        return merged_env, None

    var_name = (node.password_env_var or "").strip()
    if not var_name:
        raise RuntimeError(
            f"Node '{node.node_id}' uses auth_type='password_env' without a password_env_var configured"
        )

    file_secrets = load_env_secrets(env_path)
    secret: str | None = file_secrets.get(var_name)
    if secret is None and base_env is not None:
        secret = base_env.get(var_name)
    if secret is None and base_env is None:
        secret = os.environ.get(var_name)

    if not secret:
        raise RuntimeError(
            f"Missing password secret for env var '{var_name}' (expected in {env_path} or environment)"
        )

    fd, raw_script_path = tempfile.mkstemp(prefix="octopus-askpass-", suffix=".sh")
    try:
        os.fchmod(fd, 0o700)
        os.write(fd, _ASKPASS_SCRIPT_BYTES)
    except Exception:
        os.close(fd)
        Path(raw_script_path).unlink(missing_ok=True)
        raise
    else:
        os.close(fd)

    script_path = Path(raw_script_path)
    merged_env["SSH_ASKPASS"] = str(script_path)
    merged_env["SSH_ASKPASS_REQUIRE"] = "force"
    merged_env["DISPLAY"] = merged_env.get("DISPLAY") or "octopus:0"
    merged_env["OCTOPUS_ASKPASS_SECRET"] = secret
    return merged_env, script_path


def _prepend_remote_env(command: str, env: dict[str, str] | None) -> str:
    if not env:
        return command
    exports: list[str] = []
    for key, val in env.items():
        if not _ENV_KEY_RE.fullmatch(key):
            raise ValueError(f"Invalid environment variable identifier: {key!r}")
        exports.append(f"{key}={shlex.quote(str(val))}")
    return f"export {' '.join(exports)}; {command}"


def _run_coro_sync(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
        loop_running = True
    except RuntimeError:
        loop_running = False

    if not loop_running:
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(asyncio.run, coro)
        return future.result()


class SSHTransport:
    """Async/sync SSH command runner, multi-node parallel executor, and local port-forward tunnel manager."""

    def __init__(
        self,
        data_dir: str | Path,
        env_path: str | Path = "~/.env",
        subprocess_runner: Any = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        default_ctl = self.data_dir / "ctl"
        if os.name == "posix" and subprocess_runner is None and len(str(default_ctl)) + 60 >= 100:
            self.control_dir = Path(f"/tmp/oct-ctl-{os.getuid()}")
        else:
            self.control_dir = default_ctl
        self.control_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.control_dir, 0o700)
        except OSError:
            pass
        self.tunnels_path = self.data_dir / "tunnels.json"
        self.env_path = Path(env_path).expanduser()
        self._subprocess_runner = subprocess_runner
        self._lock = threading.RLock()
        self._managed_tunnel_procs: dict[str, Any] = {}
        self._tunnel_askpass_scripts: dict[str, Path] = {}

    async def run(
        self,
        node: ComputeNode,
        command: str,
        timeout: float = 60.0,
        env: dict[str, str] | None = None,
        stdin_data: str | None = None,
    ) -> CommandResult:
        if is_compshare_node(node):
            from octopus import compshare

            instance = compshare_instance_id(node)
            if stdin_data is not None:
                raise ValueError("CompShare CLI does not support stdin forwarding")
            if not isinstance(command, str) or not command.strip() or chr(0) in command:
                raise ValueError("Expected a nonempty CompShare command")
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("Invalid CompShare command timeout")
            if any(key.upper().startswith(("COMPSHARE_", "UCLOUD_")) for key in env or ()):
                raise ValueError("Do not forward local cloud credentials to a remote process")
            start = time.monotonic()
            timed_out = False
            try:
                code, out, err = await compshare.ssh(instance, _prepend_remote_env(command, env), timeout=timeout)
            except TimeoutError:
                timed_out = True
                code, out, err = 124, "", "CompShare command timed out. Check remote status before retrying."
            except compshare.CompShareError:
                code, out, err = 1, "", "CompShare command unconfirmed. Check remote status before retrying."
            # The expanded command can contain environment values or job metadata.
            return CommandResult(node.node_id, "compshare ssh", code, out, err,
                                 time.monotonic() - start, timed_out=timed_out)

        if is_colab_cli_node(node):
            return await run_colab_command(
                node,
                command,
                timeout=timeout,
                env=env,
                stdin_data=stdin_data,
                subprocess_runner=self._subprocess_runner,
            )

        if node.auth_type.startswith("source:"):
            from octopus.sources import require

            if node.auth_type != "source:" + node.provider:
                raise ValueError("Mismatched source and provider")
            result = await require(node.provider).run(
                node, command, timeout=timeout, env=env, stdin_data=stdin_data
            )
            if not isinstance(result, CommandResult) or result.node_id != node.node_id:
                raise ValueError("Invalid source response")
            return result

        remote_cmd = _prepend_remote_env(command, env)
        argv = build_ssh_argv(node, remote_cmd=remote_cmd, control_dir=str(self.control_dir))
        stdin_bytes = stdin_data.encode("utf-8") if stdin_data is not None else None

        start_ts = time.monotonic()
        proc_env, askpass_script = prepare_askpass_env(node, env_path=self.env_path)
        proc: Any = None
        try:
            stdin_pipe = (
                asyncio.subprocess.PIPE
                if stdin_bytes is not None
                else asyncio.subprocess.DEVNULL
            )
            if self._subprocess_runner is None:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=stdin_pipe,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=proc_env,
                    start_new_session=(node.auth_type == "password_env"),
                )
            else:
                maybe_proc = self._subprocess_runner(
                    *argv,
                    stdin=stdin_pipe,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=proc_env,
                )
                proc = await maybe_proc if inspect.isawaitable(maybe_proc) else maybe_proc

            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(input=stdin_bytes),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                if proc is not None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    if hasattr(proc, "wait"):
                        maybe_wait = proc.wait()
                        if inspect.isawaitable(maybe_wait):
                            try:
                                await maybe_wait
                            except Exception:
                                pass
                duration = time.monotonic() - start_ts
                return CommandResult(
                    node_id=node.node_id,
                    command=command,
                    exit_code=124,
                    stdout="",
                    stderr=f"SSH command timed out after {timeout}s",
                    duration_sec=duration,
                    timed_out=True,
                )

            duration = time.monotonic() - start_ts
            exit_code = int(proc.returncode) if proc.returncode is not None else 0
            return CommandResult(
                node_id=node.node_id,
                command=command,
                exit_code=exit_code,
                stdout=(stdout_bytes or b"").decode("utf-8", errors="replace"),
                stderr=(stderr_bytes or b"").decode("utf-8", errors="replace"),
                duration_sec=duration,
                timed_out=False,
            )
        finally:
            if askpass_script is not None:
                try:
                    askpass_script.unlink(missing_ok=True)
                except OSError:
                    pass

    def run_sync(
        self,
        node: ComputeNode,
        command: str,
        timeout: float = 60.0,
        env: dict[str, str] | None = None,
        stdin_data: str | None = None,
    ) -> CommandResult:
        return _run_coro_sync(
            self.run(node, command, timeout=timeout, env=env, stdin_data=stdin_data)
        )

    async def run_parallel(
        self,
        nodes: list[ComputeNode],
        command: str | dict[str, str],
        timeout: float = 60.0,
        max_concurrency: int = 8,
    ) -> list[CommandResult]:
        if not nodes:
            return []
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")

        if isinstance(command, dict):
            missing = [n.node_id for n in nodes if n.node_id not in command]
            if missing:
                raise KeyError(f"Missing commands for node_ids: {missing}")

        sem = asyncio.Semaphore(max_concurrency)

        async def _worker(target_node: ComputeNode) -> CommandResult:
            node_cmd = command[target_node.node_id] if isinstance(command, dict) else command
            async with sem:
                return await self.run(target_node, node_cmd, timeout=timeout)

        return list(await asyncio.gather(*(_worker(n) for n in nodes)))

    # ------------------------------------------------------------------
    # Tunnel persistence & lifecycle
    # ------------------------------------------------------------------

    def _load_tunnels_unlocked(self) -> list[dict[str, Any]]:
        if not self.tunnels_path.exists():
            return []
        raw_text = self.tunnels_path.read_text(encoding="utf-8").strip()
        if not raw_text:
            return []
        payload = json.loads(raw_text)
        if isinstance(payload, dict) and isinstance(payload.get("tunnels"), list):
            return list(payload["tunnels"])
        if isinstance(payload, list):
            return list(payload)
        return []

    def _save_tunnels_unlocked(self, tunnels: list[dict[str, Any]]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"tunnels": tunnels}
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=self.data_dir,
                prefix=".tunnels.",
                suffix=".tmp",
                encoding="utf-8",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                json.dump(payload, tmp_file, indent=2, ensure_ascii=False)
                tmp_file.write("\n")
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self.tunnels_path)
        except Exception:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise

    def start_tunnel(
        self,
        node: ComputeNode,
        local_port: int,
        remote_port: int,
        remote_host: str = "127.0.0.1",
    ) -> dict[str, Any]:
        if not (1 <= int(local_port) <= 65535) or not (1 <= int(remote_port) <= 65535):
            raise ValueError("Tunnel ports must be within 1..65535")

        argv = build_ssh_argv(
            node,
            remote_cmd=None,
            control_dir=str(self.control_dir),
            port_forwards=[(int(local_port), remote_host, int(remote_port))],
            background_no_cmd=True,
        )

        proc_env, askpass_script = prepare_askpass_env(node, env_path=self.env_path)
        tunnel_id = f"tun-{node.node_id}-{local_port}-{uuid.uuid4().hex[:6]}"

        if self._subprocess_runner is not None:
            try:
                maybe_proc = self._subprocess_runner(
                    *argv,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=proc_env,
                )
                proc = _run_coro_sync(maybe_proc) if inspect.isawaitable(maybe_proc) else maybe_proc
            finally:
                if askpass_script is not None:
                    askpass_script.unlink(missing_ok=True)
        else:
            try:
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=proc_env,
                    start_new_session=True,
                )
            except Exception:
                if askpass_script is not None:
                    askpass_script.unlink(missing_ok=True)
                raise
            if askpass_script is not None:
                self._tunnel_askpass_scripts[tunnel_id] = askpass_script
                timer = threading.Timer(10.0, askpass_script.unlink, kwargs={"missing_ok": True})
                timer.daemon = True
                timer.start()

        pid = int(getattr(proc, "pid", 0) or 0)
        entry: dict[str, Any] = {
            "tunnel_id": tunnel_id,
            "node_id": node.node_id,
            "host": node.host,
            "local_port": int(local_port),
            "remote_host": remote_host,
            "remote_port": int(remote_port),
            "pid": pid,
            "created_at": time.time(),
        }

        with self._lock:
            self._managed_tunnel_procs[tunnel_id] = proc
            tunnels = self._load_tunnels_unlocked()
            tunnels.append(entry)
            self._save_tunnels_unlocked(tunnels)

        return entry

    def list_tunnels(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._load_tunnels_unlocked()

    def stop_tunnel(self, tunnel_id: str) -> bool:
        with self._lock:
            tunnels = self._load_tunnels_unlocked()
            target_entry: dict[str, Any] | None = None
            remaining: list[dict[str, Any]] = []
            for entry in tunnels:
                if entry.get("tunnel_id") == tunnel_id and target_entry is None:
                    target_entry = entry
                else:
                    remaining.append(entry)

            if target_entry is None:
                return False

            proc = self._managed_tunnel_procs.pop(tunnel_id, None)
            script = self._tunnel_askpass_scripts.pop(tunnel_id, None)
            self._save_tunnels_unlocked(remaining)

        if script is not None:
            script.unlink(missing_ok=True)

        if proc is not None:
            try:
                if hasattr(proc, "terminate"):
                    proc.terminate()
                elif hasattr(proc, "kill"):
                    proc.kill()
            except ProcessLookupError:
                pass
        elif self._subprocess_runner is None:
            pid = int(target_entry.get("pid") or 0)
            if pid > 0:
                try:
                    os.kill(pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    pass

        return True
