"""Incremental bidirectional file synchronization (rsync with tar-over-ssh fallback)."""

from __future__ import annotations

import asyncio
import inspect
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import shlex
import tempfile
import time
from typing import Any

from octopus.models import ComputeNode, compshare_instance_id, is_compshare_node
from octopus.ssh_parser import ssh_executable

DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git",
    "__pycache__",
    "*.pyc",
    ".venv",
    "venv",
    "node_modules",
    ".pytest_cache",
    ".DS_Store",
    "*.egg-info",
    "wandb",
)


def _load_dotenv(env_path: str | Path) -> dict[str, str]:
    """Parse simple KEY=VALUE entries from a dotenv file without external dependencies."""
    path = Path(env_path).expanduser()
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        values[key] = val
    return values


def _resolve_password(env_var: str | None, env_path: str | Path) -> str:
    if not env_var:
        raise RuntimeError("ComputeNode with auth_type='password_env' is missing password_env_var")
    dotenv_map = _load_dotenv(env_path)
    if env_var in dotenv_map and dotenv_map[env_var] != "":
        return dotenv_map[env_var]
    env_val = os.environ.get(env_var, "")
    if env_val != "":
        return env_val
    raise RuntimeError(
        f"Secret environment variable {env_var!r} not found in {Path(env_path).expanduser()} or os.environ"
    )


def _quote_remote_path(path: str) -> str:
    """Safely quote a remote POSIX shell path while allowing leading ~/ tilde expansion."""
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        rest = path[2:]
        return '"$HOME"' if not rest else f'"$HOME"/{shlex.quote(rest)}'
    return shlex.quote(path)


def _build_ssh_base_argv(node: ComputeNode, control_dir: str | None = None) -> list[str]:
    if node.auth_type.startswith("source:"):
        raise ValueError("Source plugins cannot use raw SSH aliases")
    if is_compshare_node(node):
        raise ValueError("CompShare transfers require the provider CLI")
    ssh_cmd: list[str] = [ssh_executable()]
    use_alias = node.auth_type == "ssh_config" and bool(node.ssh_config_alias)
    if not use_alias:
        ssh_cmd.extend(["-p", str(node.port)])
    if node.identity_file:
        ssh_cmd.extend(["-i", os.path.expanduser(node.identity_file)])
    if node.proxy_jump:
        ssh_cmd.extend(["-J", node.proxy_jump])
    ssh_cmd.extend(["-o", "StrictHostKeyChecking=accept-new"])
    if node.auth_type != "password_env":
        ssh_cmd.extend(["-o", "BatchMode=yes"])
    if control_dir and os.name == "posix":
        expanded_ctl = os.path.expanduser(control_dir)
        if len(expanded_ctl) + 60 >= 100:
            expanded_ctl = f"/tmp/oct-ctl-{os.getuid()}"
            os.makedirs(expanded_ctl, mode=0o700, exist_ok=True)
        ctl_path = os.path.join(expanded_ctl, "%C")
        ssh_cmd.extend(
            [
                "-o",
                "ControlMaster=auto",
                "-o",
                "ControlPersist=60s",
                "-o",
                f"ControlPath={ctl_path}",
            ]
        )
    for extra in node.extra_ssh_opts:
        ssh_cmd.append(extra)
    return ssh_cmd


def _remote_host_target(node: ComputeNode) -> str:
    if node.auth_type == "ssh_config" and node.ssh_config_alias:
        return node.ssh_config_alias
    return f"{node.user}@{node.host}"


def build_rsync_argv(
    node: ComputeNode,
    local_path: str,
    remote_path: str,
    direction: str = "push",
    excludes: list[str] | None = None,
    delete: bool = False,
    dry_run: bool = False,
    control_dir: str | None = None,
) -> list[str]:
    """Construct safe `/usr/bin/rsync` argv for push or pull over OpenSSH."""
    if direction not in ("push", "pull"):
        raise ValueError(f"direction must be 'push' or 'pull', got {direction!r}")

    active_excludes = list(DEFAULT_EXCLUDES) if excludes is None else list(excludes)
    rsync = "/usr/bin/rsync" if os.name == "posix" else (shutil.which("rsync") or "rsync")
    argv: list[str] = [rsync, "-az", "--partial"]
    if delete:
        argv.append("--delete")
    if dry_run:
        argv.append("--dry-run")
    for pat in active_excludes:
        argv.append(f"--exclude={pat}")

    ssh_str = shlex.join(_build_ssh_base_argv(node, control_dir=control_dir))
    argv.extend(["-e", ssh_str])

    remote_spec = f"{_remote_host_target(node)}:{remote_path}"
    if direction == "push":
        argv.extend([local_path, remote_spec])
    else:
        argv.extend([remote_spec, local_path])
    return argv


