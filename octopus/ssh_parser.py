"""SSH command string & ~/.ssh/config parsers, provider detection, and OpenSSH argv builders."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import shutil
import urllib.parse

from octopus.models import ComputeNode, is_compshare_node

# OpenSSH short options that take a separate argument (excluding -p, -i, -J, -l, -o handled explicitly)
_SSH_OPTS_TAKING_ARG = frozenset(
    {"-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-L", "-m", "-O", "-Q", "-R", "-S", "-W", "-w"}
)

_SSHPASS_ERR = (
    "Plaintext passwords via sshpass or inline credentials are forbidden. "
    "Store secrets in ~/.env and reference the variable name via password_env_var."
)


def _parse_port(raw_port: str) -> int:
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ValueError(f"Invalid SSH port: {raw_port!r}") from exc
    if not (1 <= port <= 65535):
        raise ValueError(f"SSH port out of range (1..65535): {port}")
    return port


def _detect_provider(host: str, role: str = "direct") -> str:
    h = host.lower()
    if "seetacloud.com" in h or "autodl" in h:
        provider = "autodl"
    elif "runpod.io" in h:
        provider = "runpod"
    elif "vast.ai" in h:
        provider = "vastai"
    elif "lambdalabs" in h:
        provider = "lambda"
    elif "featurize" in h:
        provider = "featurize"
    elif ".colab.local" in h or h.startswith("colab-") or h.startswith("colab://"):
        provider = "colab"
    else:
        provider = "custom"

    if role == "slurm_login" and provider == "custom":
        provider = "slurm"
    return provider


def _generate_node_id(host: str, port: int, provider: str) -> str:
    if provider not in ("custom", "slurm") and port != 22:
        return f"{provider}-{port}"

    host_slug = re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-") or "node"
    if provider not in ("custom", "slurm"):
        if host_slug.startswith(provider):
            return host_slug
        return f"{provider}-{host_slug}"
    if port != 22:
        return f"{host_slug}-{port}"
    return host_slug


def _parse_destination(dest: str, default_user: str, default_port: int) -> tuple[str, str, int]:
    user = default_user
    port = default_port

    if dest.startswith("ssh://"):
        parsed = urllib.parse.urlsplit(dest)
        if parsed.password:
            raise ValueError(_SSHPASS_ERR)
        if parsed.username:
            user = parsed.username
        if not parsed.hostname:
            raise ValueError(f"Missing hostname in SSH URI: {dest!r}")
        host = parsed.hostname
        if parsed.port is not None:
            port = _parse_port(str(parsed.port))
        return user, host, port

    if "@" in dest:
        user_part, host_part = dest.rsplit("@", 1)
        if ":" in user_part:
            raise ValueError(_SSHPASS_ERR)
        if user_part:
            user = user_part
    else:
        host_part = dest

    if host_part.startswith("["):
        m = re.match(r"^\[([^\]]+)\](?::(\d+))?$", host_part)
        if not m:
            raise ValueError(f"Invalid bracketed IPv6 host specification: {dest!r}")
        host = m.group(1)
        if m.group(2):
            port = _parse_port(m.group(2))
    elif ":" in host_part and host_part.count(":") == 1:
        host, port_str = host_part.rsplit(":", 1)
        port = _parse_port(port_str)
    else:
        host = host_part

    host = host.strip()
    if not host:
        raise ValueError(f"Missing target hostname in SSH specification: {dest!r}")
    return user, host, port


def parse_ssh_command(
    raw_cmd: str,
    node_id: str | None = None,
    password_env_var: str | None = None,
    role: str = "direct",
    workdir: str = "~/workspace",
) -> ComputeNode:
    """Parse a rental-platform or standard SSH connection command into a ComputeNode."""
    cleaned = raw_cmd.strip()
    if not cleaned:
        raise ValueError("SSH command string cannot be empty")

    tokens = shlex.split(cleaned)
    if not tokens:
        raise ValueError("SSH command string cannot be empty")

    for tok in tokens:
        if Path(tok).name.lower() == "sshpass":
            raise ValueError(_SSHPASS_ERR)

    idx = 0
    if Path(tokens[0]).name == "ssh":
        idx = 1

    user = "root"
    port = 22
    explicit_port: int | None = None
    explicit_user: str | None = None
    identity_file: str | None = None
    proxy_jump: str | None = None
    extra_ssh_opts: list[str] = []
    dest_token: str | None = None

    def _consume_arg(flag: str, current_idx: int) -> tuple[str, int]:
        if current_idx + 1 >= len(tokens):
            raise ValueError(f"Missing argument for SSH option {flag}")
        return tokens[current_idx + 1], current_idx + 2

    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "-p" or (tok.startswith("-p") and len(tok) > 2):
            if tok == "-p":
                val, idx = _consume_arg("-p", idx)
            else:
                val, idx = tok[2:], idx + 1
            explicit_port = _parse_port(val)
        elif tok == "-i" or (tok.startswith("-i") and len(tok) > 2):
            if tok == "-i":
                identity_file, idx = _consume_arg("-i", idx)
            else:
                identity_file, idx = tok[2:], idx + 1
        elif tok == "-J" or (tok.startswith("-J") and len(tok) > 2):
            if tok == "-J":
                proxy_jump, idx = _consume_arg("-J", idx)
            else:
                proxy_jump, idx = tok[2:], idx + 1
        elif tok == "-l" or (tok.startswith("-l") and len(tok) > 2):
            if tok == "-l":
                explicit_user, idx = _consume_arg("-l", idx)
            else:
                explicit_user, idx = tok[2:], idx + 1
        elif tok == "-o" or (tok.startswith("-o") and len(tok) > 2):
            if tok == "-o":
                opt_val, idx = _consume_arg("-o", idx)
            else:
                opt_val, idx = tok[2:], idx + 1
            extra_ssh_opts.extend(["-o", opt_val])
        elif tok in _SSH_OPTS_TAKING_ARG:
            _, idx = _consume_arg(tok, idx)
        elif tok[:2] in _SSH_OPTS_TAKING_ARG and len(tok) > 2:
            idx += 1
        elif tok.startswith("-"):
            idx += 1
        else:
            if dest_token is None:
                dest_token = tok
            idx += 1

    if dest_token is None:
        raise ValueError(f"Could not locate target host in SSH command: {raw_cmd!r}")

    user, host, port = _parse_destination(dest_token, default_user=user, default_port=port)
    if explicit_user is not None:
        user = explicit_user
    if explicit_port is not None:
        port = explicit_port

    provider = _detect_provider(host, role=role)
    auth_type = "password_env" if password_env_var else "key"
    resolved_id = (
        node_id.strip()
        if (node_id is not None and node_id.strip())
        else _generate_node_id(host, port, provider)
    )

    return ComputeNode(
        node_id=resolved_id,
        host=host,
        user=user,
        port=port,
        auth_type=auth_type,
        identity_file=identity_file,
        password_env_var=password_env_var,
        proxy_jump=proxy_jump,
        role=role,
        provider=provider,
        workdir=workdir,
        extra_ssh_opts=extra_ssh_opts,
    )


def _unquote_ssh_value(raw_val: str) -> str:
    try:
        parts = shlex.split(raw_val)
        if len(parts) == 1:
            return parts[0]
    except ValueError:
        pass
    return raw_val.strip().strip("'\"")


def parse_ssh_config(config_text: str) -> list[ComputeNode]:
    """Parse concrete Host blocks from OpenSSH ~/.ssh/config text into ComputeNode entries."""
    nodes: list[ComputeNode] = []
    current_aliases: list[str] = []
    current_opts: dict[str, str] = {}

    def _flush_block() -> None:
        if not current_aliases:
            return
        for alias in current_aliases:
            host = current_opts.get("hostname") or alias
            user = current_opts.get("user") or "root"
            port = _parse_port(current_opts["port"]) if "port" in current_opts else 22
            identity_file = current_opts.get("identityfile")
            proxy_jump = current_opts.get("proxyjump")
            provider = _detect_provider(host, role="direct")
            nodes.append(
                ComputeNode(
                    node_id=alias,
                    host=host,
                    user=user,
                    port=port,
                    auth_type="ssh_config",
                    identity_file=identity_file,
                    proxy_jump=proxy_jump,
                    ssh_config_alias=alias,
                    provider=provider,
                )
            )

    for raw_line in config_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z][A-Za-z0-9]*)\s*(?:=\s*|\s+)(.+)$", stripped)
        if not m:
            continue
        key = m.group(1).lower()
        raw_val = m.group(2).strip()

        if key == "host":
            _flush_block()
            current_opts = {}
            try:
                patterns = shlex.split(raw_val)
            except ValueError:
                patterns = raw_val.split()
            current_aliases = [
                p for p in patterns if "*" not in p and "?" not in p and not p.startswith("!")
            ]
        elif key == "match":
            _flush_block()
            current_opts = {}
            current_aliases = []
        elif current_aliases and key in {"hostname", "user", "port", "identityfile", "proxyjump"}:
            # OpenSSH first-match-wins semantics within a block
            if key not in current_opts:
                current_opts[key] = _unquote_ssh_value(raw_val)

    _flush_block()
    return nodes


def ssh_executable() -> str:
    """Use the system client, including Windows' optional OpenSSH feature."""
    if os.name != "nt":
        return "/usr/bin/ssh"
    system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OpenSSH", "ssh.exe")
    if os.path.isfile(system):
        return system
    client = shutil.which("ssh.exe")
    if not client:
        raise RuntimeError("Windows OpenSSH client unavailable")
    return client


