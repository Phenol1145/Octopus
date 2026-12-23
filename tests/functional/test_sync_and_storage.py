"""TDD tests for incremental file sync (octopus/sync.py) and cloud storage bridge (octopus/storage.py)."""

from __future__ import annotations

import asyncio
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import stat
import threading
from typing import Any
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

import pytest

from octopus.models import CommandResult, ComputeNode, StorageProfile
from octopus.storage import (
    CloudStorageBridge,
    StorageRegistry,
    build_rclone_command,
    build_webdav_worker_script,
)
from octopus.sync import DEFAULT_EXCLUDES, build_rsync_argv, sync_files


# ---------------------------------------------------------------------------
# Helpers: In-memory WebDAV HTTP server for zero-dependency worker verification
# ---------------------------------------------------------------------------


class _MiniWebDAVServer:
    """Thread-backed local HTTP server speaking WebDAV (PROPFIND, MKCOL, PUT, GET) with Basic Auth."""

    def __init__(self, root_dir: Path, username: str = "researcher", password: str = "s3cr3t!dav#token") -> None:
        self.root_dir = root_dir
        self.username = username
        self.password = password
        self.expected_auth = "Basic " + base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self.requests_log: list[tuple[str, str]] = []

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _check_auth(self) -> bool:
                auth = self.headers.get("Authorization", "")
                if auth != outer.expected_auth:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="OctopusDAV"')
                    self.end_headers()
                    return False
                return True

            def _resolve_fs_path(self) -> tuple[str, Path]:
                url_path = unquote(urlsplit(self.path).path)
                if not url_path.startswith("/dav"):
                    return url_path, outer.root_dir / "__invalid__"
                rel = url_path[len("/dav") :].lstrip("/")
                return url_path, (outer.root_dir / rel).resolve()

            def do_PROPFIND(self) -> None:
                if not self._check_auth():
                    return
                content_len = int(self.headers.get("Content-Length", "0") or "0")
                if content_len > 0:
                    _ = self.rfile.read(content_len)
                url_path, fs_path = self._resolve_fs_path()
                outer.requests_log.append(("PROPFIND", url_path))
                if not fs_path.exists():
                    self.send_response(404)
                    self.end_headers()
                    return

                depth = self.headers.get("Depth", "1")
                entries: list[tuple[str, Path]] = []
                base_href = url_path if not fs_path.is_dir() else (url_path.rstrip("/") + "/")
                entries.append((base_href, fs_path))
                if fs_path.is_dir() and depth != "0":
                    for child in sorted(fs_path.iterdir(), key=lambda p: p.name):
                        child_href = base_href + child.name + ("/" if child.is_dir() else "")
                        entries.append((child_href, child))

                multistatus = ET.Element("{DAV:}multistatus")
                for href, p in entries:
                    resp = ET.SubElement(multistatus, "{DAV:}response")
                    href_el = ET.SubElement(resp, "{DAV:}href")
                    href_el.text = href
                    propstat = ET.SubElement(resp, "{DAV:}propstat")
                    prop = ET.SubElement(propstat, "{DAV:}prop")
                    disp = ET.SubElement(prop, "{DAV:}displayname")
                    disp.text = p.name or "/"
                    rtype = ET.SubElement(prop, "{DAV:}resourcetype")
                    if p.is_dir():
                        ET.SubElement(rtype, "{DAV:}collection")
                    else:
                        clen = ET.SubElement(prop, "{DAV:}getcontentlength")
                        clen.text = str(p.stat().st_size)
                    lastmod = ET.SubElement(prop, "{DAV:}getlastmodified")
                    lastmod.text = "Sun, 13 Dec 2026 11:00:00 GMT"
                    st = ET.SubElement(propstat, "{DAV:}status")
                    st.text = "HTTP/1.1 200 OK"

                xml_bytes = ET.tostring(multistatus, encoding="utf-8", xml_declaration=True)
                self.send_response(207)
                self.send_header("Content-Type", "application/xml; charset=utf-8")
                self.send_header("Content-Length", str(len(xml_bytes)))
                self.end_headers()
                self.wfile.write(xml_bytes)

            def do_MKCOL(self) -> None:
                if not self._check_auth():
                    return
                url_path, fs_path = self._resolve_fs_path()
                outer.requests_log.append(("MKCOL", url_path))
                if fs_path.exists():
                    # RFC 4918: MKCOL on existing collection returns 405 Method Not Allowed
                    self.send_response(405)
                    self.end_headers()
                    return
                if not fs_path.parent.exists():
                    self.send_response(409)
                    self.end_headers()
                    return
                fs_path.mkdir()
                self.send_response(201)
                self.end_headers()

            def do_PUT(self) -> None:
                if not self._check_auth():
                    return
                url_path, fs_path = self._resolve_fs_path()
                outer.requests_log.append(("PUT", url_path))
                if not fs_path.parent.exists():
                    self.send_response(409)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                remaining = length
                with fs_path.open("wb") as fh:
                    while remaining > 0:
                        chunk = self.rfile.read(min(65536, remaining))
                        if not chunk:
                            break
                        fh.write(chunk)
                        remaining -= len(chunk)
                self.send_response(201)
                self.end_headers()

            def do_GET(self) -> None:
                if not self._check_auth():
                    return
                url_path, fs_path = self._resolve_fs_path()
                outer.requests_log.append(("GET", url_path))
                if not fs_path.is_file():
                    self.send_response(404)
                    self.end_headers()
                    return
                data = fs_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.endpoint_url = f"http://127.0.0.1:{self.port}/dav/"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _MiniWebDAVServer:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=3.0)