def _build_tar_ssh_argv(
    node: ComputeNode,
    local_path: str,
    remote_path: str,
    direction: str,
    excludes: list[str],
    dry_run: bool = False,
) -> list[str]:
    """Build a `bash -o pipefail -c` streaming tar-over-ssh pipeline matching rsync semantics."""
    excl_tokens = [shlex.quote(f"--exclude={pat}") for pat in excludes]
    excl_part = (" ".join(excl_tokens) + " ") if excl_tokens else ""

    ssh_invocation = shlex.join([*_build_ssh_base_argv(node), _remote_host_target(node)])
    local_expanded = os.path.expanduser(local_path)

    if direction == "push":
        if local_path.endswith("/"):
            src_dir = local_expanded.rstrip("/") or "/"
            local_tar = f"tar {excl_part}-C {shlex.quote(src_dir)} -czf - ."
        elif os.path.isfile(local_expanded):
            src_parent = os.path.dirname(os.path.abspath(local_expanded)) or "."
            src_name = os.path.basename(local_expanded)
            local_tar = f"tar {excl_part}-C {shlex.quote(src_parent)} -czf - {shlex.quote(src_name)}"
        else:
            norm = local_expanded.rstrip("/")
            src_parent = os.path.dirname(norm) or "."
            src_name = os.path.basename(norm) or "."
            local_tar = f"tar {excl_part}-C {shlex.quote(src_parent)} -czf - {shlex.quote(src_name)}"

        if dry_run:
            remote_cmd = "tar -tzf -"
        elif os.path.isfile(local_expanded) and not local_path.endswith("/") and not remote_path.endswith("/"):
            r_norm = remote_path.rstrip("/")
            r_parent = os.path.dirname(r_norm) or "."
            r_name = os.path.basename(r_norm)
            l_name = os.path.basename(local_expanded)
            q_rparent = _quote_remote_path(r_parent)
            if not r_name or r_name == l_name:
                remote_cmd = f"mkdir -p {q_rparent} && tar -xzf - -C {q_rparent}"
            else:
                q_tmp = _quote_remote_path(f"{r_parent.rstrip('/')}/{l_name}")
                q_dst = _quote_remote_path(r_norm)
                remote_cmd = f"mkdir -p {q_rparent} && tar -xzf - -C {q_rparent} && mv -f {q_tmp} {q_dst}"
        else:
            r_dir = remote_path.rstrip("/") or "/"
            q_rdir = _quote_remote_path(r_dir)
            remote_cmd = f"mkdir -p {q_rdir} && tar -xzf - -C {q_rdir}"

        pipeline = f"{local_tar} | {ssh_invocation} {shlex.quote(remote_cmd)}"
    else:
        if remote_path.endswith("/"):
            r_dir = remote_path.rstrip("/") or "/"
            remote_cmd = f"tar {excl_part}-C {_quote_remote_path(r_dir)} -czf - ."
        else:
            r_norm = remote_path.rstrip("/")
            r_parent = os.path.dirname(r_norm) or "."
            r_name = os.path.basename(r_norm) or "."
            remote_cmd = f"tar {excl_part}-C {_quote_remote_path(r_parent)} -czf - {shlex.quote(r_name)}"

        if dry_run:
            local_extract = "tar -tzf -"
        else:
            l_dir = local_expanded.rstrip("/") or "/"
            q_ldir = shlex.quote(l_dir)
            local_extract = f"{{ mkdir -p {q_ldir} && tar -xzf - -C {q_ldir}; }}"

        pipeline = f"{ssh_invocation} {shlex.quote(remote_cmd)} | {local_extract}"

    return ["bash", "-o", "pipefail", "-c", pipeline]