def build_ssh_argv(
    node: ComputeNode,
    remote_cmd: str | None = None,
    control_dir: str | None = None,
    batch_mode: bool | None = None,
    port_forwards: list[tuple[int, str, int]] | None = None,
    background_no_cmd: bool = False,
) -> list[str]:
    """Construct system OpenSSH argv for a ComputeNode."""
    if node.auth_type.startswith("source:"):
        raise ValueError("Source plugins cannot use raw SSH aliases")
    if is_compshare_node(node):
        raise ValueError("CompShare nodes require the provider CLI, including for connections")
    argv: list[str] = [
        ssh_executable(),
        "-o",
        "ConnectTimeout=10",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=3",
    ]

    if control_dir and os.name == "posix":
        expanded_ctl = os.path.expanduser(str(control_dir))
        argv.extend(
            [
                "-o",
                "ControlMaster=auto",
                "-o",
                "ControlPersist=60s",
                "-o",
                f"ControlPath={expanded_ctl}/%C",
            ]
        )

    use_batch = (node.auth_type != "password_env") if batch_mode is None else batch_mode
    if use_batch:
        argv.extend(["-o", "BatchMode=yes"])
    else:
        argv.extend(["-o", "NumberOfPasswordPrompts=1"])

    use_alias = node.auth_type == "ssh_config" and bool(node.ssh_config_alias)
    if use_alias:
        target = str(node.ssh_config_alias)
        if node.port and node.port != 22:
            argv.extend(["-p", str(node.port)])
    else:
        target = f"{node.user}@{node.host}"
        argv.extend(["-p", str(node.port)])

    if node.identity_file:
        argv.extend(["-i", os.path.expanduser(node.identity_file)])

    if node.proxy_jump:
        argv.extend(["-J", node.proxy_jump])

    if node.extra_ssh_opts:
        argv.extend(node.extra_ssh_opts)

    for local_port, r_host, r_port in port_forwards or []:
        argv.extend(["-L", f"{local_port}:{r_host}:{r_port}"])

    if background_no_cmd:
        argv.append("-N")

    argv.append(target)

    if remote_cmd and not background_no_cmd:
        argv.append(remote_cmd)

    return argv


def build_ssh_shell_flag(node: ComputeNode, control_dir: str | None = None) -> str:
    """Build shell-escaped ssh command string (excluding target host and remote_cmd) for rsync -e."""
    full_argv = build_ssh_argv(node, remote_cmd=None, control_dir=control_dir)
    # Last token of build_ssh_argv(..., remote_cmd=None) is always the destination target.
    return shlex.join(full_argv[:-1])
