"""TDD unit tests for octopus.ssh_parser, octopus.registry, and octopus.transport."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shlex
import stat
import subprocess
from typing import Any

import pytest

from octopus.models import CommandResult, ComputeNode, CostPolicy
from octopus.registry import NodeRegistry
from octopus.ssh_parser import (
    build_ssh_argv,
    build_ssh_shell_flag,
    parse_ssh_command,
    parse_ssh_config,
)
from octopus.transport import SSHTransport, load_env_secrets, prepare_askpass_env


# ---------------------------------------------------------------------------
# 1. ssh_parser tests
# ---------------------------------------------------------------------------


class TestParseSshCommand:
    def test_parse_autodl_rental_string(self) -> None:
        node = parse_ssh_command("ssh -p 38122 root@connect.westb.seetacloud.com")
        assert node.user == "root"
        assert node.host == "connect.westb.seetacloud.com"
        assert node.port == 38122
        assert node.provider == "autodl"
        assert node.auth_type == "key"
        assert node.role == "direct"
        assert node.workdir == "~/workspace"
        assert node.node_id == "autodl-38122"

    def test_parse_identity_proxyjump_and_trailing_port(self) -> None:
        node = parse_ssh_command(
            "ssh -i ~/.ssh/id_ed25519 -J jump@1.2.3.4 ubuntu@10.0.0.5 -p 2222",
            node_id="priv-gpu-01",
            workdir="/data/work",
        )
        assert node.node_id == "priv-gpu-01"
        assert node.user == "ubuntu"
        assert node.host == "10.0.0.5"
        assert node.port == 2222
        assert node.identity_file == "~/.ssh/id_ed25519"
        assert node.proxy_jump == "jump@1.2.3.4"
        assert node.provider == "custom"
        assert node.auth_type == "key"
        assert node.workdir == "/data/work"

    def test_parse_compact_host_colon_port_and_basic_ssh(self) -> None:
        n1 = parse_ssh_command("root@1.2.3.4:22022")
        assert n1.user == "root"
        assert n1.host == "1.2.3.4"
        assert n1.port == 22022
        assert n1.provider == "custom"
        assert "22022" in n1.node_id

        n2 = parse_ssh_command("ssh user@host")
        assert n2.user == "user"
        assert n2.host == "host"
        assert n2.port == 22
        assert n2.node_id == "host"

    def test_parse_with_password_env_var(self) -> None:
        node = parse_ssh_command(
            "ssh -p 41009 root@region-3.autodl.com",
            password_env_var="AUTODL_GPU_PASS",
        )
        assert node.provider == "autodl"
        assert node.auth_type == "password_env"
        assert node.password_env_var == "AUTODL_GPU_PASS"

    @pytest.mark.parametrize(
        ("raw_cmd", "role", "expected_provider"),
        [
            ("ssh -p 10200 root@ssh.runpod.io", "direct", "runpod"),
            ("ssh -p 40512 root@ssh5.vast.ai", "direct", "vastai"),
            ("ssh ubuntu@192-0-2-1.cloud.lambdalabs.com", "direct", "lambda"),
            ("ssh -p 22111 featurize@workspace.featurize.cn", "direct", "featurize"),
            ("ssh alice@hpc-login.university.edu", "slurm_login", "slurm"),
            ("ssh -p 38122 root@connect.westb.seetacloud.com", "slurm_login", "autodl"),
        ],
    )
    def test_provider_detection_and_slurm_role(
        self, raw_cmd: str, role: str, expected_provider: str
    ) -> None:
        node = parse_ssh_command(raw_cmd, role=role)
        assert node.provider == expected_provider
        assert node.role == role

    @pytest.mark.parametrize(
        "forbidden_cmd",
        [
            "sshpass -p myPlainSecret123 ssh -p 38122 root@connect.westb.seetacloud.com",
            "/usr/local/bin/sshpass -p 'secret' ssh root@1.2.3.4",
            "sshpass -f pass.txt ssh root@1.2.3.4",
            "ssh://root:plaintext@1.2.3.4:2222",
            "root:plaintext@1.2.3.4",
        ],
    )
    def test_rejects_sshpass_plaintext_passwords(self, forbidden_cmd: str) -> None:
        with pytest.raises(ValueError) as exc_info:
            parse_ssh_command(forbidden_cmd)
        msg = str(exc_info.value)
        assert "~/.env" in msg
        assert "password_env_var" in msg

    def test_parse_combined_short_flags_login_flag_and_ssh_uri(self) -> None:
        n1 = parse_ssh_command("ssh -p38122 -l ubuntu -i~/.ssh/key -o Compression=yes 10.0.1.9")
        assert n1.user == "ubuntu"
        assert n1.host == "10.0.1.9"
        assert n1.port == 38122
        assert n1.identity_file == "~/.ssh/key"
        assert n1.extra_ssh_opts == ["-o", "Compression=yes"]

        n2 = parse_ssh_command("ssh://researcher@gpu.example.org:2200")
        assert n2.user == "researcher"
        assert n2.host == "gpu.example.org"
        assert n2.port == 2200


class TestParseSshConfig:
    def test_parses_concrete_hosts_and_ignores_wildcards(self) -> None:
        config_text = """
        # Global defaults should not emit a node
        Host *
            ServerAliveInterval 60

        Host *.internal.corp gpu-?
            User ignored

        Host lab-a100
            HostName 192.168.50.10
            User researcher
            Port 2202
            IdentityFile ~/.ssh/id_lab
            ProxyJump bastion.university.edu

        Host bare-alias
            IdentityFile ~/.ssh/id_rsa

        Host multi-1 multi-2 *.skipme
            HostName 10.10.0.9
            User ubuntu
        """
        nodes = parse_ssh_config(config_text)
        by_id = {n.node_id: n for n in nodes}
        assert set(by_id.keys()) == {"lab-a100", "bare-alias", "multi-1", "multi-2"}

        lab = by_id["lab-a100"]
        assert lab.host == "192.168.50.10"
        assert lab.user == "researcher"
        assert lab.port == 2202
        assert lab.identity_file == "~/.ssh/id_lab"
        assert lab.proxy_jump == "bastion.university.edu"
        assert lab.ssh_config_alias == "lab-a100"
        assert lab.auth_type == "ssh_config"

        bare = by_id["bare-alias"]
        assert bare.host == "bare-alias"
        assert bare.user == "root"
        assert bare.port == 22
        assert bare.identity_file == "~/.ssh/id_rsa"
        assert bare.ssh_config_alias == "bare-alias"
        assert bare.auth_type == "ssh_config"

        assert by_id["multi-1"].host == "10.10.0.9"
        assert by_id["multi-2"].user == "ubuntu"


class TestBuildSshArgvAndShellFlag:
    def test_build_ssh_argv_key_auth_with_control_dir_and_options(self) -> None:
        node = ComputeNode(
            node_id="gpu-1",
            host="10.0.0.8",
            user="ubuntu",
            port=2222,
            auth_type="key",
            identity_file="~/.ssh/id_ed25519",
            proxy_jump="jump@1.2.3.4",
            extra_ssh_opts=["-o", "Compression=yes"],
        )
        argv = build_ssh_argv(
            node,
            remote_cmd="nvidia-smi -L",
            control_dir="/tmp/octo-ctl",
        )
        assert argv[0] == "/usr/bin/ssh"
        assert "ConnectTimeout=10" in argv
        assert "StrictHostKeyChecking=accept-new" in argv
        assert "ServerAliveInterval=30" in argv
        assert "ServerAliveCountMax=3" in argv
        assert "ControlMaster=auto" in argv
        assert "ControlPersist=60s" in argv
        assert "ControlPath=/tmp/octo-ctl/%C" in argv
        assert "BatchMode=yes" in argv
        assert "NumberOfPasswordPrompts=1" not in argv

        p_idx = argv.index("-p")
        assert argv[p_idx + 1] == "2222"
        i_idx = argv.index("-i")
        assert argv[i_idx + 1] == os.path.expanduser("~/.ssh/id_ed25519")
        j_idx = argv.index("-J")
        assert argv[j_idx + 1] == "jump@1.2.3.4"
        assert "Compression=yes" in argv
        assert argv[-2] == "ubuntu@10.0.0.8"
        assert argv[-1] == "nvidia-smi -L"

    def test_build_ssh_argv_password_env_and_batch_override(self) -> None:
        node = ComputeNode(
            node_id="autodl-1",
            host="connect.westb.seetacloud.com",
            user="root",
            port=38122,
            auth_type="password_env",
            password_env_var="AUTODL_PW",
        )
        argv_default = build_ssh_argv(node, remote_cmd="hostname")
        assert "NumberOfPasswordPrompts=1" in argv_default
        assert "BatchMode=yes" not in argv_default

        argv_forced_batch = build_ssh_argv(node, remote_cmd="hostname", batch_mode=True)
        assert "BatchMode=yes" in argv_forced_batch
        assert "NumberOfPasswordPrompts=1" not in argv_forced_batch

    def test_build_ssh_argv_ssh_config_alias_and_tunnel_background(self) -> None:
        node_default_port = ComputeNode(
            node_id="my-box",
            host="10.0.0.2",
            user="alice",
            port=22,
            auth_type="ssh_config",
            ssh_config_alias="my-box",
        )
        argv = build_ssh_argv(
            node_default_port,
            remote_cmd="ignored-when-background",
            port_forwards=[(16006, "127.0.0.1", 6006), (18888, "localhost", 8888)],
            background_no_cmd=True,
        )
        assert "-p" not in argv
        assert "-N" in argv
        assert "16006:127.0.0.1:6006" in argv
        assert "18888:localhost:8888" in argv
        assert argv[-1] == "my-box"
        assert "ignored-when-background" not in argv

        node_custom_port = ComputeNode(
            node_id="my-box-2",
            host="10.0.0.3",
            user="alice",
            port=2200,
            auth_type="ssh_config",
            ssh_config_alias="my-box-2",
        )
        argv2 = build_ssh_argv(node_custom_port)
        p_idx = argv2.index("-p")
        assert argv2[p_idx + 1] == "2200"
        assert argv2[-1] == "my-box-2"

    def test_build_ssh_shell_flag_excludes_host_and_remote_cmd(self) -> None:
        node = ComputeNode(
            node_id="autodl-38122",
            host="connect.westb.seetacloud.com",
            user="root",
            port=38122,
            auth_type="key",
        )
        flag = build_ssh_shell_flag(node, control_dir="/tmp/ctl")
        tokens = shlex.split(flag)
        assert tokens[0] == "/usr/bin/ssh"
        assert "-p" in tokens
        assert "38122" in tokens
        assert "ControlPath=/tmp/ctl/%C" in tokens
        assert "root@connect.westb.seetacloud.com" not in tokens
        assert "connect.westb.seetacloud.com" not in flag


# ---------------------------------------------------------------------------
# 2. NodeRegistry tests
# ---------------------------------------------------------------------------


class TestNodeRegistry:
    def test_crud_filtering_and_atomic_persistence(self, tmp_path: Path) -> None:
        reg = NodeRegistry(tmp_path)
        n1 = ComputeNode(
            node_id="autodl-1",
            host="connect.westb.seetacloud.com",
            port=38122,
            provider="autodl",
            role="direct",
            tags=["a100", "train"],
            cost_policy=CostPolicy(hourly_rate=7.5, currency="CNY"),
        )
        n2 = ComputeNode(
            node_id="hpc-login",
            host="slurm.univ.edu",
            user="alice",
            provider="slurm",
            role="slurm_login",
            tags=["slurm", "eval"],
        )

        reg.upsert_node(n1)
        reg.upsert_node(n2)
        assert (tmp_path / "nodes.json").exists()
        # No temporary (.tmp) files left behind; only nodes.json and its flock sentinel .nodes.lock
        assert sorted(p.name for p in tmp_path.iterdir()) == [".nodes.lock", "nodes.json"]

        # Reload in fresh registry instance
        reg2 = NodeRegistry(tmp_path)
        fetched = reg2.get_node("autodl-1")
        assert fetched.host == "connect.westb.seetacloud.com"
        assert fetched.cost_policy.hourly_rate == 7.5

        assert [n.node_id for n in reg2.list_nodes()] == ["autodl-1", "hpc-login"]
        assert [n.node_id for n in reg2.list_nodes(tag="a100")] == ["autodl-1"]
        assert [n.node_id for n in reg2.list_nodes(role="slurm_login")] == ["hpc-login"]
        assert [n.node_id for n in reg2.list_nodes(provider="autodl")] == ["autodl-1"]

        # Update existing node via upsert
        n1_updated = ComputeNode(
            node_id="autodl-1",
            host="connect.westb.seetacloud.com",
            port=39999,
            provider="autodl",
            tags=["h800"],
        )
        reg2.upsert_node(n1_updated)
        assert reg2.get_node("autodl-1").port == 39999

        assert reg2.remove_node("autodl-1") is True
        assert reg2.remove_node("autodl-1") is False
        with pytest.raises(KeyError):
            reg2.get_node("autodl-1")

    def test_import_from_ssh_config_with_filter(self, tmp_path: Path) -> None:
        cfg = tmp_path / "ssh_config"
        cfg.write_text(
            """
            Host *
                Compression yes

            Host dev-gpu
                HostName 10.20.30.40
                User ubuntu
                Port 2222

            Host prod-gpu
                HostName 10.20.30.50
                User root
            """,
            encoding="utf-8",
        )
        reg = NodeRegistry(tmp_path / "data")
        imported = reg.import_from_ssh_config(cfg, filter_aliases=["dev-gpu"])
        assert len(imported) == 1
        assert imported[0].node_id == "dev-gpu"
        assert imported[0].host == "10.20.30.40"
        assert [n.node_id for n in reg.list_nodes()] == ["dev-gpu"]


# ---------------------------------------------------------------------------
# 3. transport tests
# ---------------------------------------------------------------------------


class FakeProcess:
    def __init__(
        self,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        delay: float = 0.0,
        pid: int = 43210,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode: int | None = None
        self._final_returncode = returncode
        self._delay = delay
        self.pid = pid
        self.killed = False
        self.terminated = False
        self.received_stdin: bytes | None = None

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        self.received_stdin = input
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        self.returncode = self._final_returncode
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    async def wait(self) -> int:
        return self.returncode if self.returncode is not None else 0


class TestEnvAndAskpass:
    def test_load_env_secrets_formats(self, tmp_path: Path) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(
            """
            # Comment line
            PLAIN_KEY=alpha123
            export EXPORTED_KEY="bravo#456$xyz"
            SINGLE_QUOTED='charlie$789#raw'
            UNQUOTED_WITH_COMMENT=delta000 # trailing comment
            """,
            encoding="utf-8",
        )
        secrets = load_env_secrets(env_file)
        assert secrets == {
            "PLAIN_KEY": "alpha123",
            "EXPORTED_KEY": "bravo#456$xyz",
            "SINGLE_QUOTED": "charlie$789#raw",
            "UNQUOTED_WITH_COMMENT": "delta000",
        }
        assert load_env_secrets(tmp_path / "nonexistent.env") == {}

    def test_prepare_askpass_env_non_password_node(self, tmp_path: Path) -> None:
        node = ComputeNode(node_id="k1", host="10.0.0.1", auth_type="key")
        env, script = prepare_askpass_env(node, env_path=tmp_path / ".env", base_env={"PATH": "/usr/bin"})
        assert script is None
        assert env == {"PATH": "/usr/bin"}
        assert "OCTOPUS_ASKPASS_SECRET" not in env

    def test_prepare_askpass_env_password_node_zero_disk_secret(self, tmp_path: Path) -> None:
        secret_val = "S3cr3t!With$pecial'Chars%s"
        env_file = tmp_path / ".env"
        env_file.write_text(f"MY_NODE_PASS='{secret_val}'\n", encoding="utf-8")

        node = ComputeNode(
            node_id="p1",
            host="connect.westb.seetacloud.com",
            port=38122,
            auth_type="password_env",
            password_env_var="MY_NODE_PASS",
        )
        merged_env, script_path = prepare_askpass_env(
            node, env_path=env_file, base_env={"PATH": "/bin:/usr/bin"}
        )
        assert script_path is not None
        try:
            assert script_path.exists()
            mode = stat.S_IMODE(script_path.stat().st_mode)
            assert mode == 0o700

            script_content = script_path.read_text(encoding="utf-8")
            assert secret_val not in script_content
            assert "$OCTOPUS_ASKPASS_SECRET" in script_content

            assert merged_env["SSH_ASKPASS"] == str(script_path)
            assert merged_env["SSH_ASKPASS_REQUIRE"] == "force"
            assert merged_env.get("DISPLAY")
            assert merged_env["OCTOPUS_ASKPASS_SECRET"] == secret_val

            # Execute askpass script directly to prove OpenSSH receives exact password
            out = subprocess.check_output([str(script_path)], env=merged_env, text=True)
            assert out == secret_val + "\n"
        finally:
            script_path.unlink(missing_ok=True)

    def test_prepare_askpass_env_falls_back_to_os_environ(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OCTO_OS_ENV_PASS", "env-secret-777")
        node = ComputeNode(
            node_id="p-env",
            host="1.2.3.4",
            auth_type="password_env",
            password_env_var="OCTO_OS_ENV_PASS",
        )
        merged_env, script_path = prepare_askpass_env(node, env_path=tmp_path / "missing.env")
        assert script_path is not None
        try:
            assert merged_env["OCTOPUS_ASKPASS_SECRET"] == "env-secret-777"
        finally:
            script_path.unlink(missing_ok=True)

    def test_prepare_askpass_env_missing_secret_raises_runtime_error(self, tmp_path: Path) -> None:
        node = ComputeNode(
            node_id="p2",
            host="1.2.3.4",
            auth_type="password_env",
            password_env_var="MISSING_OCTOPUS_SECRET_VAR",
        )
        with pytest.raises(RuntimeError) as exc_info:
            prepare_askpass_env(node, env_path=tmp_path / ".env", base_env={})
        assert "MISSING_OCTOPUS_SECRET_VAR" in str(exc_info.value)


class TestSSHTransport:
    def test_run_with_env_stdin_and_askpass_cleanup(self, tmp_path: Path) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text("NODE_SECRET=topsecret99\n", encoding="utf-8")

        captured: dict[str, Any] = {}

        async def fake_runner(*argv: str, **kwargs: Any) -> FakeProcess:
            proc_env = kwargs["env"]
            askpass_path = Path(proc_env["SSH_ASKPASS"])
            captured["argv"] = list(argv)
            captured["askpass_path"] = askpass_path
            captured["askpass_existed_during_run"] = askpass_path.exists()
            proc = FakeProcess(stdout=b"gpu-ok\n", stderr=b"", returncode=0)
            captured["proc"] = proc
            return proc

        transport = SSHTransport(tmp_path / "data", env_path=env_file, subprocess_runner=fake_runner)
        node = ComputeNode(
            node_id="autodl-1",
            host="connect.westb.seetacloud.com",
            port=38122,
            auth_type="password_env",
            password_env_var="NODE_SECRET",
        )

        res = transport.run_sync(
            node,
            "python -c 'import sys; print(sys.stdin.read())'",
            env={"CUDA_VISIBLE_DEVICES": "0,1", "RUN_TAG": "exp a'b"},
            stdin_data="payload-123",
        )

        assert isinstance(res, CommandResult)
        assert res.node_id == "autodl-1"
        assert res.exit_code == 0
        assert res.stdout == "gpu-ok\n"
        assert res.timed_out is False
        assert captured["proc"].received_stdin == b"payload-123"
        assert captured["askpass_existed_during_run"] is True
        # Ephemeral askpass script MUST be unlinked in finally
        assert captured["askpass_path"].exists() is False

        remote_cmd = captured["argv"][-1]
        assert "CUDA_VISIBLE_DEVICES=0,1" in remote_cmd or "CUDA_VISIBLE_DEVICES='0,1'" in remote_cmd
        assert shlex.quote("exp a'b") in remote_cmd
        assert f"ControlPath={tmp_path / 'data' / 'ctl'}/%C" in captured["argv"]

    def test_run_timeout_kills_process_and_unlinks_askpass(self, tmp_path: Path) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text("NODE_SECRET=pw123\n", encoding="utf-8")
        captured: dict[str, Any] = {}

        async def slow_runner(*argv: str, **kwargs: Any) -> FakeProcess:
            captured["askpass_path"] = Path(kwargs["env"]["SSH_ASKPASS"])
            proc = FakeProcess(delay=2.0)
            captured["proc"] = proc
            return proc

        transport = SSHTransport(tmp_path / "data", env_path=env_file, subprocess_runner=slow_runner)
        node = ComputeNode(
            node_id="slow-node",
            host="1.2.3.4",
            auth_type="password_env",
            password_env_var="NODE_SECRET",
        )

        res = asyncio.run(transport.run(node, "sleep 10", timeout=0.05))
        assert res.exit_code == 124
        assert res.timed_out is True
        assert captured["proc"].killed is True
        assert captured["askpass_path"].exists() is False

    def test_run_parallel_preserves_order_bounds_concurrency_and_maps_dict(
        self, tmp_path: Path
    ) -> None:
        active = 0
        peak_active = 0

        async def parallel_runner(*argv: str, **kwargs: Any) -> FakeProcess:
            nonlocal active, peak_active
            active += 1
            peak_active = max(peak_active, active)
            target = argv[-2]
            cmd = argv[-1]
            # Earlier nodes sleep slightly longer to test order preservation
            delay = 0.04 if "10.0.0.1" in target else 0.01
            try:
                await asyncio.sleep(delay)
                return FakeProcess(stdout=f"{target}:{cmd}".encode("utf-8"), returncode=0)
            finally:
                active -= 1

        transport = SSHTransport(tmp_path / "data", subprocess_runner=parallel_runner)
        nodes = [
            ComputeNode(node_id=f"n{i}", host=f"10.0.0.{i}", user="root")
            for i in range(1, 6)
        ]

        # 1) Uniform string command with max_concurrency=2
        results = asyncio.run(
            transport.run_parallel(nodes, "uptime", max_concurrency=2)
        )
        assert [r.node_id for r in results] == ["n1", "n2", "n3", "n4", "n5"]
        assert [r.stdout for r in results] == [
            f"root@10.0.0.{i}:uptime" for i in range(1, 6)
        ]
        assert peak_active <= 2

        # 2) Per-node command dictionary
        cmd_map = {f"n{i}": f"echo shard-{i}" for i in range(1, 6)}
        results_dict = asyncio.run(
            transport.run_parallel(nodes, cmd_map, max_concurrency=3)
        )
        assert [r.stdout for r in results_dict] == [
            f"root@10.0.0.{i}:echo shard-{i}" for i in range(1, 6)
        ]

    def test_tunnel_lifecycle_and_persistence(self, tmp_path: Path) -> None:
        spawned: list[ tuple[list[str], FakeProcess] ] = []

        async def tunnel_runner(*argv: str, **kwargs: Any) -> FakeProcess:
            proc = FakeProcess(pid=55100 + len(spawned))
            spawned.append((list(argv), proc))
            return proc

        data_dir = tmp_path / "data"
        transport = SSHTransport(data_dir, subprocess_runner=tunnel_runner)
        node = ComputeNode(node_id="gpu-tb", host="10.0.0.99", user="ubuntu", port=2222)

        tun = transport.start_tunnel(node, local_port=16006, remote_port=6006)
        assert tun["node_id"] == "gpu-tb"
        assert tun["local_port"] == 16006
        assert tun["remote_port"] == 6006
        assert tun["remote_host"] == "127.0.0.1"
        assert tun["pid"] == 55100
        assert (data_dir / "tunnels.json").exists()

        argv, proc = spawned[0]
        assert "-N" in argv
        assert "16006:127.0.0.1:6006" in argv

        # Verify persisted across transport instances
        transport2 = SSHTransport(data_dir, subprocess_runner=tunnel_runner)
        listed = transport2.list_tunnels()
        assert len(listed) == 1
        assert listed[0]["tunnel_id"] == tun["tunnel_id"]

        # Stop tunnel
        assert transport.stop_tunnel(tun["tunnel_id"]) is True
        assert proc.terminated or proc.killed
        assert transport.list_tunnels() == []
        assert transport.stop_tunnel(tun["tunnel_id"]) is False

    def test_run_sync_inside_running_event_loop(self, tmp_path: Path) -> None:
        async def quick_runner(*argv: str, **kwargs: Any) -> FakeProcess:
            return FakeProcess(stdout=b"inside-loop\n", returncode=0)

        transport = SSHTransport(tmp_path / "data", subprocess_runner=quick_runner)
        node = ComputeNode(node_id="loop-node", host="10.0.0.12")

        async def _call_from_async() -> CommandResult:
            return transport.run_sync(node, "echo ok")

        res = asyncio.run(_call_from_async())
        assert res.exit_code == 0
        assert res.stdout == "inside-loop\n"
