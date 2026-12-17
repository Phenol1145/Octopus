"""MCP side-pane monitoring and task submission without a network connection."""
import asyncio
import json
import time

import pytest

from octopus.models import CommandResult, ComputeNode, CostPolicy, RemoteJob
from octopus.server import create_octopus_server


class MonitorRunner:
    def __init__(self):
        self.calls = []
        self.active = self.peak = 0
        self.samples = {}
        self.log_failure = False

    async def run(self, node, command, timeout=60, **kwargs):
        self.calls.append((node.node_id, command, timeout))
        self.active += 1
        self.peak = max(self.active, self.peak)
        try:
            await asyncio.sleep(0.002)
            if command.startswith("tail "):
                return CommandResult(node.node_id, command, int(self.log_failure), "line 80\n", "private detail", 0)
            if "BACKEND=" in command:
                return CommandResult(node.node_id, command, 0, "BACKEND=nohup\nPID=42", "", 0)
            assert "ALIVE=" in command
            code, output = self.samples.get(node.node_id, (0, "ALIVE=1\nEXIT_CODE=\n"))
            if code is None:
                raise OSError("temporary disconnect")
            return CommandResult(node.node_id, command, code, output, "", 0, timed_out=code == 124)
        finally:
            self.active -= 1


def make_server(tmp_path, states):
    jobs = [RemoteJob(f"job-{idx}", str(idx), "test", "train", status=state)
            for idx, state in enumerate(states)]
    (tmp_path / "jobs.json").write_text(json.dumps({"jobs": [job.to_dict() for job in jobs]}))
    mcp, ctx = create_octopus_server(tmp_path, tmp_path / "env", runner=MonitorRunner(), start_bridge=False)
    for idx in range(max(1, len(jobs))):
        ctx.registry.upsert_node(ComputeNode(
            node_id=str(idx), host="test.invalid", cost_policy=CostPolicy(hourly_rate=4.0)
        ))
    return mcp, ctx


def test_monitor_refreshes_only_live_jobs_and_selected_logs(tmp_path):
    mcp, ctx = make_server(tmp_path, ["running", "unknown", "succeeded", "failed", "stopped"])
    ctx.runner.samples["0"] = (0, "EXIT_CODE=0\nFINISHED_AT=2345\nALIVE=0")
    started = time.time()
    result = asyncio.run(mcp.call_tool("octopus_app_monitor", {"log_job_id": "job-0"}))
    data = result.structuredContent
    assert started <= data["checked_at"] <= time.time()
    assert data["unavailable_job_ids"] == []
    assert data["log_job_id"] == "job-0" and data["log_output"] == "line 80\n"
    assert [j["status"] for j in data["jobs"]] == ["succeeded", "running", "succeeded", "failed", "stopped"]
    assert data["jobs"][0]["finished_at"] == 2345
    assert sorted(n for n, _, _ in ctx.runner.calls) == ["0", "0", "1"]
    assert any(cmd.startswith("tail -n 80 ") for _, cmd, _ in ctx.runner.calls)
    ctx.runner.calls.clear()
    result = asyncio.run(mcp.call_tool("octopus_app_monitor", {}))
    assert [node for node, _, _ in ctx.runner.calls] == ["1"]
    assert set(result.structuredContent) == {"jobs", "checked_at", "unavailable_job_ids"}


def test_monitor_recovers_from_unavailable_and_partial_ssh_results(tmp_path):
    mcp, ctx = make_server(tmp_path, ["running"] * 12)
    ctx.runner.samples = {
        "0": (255, "ALIVE=0\nEXIT_CODE=0"),
        "1": (0, ""),
        "2": (0, "ALIVE=0"),
        "3": (124, "ALIVE=0\nEXIT_CODE="),
        "4": (None, ""),
        "5": (0, "ALIVE=0\nEXIT_CODE=broken"),
        "6": (0, "ALIVE=0\nEXIT_CODE=3"),
    }
    ctx.registry.remove_node("7")
    ctx.runner.log_failure = True
    result = asyncio.run(mcp.call_tool("octopus_app_monitor", {"log_job_id": "job-6"}))
    data = result.structuredContent
    assert sorted(data["unavailable_job_ids"]) == [f"job-{idx}" for idx in (0, 1, 2, 3, 4, 5, 7)]
    assert all(j["status"] in ("unknown", "running") for j in data["jobs"] if j["job_id"] in data["unavailable_job_ids"])
    assert data["jobs"][6]["status"] == "failed"
    assert data["log_error"] and "private detail" not in data["log_error"] and "log_output" not in data
    assert 1 < ctx.runner.peak <= 8
    assert all(0 < timeout <= 10 for _, _, timeout in ctx.runner.calls)
    ctx.runner.samples.clear()
    result = asyncio.run(mcp.call_tool("octopus_app_monitor", {"log_job_id": "missing"}))
    assert result.structuredContent["unavailable_job_ids"] == ["job-7"]
    assert result.structuredContent["log_error"]