async def _default_subprocess_runner(
    argv: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 300.0,
) -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except FileNotFoundError as exc:
        return (127, "", str(exc))

    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return (124, "", f"Process timed out after {timeout}s")

    return (
        proc.returncode if proc.returncode is not None else 1,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


async def _invoke_runner(
    runner: Any,
    argv: list[str],
    *,
    env: dict[str, str],
    timeout: float,
) -> tuple[int, str, str]:
    res = runner(argv, env=env, timeout=timeout)
    if inspect.isawaitable(res):
        res = await res
    if isinstance(res, tuple) and len(res) == 3:
        return int(res[0]), str(res[1]), str(res[2])
    if isinstance(res, dict):
        return int(res["exit_code"]), str(res.get("stdout", "")), str(res.get("stderr", ""))
    return int(res.exit_code), str(res.stdout), str(res.stderr)


def _needs_tar_fallback(exit_code: int, stderr: str) -> bool:
    if exit_code == 127:
        return True
    lowered = stderr.lower()
    return "rsync: command not found" in lowered or "rsync: not found" in lowered


def _protected_path(path: PurePosixPath | Path) -> bool:
    private = {".config", ".ssh", ".aws", ".gnupg", ".kube", ".netrc", ".git", ".codex",
               "id_ed25519", "id_rsa", "id_ecdsa", "id_dsa", "credentials.json"}
    return any(p in private or p == ".env" or p.startswith(".env.") or p.endswith((".key", ".pem"))
               for p in (part.lower() for part in path.parts))


async def _compshare_copy(node: ComputeNode, local_path: str, remote_path: str,
                          direction: str, dry_run: bool, timeout: float) -> dict[str, Any]:
    """Copy a single file. No recursion, deletion, implicit rsync or shell fallback."""
    from octopus import compshare

    target = compshare_instance_id(node)
    root, remote = PurePosixPath(node.workdir), PurePosixPath(remote_path)
    if (not math.isfinite(timeout) or timeout <= 0
            or not re.fullmatch(r"/[A-Za-z0-9_./+-]+", remote_path)
            or remote_path != str(remote) or ".." in remote.parts or remote == root
            or not root.is_relative_to("/workspace") or not remote.is_relative_to(root)
            or _protected_path(remote)):
        raise ValueError("Use an absolute CompShare file path under the configured /workspace directory")
    local = Path(local_path).expanduser()
    root_dir = Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "compshare"
    config = Path(os.environ.get("COMPSHARE_CONFIG_FILE") or root_dir / "config.json").expanduser()
    cache = Path(os.environ.get("COMPSHARE_SSH_CACHE_FILE") or config.with_name("ssh-cache.json")).expanduser()
    for private in (config, cache):
        if local.resolve() == private.resolve() or (private.exists() and local.exists() and private.samefile(local)):
            raise ValueError("Cannot transfer CompShare credentials")
    if (not local.name or ".." in local.parts or local.is_symlink()
            or _protected_path(local) or _protected_path(local.resolve())):
        raise ValueError("Unsafe local file path for CompShare")
    upload = direction == "push"
    if upload and not local.is_file():
        raise ValueError("CompShare upload requires a regular file. Package directories first")
    if not upload and (local.exists() or not local.parent.is_dir()):
        raise ValueError("CompShare download requires a new filename in an existing directory")

    start = time.monotonic()
    code, message = 0, ""
    try:
        if not dry_run:
            if upload:
                await compshare.copy(target, local, remote_path, upload=True, timeout=timeout)
            else:
                # Do not publish a partial download or overwrite a racing writer.
                with tempfile.TemporaryDirectory(dir=local.parent) as temp:
                    staged = Path(temp) / "download"
                    await compshare.copy(target, staged, remote_path, upload=False, timeout=timeout)
                    if staged.is_symlink() or not staged.is_file():
                        raise ValueError("CompShare download must be a single regular file")
                    os.link(staged, local)
    except TimeoutError:
        code, message = 124, "CompShare transfer timeout. Check remote status before retrying."
    except (compshare.CompShareError, OSError):
        code, message = 1, "CompShare transfer could not be verified"
    return dict(ok=code == 0, method="compshare_cli", direction=direction, dry_run=dry_run,
                exit_code=code, stdout="", stderr=message, duration_sec=round(time.monotonic()-start, 4))


async def sync_files(
    node: ComputeNode,
    local_path: str,
    remote_path: str,
    direction: str = "push",
    excludes: list[str] | None = None,
    delete: bool = False,
    dry_run: bool = False,
    env_path: str | Path = "~/.env",
    timeout: float = 300.0,
    subprocess_runner: Any = None,
) -> dict[str, Any]:
    """Synchronize files via rsync, falling back to tar-over-ssh when rsync is unavailable."""
    if direction not in ("push", "pull"):
        raise ValueError(f"direction must be 'push' or 'pull', got {direction!r}")

    if node.auth_type.startswith("source:"):
        from octopus.sources import require

        if node.auth_type != "source:" + node.provider or delete or excludes:
            raise ValueError("Invalid source or unsupported sync options")
        plugin = require(node.provider)
        if not callable(getattr(plugin, "sync", None)):
            raise ValueError("This plugin does not support file transfer")
        return await plugin.sync(node, local_path, remote_path, direction=direction,
                                 timeout=timeout, dry_run=dry_run)
    if is_compshare_node(node):
        if delete or excludes:
            raise ValueError("CompShare file transfers do not support delete or exclude filters")
        return await _compshare_copy(node, local_path, remote_path, direction, dry_run, timeout)

    active_excludes = list(DEFAULT_EXCLUDES) if excludes is None else list(excludes)
    from octopus.colab import is_colab_cli_node, sync_colab_files

    if is_colab_cli_node(node):
        if subprocess_runner is not None:
            raise ValueError("Cannot use an SSH runner with a Colab session")
        return await sync_colab_files(
            node=node,
            local_path=local_path,
            remote_path=remote_path,
            direction=direction,
            excludes=active_excludes,
            dry_run=dry_run,
            timeout=timeout,
        )

    runner = _default_subprocess_runner if subprocess_runner is None else subprocess_runner

    sub_env = os.environ.copy()
    sub_env.setdefault("COPYFILE_DISABLE", "1")
    askpass_path: Path | None = None

    started = time.monotonic()
    try:
        if node.auth_type == "password_env":
            secret = _resolve_password(node.password_env_var, env_path)
            fd, raw_tmp = tempfile.mkstemp(prefix="octopus_askpass_", suffix=".sh")
            try:
                os.write(fd, b'#!/bin/sh\nprintf \'%s\\n\' "$OCTOPUS_ASKPASS_SECRET"\n')
            finally:
                os.close(fd)
            os.chmod(raw_tmp, 0o700)
            askpass_path = Path(raw_tmp)
            sub_env["OCTOPUS_ASKPASS_SECRET"] = secret
            sub_env["SSH_ASKPASS"] = raw_tmp
            sub_env["SSH_ASKPASS_REQUIRE"] = "force"
            sub_env.setdefault("DISPLAY", "octopus:0")

        rsync_argv = build_rsync_argv(
            node=node,
            local_path=local_path,
            remote_path=remote_path,
            direction=direction,
            excludes=active_excludes,
            delete=delete,
            dry_run=dry_run,
        )
        exit_code, stdout, stderr = await _invoke_runner(runner, rsync_argv, env=sub_env, timeout=timeout)
        method = "rsync"

        if _needs_tar_fallback(exit_code, stderr):
            tar_argv = _build_tar_ssh_argv(
                node=node,
                local_path=local_path,
                remote_path=remote_path,
                direction=direction,
                excludes=active_excludes,
                dry_run=dry_run,
            )
            exit_code, stdout, stderr = await _invoke_runner(runner, tar_argv, env=sub_env, timeout=timeout)
            method = "tar_ssh"

        duration = round(time.monotonic() - started, 4)
        return {
            "ok": exit_code == 0,
            "method": method,
            "direction": direction,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "duration_sec": duration,
        }
    finally:
        if askpass_path is not None:
            askpass_path.unlink(missing_ok=True)
