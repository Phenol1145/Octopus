"""CompShare runtime boundary. All data and CLI calls are local fakes."""
import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest

from octopus import compshare as cs
from octopus.jobs import JobManager
from octopus.models import (
    CommandResult, ComputeNode, GpuTelemetry, NodeTelemetry, compshare_instance_id,
)
from octopus.providers import ProviderRegistry
from octopus.registry import NodeRegistry
from octopus.ssh_parser import build_ssh_argv
from octopus.sync import _build_ssh_base_argv, build_rsync_argv, sync_files
from octopus.telemetry import evaluate_idle_lifecycle
from octopus.transport import SSHTransport

run = asyncio.run


@pytest.fixture
def node(tmp_path):
    return ProviderRegistry(tmp_path).apply_provider_defaults(ComputeNode("gpu", "cpod-abc123"))


def test_provider_identity(tmp_path, node):
    assert node.provider == "compshare" and node.auth_type == "compshare_cli"
    assert compshare_instance_id(node) == node.ssh_config_alias == "cpod-abc123"
    assert node.workdir == "/workspace" and not node.lifecycle.shutdown_command
    assert node.cost_policy.currency == "CNY" and node.cost_policy.billing_mode == "per_instance"
    registry = NodeRegistry(tmp_path)
    registry.upsert_node(node)
    for other in [replace(node, host="uhost-other", ssh_config_alias="uhost-other"),
                  replace(node, proxy_jump="other"), ComputeNode(node.node_id, "example.com")]:
        with pytest.raises(ValueError):
            registry.upsert_node(other)
    assert registry.get_node(node.node_id).host == node.host


def test_never_fall_back_to_native_ssh(tmp_path, node):
    transport = SSHTransport(tmp_path)
    for other in (node, ComputeNode("raw", node.host), replace(node, auth_type="key")):
        with pytest.raises(ValueError):
            build_ssh_argv(other)
        with pytest.raises(ValueError):
            build_rsync_argv(other, "a", "/workspace/a")
        with pytest.raises(ValueError):
            transport.start_tunnel(other, 1000, 1000)


def test_remote_exit_is_distinct_from_cli_timeout(tmp_path, node, monkeypatch):
    ssh = AsyncMock(side_effect=[(124, "x", "y"), cs.CompShareTimeout("sensitive"),
                                 cs.CompShareError("sensitive")])
    monkeypatch.setattr(cs, "ssh", ssh)
    transport = SSHTransport(tmp_path)
    result = run(transport.run(node, "false", timeout=17, env={"LABEL": "a b"}))
    assert (result.exit_code, result.stdout, result.stderr, result.timed_out) == (124, "x", "y", False)
    assert result.command == "compshare ssh"
    ssh.assert_awaited_once_with(node.host, "export LABEL='a b'; false", timeout=17)
    timeout = run(transport.run(node, "true"))
    failure = run(transport.run(node, "true"))
    assert timeout.timed_out and timeout.exit_code == 124
    assert not failure.timed_out and failure.exit_code != 0
    assert "sensitive" not in repr([timeout, failure])
    for kwargs in ({"stdin_data": "x"}, {"env": {"UCLOUD_PRIVATE_KEY": "x"}}, {"timeout": 0}):
        with pytest.raises(ValueError):
            run(transport.run(node, "true", **kwargs))
    with pytest.raises(ValueError):
        run(transport.run(replace(node, ssh_config_alias="cpod-other"), "true"))
    assert ssh.await_count == 3


def test_copy_one_explicit_file(tmp_path, node, monkeypatch):
    src = tmp_path / "archive.tgz"
    src.write_text("sample")
    remote = "/workspace/archive.tgz"
    copy = AsyncMock()
    monkeypatch.setattr(cs, "copy", copy)
    assert run(sync_files(node, str(src), remote, dry_run=True))["ok"]
    copy.assert_not_awaited()
    assert run(sync_files(node, str(src), remote))["method"] == "compshare_cli"
    copy.assert_awaited_once_with(node.host, src, remote, upload=True, timeout=300)
    for path in ("/tmp/a", "/workspace", "/workspace/../a", "/workspace/*.tgz", "/workspace/.ssh/id_rsa"):
        with pytest.raises(ValueError):
            run(sync_files(node, str(src), path))
    for opts in ({"direction": "pull"}, {"delete": True}, {"excludes": ["x"]}):
        with pytest.raises(ValueError):
            run(sync_files(node, str(src), remote, **opts))
    secret = tmp_path / ".env"
    secret.write_text("fake")
    for path in (tmp_path, secret):
        with pytest.raises(ValueError):
            run(sync_files(node, str(path), remote))
    assert copy.await_count == 1

    def download(instance, local, path, upload, timeout):
        assert instance == node.host and not upload and path == remote
        local.write_text("content")

    dst = tmp_path / "output.tgz"
    copy.side_effect = download
    assert run(sync_files(node, str(dst), remote, direction="pull"))["ok"]
    assert dst.read_text() == "content"
    copy.side_effect = cs.CompShareError("sensitive")
    failed = run(sync_files(node, str(src), remote))
    assert not failed["ok"] and "sensitive" not in repr(failed)
    assert copy.await_count == 3