@pytest.mark.parametrize("billing", [True, False])
def test_app_launch_job_tracks_detached_job_and_optional_billing(tmp_path, billing):
    mcp, ctx = make_server(tmp_path, [])
    args = dict(node_id="0", command="python train.py", name="run", project="suite",
                gpu_indices=[0, 2], workdir="~/train", start_billing=billing)
    result = asyncio.run(mcp.call_tool("octopus_app_launch_job", args))
    data = result.structuredContent
    job, = data["jobs"]
    assert data["launched_job_id"] == job["job_id"]
    assert job["backend"] == "nohup" and job["status"] == "running"
    assert all(job[k] == args[k] for k in args if k != "start_billing")
    assert data["cost"]["active_session_count"] == int(billing)
    assert len(ctx.runner.calls) == 1
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    for name in ("octopus_app_monitor", "octopus_app_launch_job"):
        assert tools[name].meta["ui"]["visibility"] == ["app"]


@pytest.mark.parametrize("changes", [
    {"command": "  "}, {"node_id": "slurm"}, {"gpu_indices": [-1]}, {"gpu_indices": [1, 1]},
])
def test_app_launch_job_rejects_invalid_requests_before_ssh(tmp_path, changes):
    mcp, ctx = make_server(tmp_path, [])
    ctx.registry.upsert_node(ComputeNode(node_id="slurm", host="test.invalid", role="slurm_login"))
    result = asyncio.run(mcp.call_tool("octopus_app_launch_job", {"node_id": "0", "command": "train", **changes}))
    assert result.isError
    assert not ctx.runner.calls and not ctx.jobs.list_jobs() and not ctx.ledger.list_sessions()


def test_app_boot_snapshot_skips_ssh(tmp_path):
    mcp, ctx = make_server(tmp_path, ["running"])
    result = asyncio.run(mcp.call_tool("octopus_app_refresh", {"probe": False, "refresh_jobs": False}))
    assert result.structuredContent["jobs"][0]["status"] == "running"
    assert not ctx.runner.calls


def test_job_finishing_during_pid_probe_keeps_its_exit_code(tmp_path):
    """Terminal jobs stop polling. A final exit code must beat a racing dead PID."""
    import subprocess

    _, ctx = make_server(tmp_path, ["running"])
    remote = tmp_path / ".octopus/jobs/job-0"
    remote.mkdir(parents=True)
    (remote / "pid").write_text("1234")

    async def local_runner(node, command):
        # Simulate the wrapper publishing its exit code during the liveness check.
        shim = """
tmux() { return 1; }
kill() { echo 0 > "$HOME/.octopus/jobs/job-0/exit_code"; return 1; }
"""
        proc = subprocess.run(["/bin/bash", "-c", shim + command], text=True, capture_output=True,
                              env={"HOME": str(tmp_path), "PATH": "/bin:/usr/bin"})
        return CommandResult(node.node_id, command, proc.returncode, proc.stdout, proc.stderr, 0)

    job = asyncio.run(ctx.jobs.refresh_job("job-0", ctx.registry.get_node("0"), local_runner))
    assert job.status == "succeeded" and job.exit_code == 0


def test_stop_failure_cannot_turn_a_running_job_into_a_terminal_record(tmp_path):
    _, ctx = make_server(tmp_path, ["running"])

    async def disconnected(node, command):
        return CommandResult(node.node_id, command, 124, "", "disconnect", 15, timed_out=True)

    with pytest.raises(RuntimeError):
        asyncio.run(ctx.jobs.stop_job("job-0", ctx.registry.get_node("0"), disconnected))
    assert ctx.jobs.get_job("job-0").status in ("running", "unknown")
    assert ctx.jobs.get_job("job-0").finished_at is None


def test_completed_job_never_receives_an_outdated_stop_request(tmp_path):
    _, ctx = make_server(tmp_path, ["succeeded"])
    called = []

    async def stop(node, command):
        called.append(command)
        return CommandResult(node.node_id, command, 0, "", "", 0)

    job = asyncio.run(ctx.jobs.stop_job("job-0", ctx.registry.get_node("0"), stop))
    assert not called
    assert job.status == "succeeded"