# ---------------------------------------------------------------------------
# 1. rsync argv generation & sync_files (SSH_ASKPASS + tar-over-ssh fallback)
# ---------------------------------------------------------------------------


def test_default_excludes_contains_required_patterns():
    expected = (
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
    assert DEFAULT_EXCLUDES == expected


def test_build_rsync_argv_push_custom_ssh_port_identity_proxyjump_delete_dry_run():
    node = ComputeNode(
        node_id="runpod-h100",
        host="203.0.113.42",
        user="ubuntu",
        port=41222,
        auth_type="key",
        identity_file="/keys/id_ed25519",
        proxy_jump="jumpuser@bastion.lab.edu:2222",
    )
    argv = build_rsync_argv(
        node,
        local_path="/local/proj/",
        remote_path="/workspace/proj/",
        direction="push",
        excludes=[".git", "checkpoints/*.pt"],
        delete=True,
        dry_run=True,
        control_dir="/tmp/octo-ctl",
    )

    assert argv[0] == "/usr/bin/rsync"
    assert "-az" in argv
    assert "--partial" in argv
    assert "--delete" in argv
    assert "--dry-run" in argv
    assert "--exclude=.git" in argv
    assert "--exclude=checkpoints/*.pt" in argv
    assert "--exclude=node_modules" not in argv

    e_idx = argv.index("-e")
    ssh_cmd = argv[e_idx + 1]
    ssh_tokens = shlex.split(ssh_cmd)
    assert ssh_tokens[0] == "/usr/bin/ssh"
    assert "-p" in ssh_tokens and ssh_tokens[ssh_tokens.index("-p") + 1] == "41222"
    assert "-i" in ssh_tokens and ssh_tokens[ssh_tokens.index("-i") + 1] == "/keys/id_ed25519"
    assert "-J" in ssh_tokens and ssh_tokens[ssh_tokens.index("-J") + 1] == "jumpuser@bastion.lab.edu:2222"
    assert "BatchMode=yes" in ssh_cmd
    assert "StrictHostKeyChecking=accept-new" in ssh_cmd
    assert "/tmp/octo-ctl" in ssh_cmd

    assert argv[-2:] == ["/local/proj/", "ubuntu@203.0.113.42:/workspace/proj/"]


def test_build_rsync_argv_pull_ssh_config_and_password_env_modes():
    alias_node = ComputeNode(
        node_id="lab-cluster",
        host="ignored.internal",
        user="alice",
        auth_type="ssh_config",
        ssh_config_alias="lab-a100",
    )
    pull_argv = build_rsync_argv(
        alias_node,
        local_path="/local/results/",
        remote_path="/scratch/results/",
        direction="pull",
    )
    for pat in DEFAULT_EXCLUDES:
        assert f"--exclude={pat}" in pull_argv
    assert "--delete" not in pull_argv
    assert "--dry-run" not in pull_argv
    assert pull_argv[-2:] == ["lab-a100:/scratch/results/", "/local/results/"]

    alias_ssh = pull_argv[pull_argv.index("-e") + 1]
    assert "BatchMode=yes" in alias_ssh
    assert "-p " not in alias_ssh

    pw_node = ComputeNode(
        node_id="autodl-4090",
        host="connect.westb.seetacloud.com",
        user="root",
        port=38122,
        auth_type="password_env",
        password_env_var="OCTOPUS_AUTODL_PASS",
    )
    pw_argv = build_rsync_argv(pw_node, "/a/", "/b/", direction="push")
    pw_ssh = pw_argv[pw_argv.index("-e") + 1]
    assert "BatchMode=yes" not in pw_ssh
    assert "StrictHostKeyChecking=accept-new" in pw_ssh
    assert "-p 38122" in pw_ssh


def test_sync_files_password_env_uses_ephemeral_askpass_and_cleans_up(tmp_path: Path):
    secret_value = "Aut0DL#SuperSecret99!"
    env_file = tmp_path / ".env"
    env_file.write_text(f"OCTOPUS_TEST_SSH_PASS='{secret_value}'\n", encoding="utf-8")

    node = ComputeNode(
        node_id="autodl-1",
        host="connect.autodl.com",
        user="root",
        port=29100,
        auth_type="password_env",
        password_env_var="OCTOPUS_TEST_SSH_PASS",
    )

    observed: dict[str, Any] = {}

    async def fake_runner(argv: list[str], *, env: dict[str, str] | None = None, timeout: float = 300.0):
        cmd_joined = " ".join(argv)
        assert secret_value not in cmd_joined
        assert env is not None
        askpass_path = Path(env["SSH_ASKPASS"])
        assert askpass_path.exists()
        mode = stat.S_IMODE(askpass_path.stat().st_mode)
        assert mode == 0o700
        script_body = askpass_path.read_text(encoding="utf-8")
        assert secret_value not in script_body
        assert "OCTOPUS_ASKPASS_SECRET" in script_body
        assert env["OCTOPUS_ASKPASS_SECRET"] == secret_value
        assert env["SSH_ASKPASS_REQUIRE"] == "force"
        observed["askpass_path"] = askpass_path
        return (0, "sent 1024 bytes", "")

    result = asyncio.run(
        sync_files(
            node,
            local_path="/local/src/",
            remote_path="/root/autodl-tmp/src/",
            direction="push",
            env_path=env_file,
            subprocess_runner=fake_runner,
        )
    )

    assert result["ok"] is True
    assert result["method"] == "rsync"
    assert result["direction"] == "push"
    assert result["exit_code"] == 0
    assert isinstance(result["duration_sec"], float)
    # Ephemeral askpass helper MUST be unlinked in finally block
    assert not observed["askpass_path"].exists()


def test_sync_files_falls_back_to_tar_over_ssh_on_exit_127():
    node = ComputeNode(
        node_id="vast-minimal",
        host="198.51.100.9",
        user="root",
        port=22022,
        auth_type="key",
        identity_file="/keys/vast_rsa",
    )

    calls: list[list[str]] = []

    async def fake_runner(argv: list[str], *, env: dict[str, str] | None = None, timeout: float = 300.0):
        calls.append(argv)
        if argv[0] == "/usr/bin/rsync":
            return (127, "", "bash: rsync: command not found")
        return (0, "", "")

    res = asyncio.run(
        sync_files(
            node,
            local_path="/local/code/",
            remote_path="~/workspace/code/",
            direction="push",
            excludes=[".git", "__pycache__"],
            subprocess_runner=fake_runner,
        )
    )

    assert res["ok"] is True
    assert res["method"] == "tar_ssh"
    assert res["direction"] == "push"
    assert res["exit_code"] == 0
    assert len(calls) == 2
    assert calls[0][0] == "/usr/bin/rsync"

    fallback_str = " ".join(calls[1])
    assert "tar" in fallback_str
    assert "-czf -" in fallback_str
    assert "/usr/bin/ssh" in fallback_str
    assert "22022" in fallback_str
    assert "--exclude=.git" in fallback_str
    assert "--exclude=__pycache__" in fallback_str


def test_sync_files_remote_rsync_missing_code_12_and_non_fallback_error_and_cleanup_on_exception(tmp_path: Path):
    node = ComputeNode(
        node_id="runpod-minimal",
        host="203.0.113.77",
        user="root",
        port=30122,
        auth_type="password_env",
        password_env_var="OCTOPUS_RP_PASS",
    )
    env_file = tmp_path / ".env"
    env_file.write_text("OCTOPUS_RP_PASS=TopSecretPass123\n", encoding="utf-8")

    # Case A: local rsync exits 12 because remote container printed "rsync: command not found"
    seen_calls: list[list[str]] = []

    async def remote_12_runner(argv: list[str], *, env: dict[str, str] | None = None, timeout: float = 300.0):
        seen_calls.append(argv)
        if argv[0] == "/usr/bin/rsync":
            return (12, "", "sh: 1: rsync: not found\nrsync error: error in rsync protocol data stream (code 12)")
        return (0, "ok", "")

    res_fallback = asyncio.run(
        sync_files(node, "/local/a/", "/remote/a/", env_path=env_file, subprocess_runner=remote_12_runner)
    )
    assert res_fallback["ok"] is True
    assert res_fallback["method"] == "tar_ssh"
    assert len(seen_calls) == 2

    # Case B: SSH connection error (exit 255) should NOT fallback to tar_ssh
    async def ssh_fail_runner(argv: list[str], *, env: dict[str, str] | None = None, timeout: float = 300.0):
        return (255, "", "ssh: connect to host 203.0.113.77 port 30122: Connection refused")

    res_err = asyncio.run(
        sync_files(node, "/local/a/", "/remote/a/", env_path=env_file, subprocess_runner=ssh_fail_runner)
    )
    assert res_err["ok"] is False
    assert res_err["method"] == "rsync"
    assert res_err["exit_code"] == 255

    # Case C: Exception inside runner still unlinks ephemeral SSH_ASKPASS file
    leaked_paths: list[Path] = []

    async def exploding_runner(argv: list[str], *, env: dict[str, str] | None = None, timeout: float = 300.0):
        assert env is not None
        leaked_paths.append(Path(env["SSH_ASKPASS"]))
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(
            sync_files(node, "/local/a/", "/remote/a/", env_path=env_file, subprocess_runner=exploding_runner)
        )
    assert len(leaked_paths) == 1
    assert not leaked_paths[0].exists()

    with pytest.raises(ValueError):
        build_rsync_argv(node, "/a", "/b", direction="sideways")


def test_sync_files_tar_fallback_real_pipeline_push_and_pull_respects_excludes(tmp_path: Path):
    """End-to-end verification that the tar-over-ssh shell pipeline actually transfers files & honors excludes."""
    src_dir = tmp_path / "src_proj"
    src_dir.mkdir()
    (src_dir / "train.py").write_text("print('hello gpu')\n", encoding="utf-8")
    sub = src_dir / "models"
    sub.mkdir()
    (sub / "net.py").write_text("LAYER = 4\n", encoding="utf-8")
    git_dir = src_dir / ".git"
    git_dir.mkdir()
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    pycache = src_dir / "__pycache__"
    pycache.mkdir()
    (pycache / "train.cpython-312.pyc").write_bytes(b"\x00\x01\x02")

    remote_sim_dir = tmp_path / "remote_workspace"
    pulled_dir = tmp_path / "pulled_back"

    # Fake ssh executable that runs the final remote command locally using /bin/sh -c
    fake_ssh = tmp_path / "fake_ssh.sh"
    fake_ssh.write_text(
        '#!/bin/sh\n'
        '# Skip ssh flags until the remote command (last argument)\n'
        'last=""\n'
        'for arg in "$@"; do last="$arg"; done\n'
        'exec /bin/sh -c "$last"\n',
        encoding="utf-8",
    )
    fake_ssh.chmod(0o755)

    node = ComputeNode(node_id="local-sim", host="127.0.0.1", user="root", port=22)

    async def local_pipeline_runner(argv: list[str], *, env: dict[str, str] | None = None, timeout: float = 300.0):
        if argv[0] == "/usr/bin/rsync":
            return (127, "", "rsync: command not found")
        patched_argv = [a.replace("/usr/bin/ssh", str(fake_ssh)) for a in argv]
        proc = await asyncio.create_subprocess_exec(
            *patched_argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return (proc.returncode or 0, out_b.decode("utf-8"), err_b.decode("utf-8"))

    push_res = asyncio.run(
        sync_files(
            node,
            local_path=f"{src_dir}/",
            remote_path=f"{remote_sim_dir}/",
            direction="push",
            subprocess_runner=local_pipeline_runner,
        )
    )
    assert push_res["ok"] is True
    assert push_res["method"] == "tar_ssh"
    assert (remote_sim_dir / "train.py").read_text(encoding="utf-8") == "print('hello gpu')\n"
    assert (remote_sim_dir / "models" / "net.py").read_text(encoding="utf-8") == "LAYER = 4\n"
    assert not (remote_sim_dir / ".git").exists()
    assert not (remote_sim_dir / "__pycache__").exists()

    # Create a remote artifact and an excluded wandb folder, then pull back
    (remote_sim_dir / "metrics.json").write_text('{"loss": 0.12}', encoding="utf-8")
    (remote_sim_dir / "wandb").mkdir()
    (remote_sim_dir / "wandb" / "debug.log").write_text("skip me", encoding="utf-8")

    pull_res = asyncio.run(
        sync_files(
            node,
            local_path=f"{pulled_dir}/",
            remote_path=f"{remote_sim_dir}/",
            direction="pull",
            subprocess_runner=local_pipeline_runner,
        )
    )
    assert pull_res["ok"] is True
    assert pull_res["method"] == "tar_ssh"
    assert (pulled_dir / "metrics.json").read_text(encoding="utf-8") == '{"loss": 0.12}'
    assert (pulled_dir / "models" / "net.py").exists()
    assert not (pulled_dir / "wandb").exists()


# ---------------------------------------------------------------------------
# 2. StorageRegistry CRUD
# ---------------------------------------------------------------------------


def test_storage_registry_crud_and_atomic_persistence(tmp_path: Path):
    reg = StorageRegistry(tmp_path)
    dav = StorageProfile(
        profile_id="jianguoyun",
        kind="webdav",
        endpoint_url="https://dav.jianguoyun.com/dav/",
        username="user@example.com",
        password_env_var="OCTOPUS_JGY_PASS",
        base_path="/octopus",
        notes="Primary WebDAV",
    )
    alist = StorageProfile(
        profile_id="lab-alist",
        kind="rclone",
        rclone_remote="alist",
        base_path="/shared/datasets",
    )

    assert reg.list_profiles() == []
    reg.upsert_profile(dav)
    reg.upsert_profile(alist)

    assert (tmp_path / "storage.json").is_file()
    assert len(reg.list_profiles()) == 2
    assert reg.get_profile("jianguoyun") == dav

    # Update existing profile
    updated_dav = StorageProfile(
        profile_id="jianguoyun",
        kind="webdav",
        endpoint_url="https://dav.jianguoyun.com/dav/",
        username="user@example.com",
        password_env_var="OCTOPUS_JGY_PASS_V2",
        base_path="/octopus_v2",
    )
    reg.upsert_profile(updated_dav)

    # Reload from disk in fresh instance
    reg2 = StorageRegistry(tmp_path)
    assert len(reg2.list_profiles()) == 2
    assert reg2.get_profile("jianguoyun").base_path == "/octopus_v2"
    assert reg2.get_profile("jianguoyun").password_env_var == "OCTOPUS_JGY_PASS_V2"

    assert reg2.remove_profile("jianguoyun") is True
    assert reg2.remove_profile("jianguoyun") is False
    with pytest.raises(KeyError):
        reg2.get_profile("jianguoyun")


# ---------------------------------------------------------------------------
# 3. WebDAV zero-dependency worker & CloudStorageBridge (stdin secret safety)
# ---------------------------------------------------------------------------


class _LoopbackRunner:
    """Simulates SSHTransport.run locally while recording every command string and stdin payload."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run(
        self,
        node: ComputeNode,
        command: str,
        timeout: float = 60.0,
        stdin_data: str | None = None,
    ) -> CommandResult:
        self.calls.append(
            {
                "node_id": node.node_id,
                "command": command,
                "timeout": timeout,
                "stdin_data": stdin_data,
            }
        )
        proc = await asyncio.create_subprocess_exec(
            "/bin/sh",
            "-c",
            command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        in_bytes = stdin_data.encode("utf-8") if stdin_data is not None else None
        out_b, err_b = await asyncio.wait_for(proc.communicate(in_bytes), timeout=timeout)
        return CommandResult(
            node_id=node.node_id,
            command=command,
            exit_code=proc.returncode or 0,
            stdout=out_b.decode("utf-8"),
            stderr=err_b.decode("utf-8"),
            duration_sec=0.05,
        )


def test_webdav_worker_and_bridge_end_to_end_never_leaks_credentials_in_cli(tmp_path: Path):
    dav_root = tmp_path / "dav_server_root"
    (dav_root / "datasets").mkdir(parents=True)
    (dav_root / "datasets" / "readme.txt").write_text("imagenet subset v1", encoding="utf-8")

    dav_user = "octo_researcher"
    dav_secret = "UltraSecret!WebDAV#Token2026"

    env_file = tmp_path / ".env"
    env_file.write_text(f'OCTOPUS_DAV_SECRET="{dav_secret}"\n', encoding="utf-8")

    worker_src = build_webdav_worker_script()
    assert dav_secret not in worker_src
    assert dav_user not in worker_src

    reg = StorageRegistry(tmp_path / "reg")
    bridge = CloudStorageBridge(reg, env_path=env_file)

    with _MiniWebDAVServer(dav_root, username=dav_user, password=dav_secret) as srv:
        reg.upsert_profile(
            StorageProfile(
                profile_id="local-dav",
                kind="webdav",
                endpoint_url=srv.endpoint_url,
                username=dav_user,
                password_env_var="OCTOPUS_DAV_SECRET",
                base_path="/datasets",
            )
        )

        # 1) Local webdav_list (no node/runner)
        items = asyncio.run(bridge.webdav_list("local-dav", dav_path="/"))
        assert len(items) == 1
        assert items[0]["name"] == "readme.txt"
        assert items[0]["is_dir"] is False
        assert items[0]["size"] == len("imagenet subset v1")

        # 2) Upload single file + directory from simulated GPU node via runner
        node = ComputeNode(node_id="gpu-node-1", host="10.0.0.12")
        runner = _LoopbackRunner()

        node_ckpt_dir = tmp_path / "node_ckpt"
        (node_ckpt_dir / "step_100").mkdir(parents=True)
        (node_ckpt_dir / "config.json").write_text('{"hidden": 1024}', encoding="utf-8")
        (node_ckpt_dir / "step_100" / "weights.bin").write_bytes(b"WEIGHTS_PAYLOAD" * 200)

        up_file_res = asyncio.run(
            bridge.webdav_transfer(
                profile_id="local-dav",
                direction="upload",
                node_path=str(node_ckpt_dir / "config.json"),
                dav_path="/runs/exp1/config.json",
                node=node,
                runner=runner,
            )
        )
        assert up_file_res["ok"] is True
        assert up_file_res["files"] == 1
        assert up_file_res["bytes"] == len('{"hidden": 1024}')
        assert (dav_root / "datasets" / "runs" / "exp1" / "config.json").is_file()

        up_dir_res = asyncio.run(
            bridge.webdav_transfer(
                profile_id="local-dav",
                direction="upload",
                node_path=str(node_ckpt_dir),
                dav_path="/runs/exp1_full",
                node=node,
                runner=runner,
            )
        )
        assert up_dir_res["ok"] is True
        assert up_dir_res["files"] == 2

        # 3) Remote webdav_list via runner
        remote_items = asyncio.run(
            bridge.webdav_list("local-dav", dav_path="/runs/exp1_full", node=node, runner=runner)
        )
        by_name = {it["name"]: it for it in remote_items}
        assert set(by_name.keys()) == {"config.json", "step_100"}
        assert by_name["step_100"]["is_dir"] is True
        assert by_name["config.json"]["is_dir"] is False

        # 4) Download single file & recursive directory to simulated GPU node
        dl_single_target = tmp_path / "dl_single" / "fetched_config.json"
        dl_single_res = asyncio.run(
            bridge.webdav_transfer(
                profile_id="local-dav",
                direction="download",
                node_path=str(dl_single_target),
                dav_path="/runs/exp1/config.json",
                node=node,
                runner=runner,
            )
        )
        assert dl_single_res["ok"] is True
        assert dl_single_target.read_text(encoding="utf-8") == '{"hidden": 1024}'

        dl_dir_target = tmp_path / "dl_dir"
        dl_dir_res = asyncio.run(
            bridge.webdav_transfer(
                profile_id="local-dav",
                direction="download",
                node_path=str(dl_dir_target),
                dav_path="/runs/exp1_full/",
                node=node,
                runner=runner,
            )
        )
        assert dl_dir_res["ok"] is True
        assert (dl_dir_target / "config.json").read_text(encoding="utf-8") == '{"hidden": 1024}'
        assert (dl_dir_target / "step_100" / "weights.bin").read_bytes() == b"WEIGHTS_PAYLOAD" * 200

        # CRITICAL SECURITY ASSERTION: credentials NEVER appeared in ANY CLI command string!
        assert len(runner.calls) >= 4
        for call in runner.calls:
            assert dav_secret not in call["command"]
            assert dav_user not in call["command"]
            assert "OCTOPUS_DAV_SECRET" not in call["command"]
            assert call["stdin_data"] is not None
            parsed_stdin = json.loads(call["stdin_data"])
            assert parsed_stdin["password"] == dav_secret

        # 5) Direct worker "mkdir" action (201 for new parents + 405 for existing) & paths with spaces
        mkdir_payload = json.dumps(
            {
                "action": "mkdir",
                "endpoint_url": srv.endpoint_url,
                "base_path": "/datasets",
                "dav_path": "/nested dir/sub folder/leaf",
                "username": dav_user,
                "password": dav_secret,
            }
        )
        mkdir_cmd_res = asyncio.run(
            runner.run(node, f"python3 -c {shlex.quote(worker_src)}", stdin_data=mkdir_payload)
        )
        assert mkdir_cmd_res.exit_code == 0
        assert json.loads(mkdir_cmd_res.stdout)["ok"] is True
        assert (dav_root / "datasets" / "nested dir" / "sub folder" / "leaf").is_dir()

        # Re-running mkdir on existing folders (HTTP 405) must still succeed cleanly
        mkdir_again = asyncio.run(
            runner.run(node, f"python3 -c {shlex.quote(worker_src)}", stdin_data=mkdir_payload)
        )
        assert mkdir_again.exit_code == 0
        assert json.loads(mkdir_again.stdout)["ok"] is True


def test_cloud_storage_bridge_missing_secret_raises_runtime_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("OCTOPUS_NONEXISTENT_WEBDAV_KEY", raising=False)
    reg = StorageRegistry(tmp_path / "reg")
    reg.upsert_profile(
        StorageProfile(
            profile_id="broken-dav",
            kind="webdav",
            endpoint_url="https://dav.example.com/dav/",
            username="bob",
            password_env_var="OCTOPUS_NONEXISTENT_WEBDAV_KEY",
        )
    )
    bridge = CloudStorageBridge(reg, env_path=tmp_path / "missing.env")
    with pytest.raises(RuntimeError, match="OCTOPUS_NONEXISTENT_WEBDAV_KEY"):
        bridge._resolve_secret("OCTOPUS_NONEXISTENT_WEBDAV_KEY")


# ---------------------------------------------------------------------------
# 4. rclone command generation & CloudStorageBridge.rclone_transfer
# ---------------------------------------------------------------------------


def test_build_rclone_command_normalizes_remote_and_quotes_paths():
    alist = StorageProfile(
        profile_id="alist",
        kind="rclone",
        rclone_remote="alist",
        base_path="/ai-datasets",
    )
    aliyun = StorageProfile(
        profile_id="aliyun",
        kind="rclone",
        rclone_remote="aliyun:",
        base_path="/backups/",
    )

    cmd_list = build_rclone_command(alist, action="list", cloud_path="/llms")
    assert "rclone" in cmd_list
    assert "alist:ai-datasets/llms" in cmd_list

    cmd_mkdir = build_rclone_command(aliyun, action="mkdir", cloud_path="2026/run 1")
    assert "rclone mkdir" in cmd_mkdir
    assert shlex.quote("aliyun:backups/2026/run 1") in cmd_mkdir

    cmd_copy_up = build_rclone_command(
        alist,
        action="copy_to_cloud",
        cloud_path="ckpts/exp 1",
        node_path="/root/autodl-tmp/exp 1",
        transfers=12,
        extra_flags=["--fast-list"],
    )
    tokens_up = shlex.split(cmd_copy_up)
    assert tokens_up[:2] == ["rclone", "copy"]
    assert "--transfers=12" in tokens_up
    assert "--fast-list" in tokens_up
    assert tokens_up[-3:-1] == ["/root/autodl-tmp/exp 1", "alist:ai-datasets/ckpts/exp 1"] or (
        "/root/autodl-tmp/exp 1" in tokens_up
        and "alist:ai-datasets/ckpts/exp 1" in tokens_up
        and tokens_up.index("/root/autodl-tmp/exp 1") < tokens_up.index("alist:ai-datasets/ckpts/exp 1")
    )

    cmd_copy_down = build_rclone_command(
        aliyun,
        action="copy_from_cloud",
        cloud_path="weights/llama",
        node_path="/data/llama",
        transfers=6,
    )
    tokens_down = shlex.split(cmd_copy_down)
    assert tokens_down[:2] == ["rclone", "copy"]
    assert tokens_down.index("aliyun:backups/weights/llama") < tokens_down.index("/data/llama")

    cmd_sync_up = build_rclone_command(
        aliyun,
        action="sync_to_cloud",
        cloud_path="mirror",
        node_path="/data/mirror",
    )
    assert shlex.split(cmd_sync_up)[:2] == ["rclone", "sync"]

    cmd_sync_down = build_rclone_command(
        aliyun,
        action="sync_from_cloud",
        cloud_path="mirror",
        node_path="/data/mirror",
    )
    tokens_sync_down = shlex.split(cmd_sync_down)
    assert tokens_sync_down[:2] == ["rclone", "sync"]
    assert tokens_sync_down.index("aliyun:backups/mirror") < tokens_sync_down.index("/data/mirror")


def test_rclone_transfer_executes_via_runner_and_surfaces_install_hint_on_127(tmp_path: Path):
    reg = StorageRegistry(tmp_path / "reg")
    reg.upsert_profile(
        StorageProfile(
            profile_id="onedrive-lab",
            kind="rclone",
            rclone_remote="onedrive:",
            base_path="/experiments",
        )
    )
    bridge = CloudStorageBridge(reg, env_path=tmp_path / ".env")
    node = ComputeNode(node_id="node-a100", host="10.0.0.5")

    class FakeRcloneRunner:
        def __init__(self, exit_code: int, stderr: str = "") -> None:
            self.exit_code = exit_code
            self.stderr = stderr
            self.commands: list[str] = []

        async def run(self, n: ComputeNode, command: str, timeout: float = 1800.0, **kwargs: Any) -> CommandResult:
            self.commands.append(command)
            return CommandResult(
                node_id=n.node_id,
                command=command,
                exit_code=self.exit_code,
                stdout="",
                stderr=self.stderr,
                duration_sec=1.2,
            )

    ok_runner = FakeRcloneRunner(exit_code=0)
    ok_res = asyncio.run(
        bridge.rclone_transfer(
            profile_id="onedrive-lab",
            direction="upload",
            node_path="/workspace/out",
            cloud_path="run-42",
            node=node,
            runner=ok_runner,
            mode="copy",
            transfers=16,
        )
    )
    assert ok_res.exit_code == 0
    assert len(ok_runner.commands) == 1
    assert "command -v rclone" in ok_runner.commands[0]
    assert "onedrive:experiments/run-42" in ok_runner.commands[0]
    assert "--transfers=16" in ok_runner.commands[0]

    missing_runner = FakeRcloneRunner(exit_code=127, stderr="bash: rclone: command not found")
    missing_res = asyncio.run(
        bridge.rclone_transfer(
            profile_id="onedrive-lab",
            direction="download",
            node_path="/workspace/data",
            cloud_path="imagenet",
            node=node,
            runner=missing_runner,
            mode="sync",
        )
    )
    assert missing_res.exit_code == 127
    assert "rclone" in missing_res.stderr.lower()
    assert "install" in missing_res.stderr.lower()