def test_idle_never_powers_off(node):
    node.lifecycle.auto_shutdown_on_idle = True
    node.lifecycle.local_release_hook = "unsafe"
    node.lifecycle.idle_timeout_minutes = 1
    telemetry = NodeTelemetry(node.node_id, True, gpus=[GpuTelemetry(0, "fake")])
    result = evaluate_idle_lifecycle(node, telemetry, idle_since_ts=1, now_ts=9999)
    assert not result["should_shutdown"] and not result["local_release_hook"]


def test_unconfirmed_jobs_are_not_retried_or_marked_stopped(tmp_path, node):
    jobs = JobManager(tmp_path)
    ok = CommandResult(node.node_id, "", 0, "", "", 0)
    failure = replace(ok, exit_code=1, stderr="sensitive")
    runner = AsyncMock(return_value=failure)
    with pytest.raises(ValueError):
        run(jobs.launch_job(node, runner, "train", auto_shutdown=True))
    runner.assert_not_awaited()
    with pytest.raises(RuntimeError) as error:
        run(jobs.launch_job(node, runner, "train"))
    assert "sensitive" not in str(error.value) and runner.await_count == 1
    runner.return_value = replace(ok, stdout="BACKEND=nohup\nPID=123\n")
    job = run(jobs.launch_job(node, runner, "train"))
    assert "nohup setsid" in runner.await_args.args[1]
    assert job.pid == 123 and job.status == "running"
    for other in (ComputeNode(node.node_id, "example.com"),
                  replace(node, host="cpod-new", ssh_config_alias="cpod-new")):
        with pytest.raises(ValueError):
            run(jobs.stop_job(job.job_id, other, runner))
    assert runner.await_count == 2
    for outputs in ([failure], [ok, replace(ok, stdout="EXIT_CODE=\nALIVE=1\n")], [ok, ok]):
        runner.side_effect = outputs
        with pytest.raises(RuntimeError):
            run(jobs.stop_job(job.job_id, node, runner))
        assert jobs.get_job(job.job_id).status != "stopped"
    runner.side_effect = [ok, replace(ok, stdout="EXIT_CODE=\nALIVE=0\n")]
    assert run(jobs.stop_job(job.job_id, node, runner)).status == "stopped"
    stop_cmd = runner.await_args_list[-2].args[1]
    assert "/proc/$_pid/cmdline" in stop_cmd and 'kill -TERM -- "-$_pid"' in stop_cmd


def test_windows_openssh_no_control_socket():
    node = ComputeNode("test", "example.com")
    with (patch("octopus.ssh_parser.os.name", "nt"),
          patch("octopus.ssh_parser.os.path.isfile", return_value=False),
          patch("octopus.ssh_parser.shutil.which", return_value="system-ssh.exe")):
        commands = [fn(node, control_dir="ctl") for fn in (build_ssh_argv, _build_ssh_base_argv)]
    for argv in commands:
        assert argv[0] == "system-ssh.exe"
        assert not any("Control" in arg for arg in argv)


@pytest.mark.parametrize("used, util", [("[N/A]", "0"), ("0", "N/A"), ("", "0"), ("0", "[Not Supported]"),
                                       ("unknown", "0"), ("0", "nan"), ("0", "-3")])
def test_unknown_gpu_metrics_are_not_idle(node, used, util):
    from octopus.telemetry import parse_probe_output, pick_idle_gpus

    tel = parse_probe_output(node.node_id, f"===NVIDIA_GPU===\n0, L4, GPU-1, {used}, 24000, {util}, 0, 33, 15, 72")
    gpu = tel.gpus[0]
    assert not gpu.is_idle() and not GpuTelemetry.from_dict(gpu.to_dict()).is_idle()
    assert pick_idle_gpus(tel) == []
    assert not evaluate_idle_lifecycle(node, tel)["is_idle"]


def test_unacknowledged_launch_and_log_failure(tmp_path, node):
    jobs = JobManager(tmp_path)
    ok = CommandResult(node.node_id, "", 0, "", "", 0)

    async def interrupted(target, command):
        [pending] = JobManager(tmp_path).list_jobs(node_id=target.node_id)
        assert pending.status == "unknown" and pending.job_id in command
        assert pending.provider_instance_id == target.host
        raise TimeoutError("sensitive")

    with pytest.raises(RuntimeError) as error:
        run(jobs.launch_job(node, interrupted, "train"))
    [pending] = JobManager(tmp_path).list_jobs(node_id=node.node_id)
    assert pending.status == "unknown" and pending.job_id in str(error.value)
    assert "sensitive" not in str(error.value)
    runner = AsyncMock(return_value=replace(ok, stdout="EXIT_CODE=\nALIVE=0\n"))
    assert run(jobs.refresh_job(pending.job_id, node, runner)).status == "unknown"
    runner.return_value = replace(ok, stdout="PID=433\nEXIT_CODE=\nALIVE=1\n")
    recovered = run(jobs.refresh_job(pending.job_id, node, runner))
    assert recovered.status == "running" and recovered.pid == 433
    for res in (replace(ok, timed_out=True), replace(ok, exit_code=1, stderr="sensitive")):
        runner.return_value = res
        with pytest.raises(RuntimeError, match="logs") as error:
            run(jobs.tail_logs(pending.job_id, node, runner))
        assert "sensitive" not in str(error.value) and "|| true" not in runner.await_args.args[1]
    runner.return_value = ok
    assert run(jobs.tail_logs(pending.job_id, node, runner)) == ""
