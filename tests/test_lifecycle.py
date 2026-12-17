"""Exercise shutdown and idle monitoring through the MCP entry points, with no real SSH."""
import asyncio
import time

import pytest

from octopus.models import CommandResult, ComputeNode, CostPolicy, LifecyclePolicy
from octopus.server import create_octopus_server

IDLE = """===HOSTNAME===
box
===NVIDIA_GPU===
0, A100, GPU-abc, 20, 81920, 0, 0, 32, 58, 400
===NVIDIA_PROCS===
"""


class Runner:
    sample = IDLE
    exit_code = 0
    attempts = 0
    probes = 0

    async def run(self, node, command, **kwargs):
        if "===NVIDIA_GPU===" in command:
            self.probes += 1
            return CommandResult(node.node_id, command, 0, self.sample, "", 0.01)
        if "BACKEND=" in command:
            return CommandResult(node.node_id, command, 0, "BACKEND=nohup\nPID=42", "", 0.01)
        if "ALIVE=" in command:
            return CommandResult(node.node_id, command, 0, "ALIVE=1\nEXIT_CODE=", "", 0.01)
        assert "simulate-off" in command
        self.attempts += 1
        await asyncio.sleep(0)
        if self.exit_code is None:
            raise OSError("simulated disconnect")
        return CommandResult(node.node_id, command, self.exit_code, "", "", 0.01,
                             timed_out=self.exit_code == 124)


@pytest.fixture
def fleet(tmp_path):
    mcp, ctx = create_octopus_server(tmp_path, tmp_path / ".env", runner=Runner(), start_bridge=False)
    node = ComputeNode(
        node_id="one", host="one.invalid",
        cost_policy=CostPolicy(hourly_rate=3, stopped_storage_hourly_rate=0.1),
        lifecycle=LifecyclePolicy(shutdown_command="simulate-off", auto_shutdown_on_idle=True,
                                  idle_timeout_minutes=1),
    )
    ctx.registry.upsert_node(node)
    ctx.ledger.start_session(node)
    return mcp, ctx, node


async def call(mcp, tool, **args):
    result = await mcp.call_tool("octopus_" + tool, args)
    return result[1] if isinstance(result, tuple) else result.structuredContent


def open_states(ctx):
    return [s.state for s in ctx.ledger.list_sessions(active_only=True)]


@pytest.mark.parametrize("code", [1, 124, None])
def test_unconfirmed_shutdown_keeps_compute_billing(fleet, code):
    mcp, ctx, _ = fleet
    ctx.runner.exit_code = code
    result = asyncio.run(call(mcp, "shutdown_node", node_id="one", keep_storage_billing=True))
    assert not result["ok"]
    assert result["billing_updates"] == []
    assert result["error"]
    assert open_states(ctx) == ["active"]


def test_failed_shutdown_is_an_app_error(fleet):
    mcp, ctx, _ = fleet
    ctx.runner.exit_code = 124
    result = asyncio.run(mcp.call_tool("octopus_app_shutdown_node", {"node_id": "one"}))
    assert result.isError
    assert result.structuredContent["cost"]["active_session_count"] == 1
    assert open_states(ctx) == ["active"]


def test_no_shutdown_action_does_not_imply_release(fleet):
    mcp, ctx, _ = fleet
    result = asyncio.run(call(mcp, "shutdown_node", node_id="one", execute_remote_shutdown=False))
    assert not result["ok"]
    assert open_states(ctx) == ["active"]


def test_failed_hook_cannot_stop_billing(fleet):
    mcp, ctx, node = fleet
    node.lifecycle.local_release_hook = "exit 7"
    ctx.registry.upsert_node(node)
    result = asyncio.run(call(mcp, "shutdown_node", node_id="one"))
    assert not result["ok"]
    assert result["local_release_hook"]["exit_code"] == 7
    assert open_states(ctx) == ["active"]


@pytest.mark.parametrize("storage", [True, False])
def test_success_updates_ledger_once(fleet, storage):
    mcp, ctx, _ = fleet
    async def request():
        return await call(mcp, "shutdown_node", node_id="one", keep_storage_billing=storage)
    async def scenario():
        return await asyncio.gather(request(), request())
    results = asyncio.run(scenario())
    assert ctx.runner.attempts == 1
    assert sum(r["ok"] for r in results) == 1
    assert open_states(ctx) == (["stopped_storage"] if storage else [])


@pytest.mark.parametrize("code", [0, 124])
def test_idle_timeout_requires_fresh_sample_and_fires_once(fleet, monkeypatch, code):
    mcp, ctx, _ = fleet
    ctx.runner.exit_code = code
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    asyncio.run(call(mcp, "dashboard", probe=True))
    now += 61
    asyncio.run(call(mcp, "dashboard"))
    assert ctx.runner.attempts == 0
    response = asyncio.run(call(mcp, "app_probe_node", node_id="one"))
    assert ctx.runner.attempts == 1
    assert response["idle_alerts"][0]["shutdown"]["ok"] is (code == 0)
    asyncio.run(call(mcp, "app_refresh", probe=True))
    asyncio.run(call(mcp, "probe_gpus"))
    assert ctx.runner.attempts == 1
    assert open_states(ctx) == (["active"] if code else ["stopped_storage"])


@pytest.mark.parametrize("interruption", [
    "===NVIDIA_GPU===\n===NVIDIA_PROCS===\n",
    IDLE.replace(", 20,", ", [N/A],"),
    IDLE.replace("===NVIDIA_PROCS===", ""),
    IDLE + "process query failed\n",
    IDLE + "GPU-abc, 30, python, 400\n",
    IDLE.replace("GPU-abc", "GPU-xyz"),
])
def test_missing_busy_or_changed_gpu_restarts_idle_window(fleet, monkeypatch, interruption):
    mcp, ctx, _ = fleet
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    for sample in (IDLE, interruption, IDLE):
        ctx.runner.sample = sample
        asyncio.run(call(mcp, "probe_gpus"))
        now += 61
    assert ctx.runner.attempts == 0
    assert open_states(ctx) == ["active"]


@pytest.mark.parametrize("condition", ["disabled", "slurm", "running", "gap", "invalid_timeout"])
def test_protected_nodes_do_not_auto_shutdown(fleet, monkeypatch, condition):
    mcp, ctx, node = fleet
    if condition == "disabled":
        node.lifecycle.auto_shutdown_on_idle = False
    if condition == "slurm":
        node.role = "slurm_login"
    if condition == "invalid_timeout":
        node.lifecycle.idle_timeout_minutes = 0
    ctx.registry.upsert_node(node)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    asyncio.run(call(mcp, "probe_gpus"))
    if condition == "running":
        asyncio.run(call(mcp, "launch_job", node_id="one", command="echo simulated"))
    now += 3600 if condition == "gap" else 61
    asyncio.run(call(mcp, "probe_gpus"))
    assert ctx.runner.attempts == 0
    assert open_states(ctx) == ["active"]


def test_lifespan_polls_only_opted_in_nodes_and_stops_on_exit(fleet):
    mcp, ctx, _ = fleet
    ctx.registry.upsert_node(ComputeNode(node_id="off", host="off.invalid"))
    async def scenario():
        async with mcp._mcp_server.lifespan(mcp._mcp_server):
            for _ in range(50):
                if ctx.runner.probes:
                    break
                await asyncio.sleep(0.01)
            assert ctx.runner.probes == 1
            assert set(ctx.latest_telemetry) == {"one"}
        assert not [t for t in asyncio.all_tasks() if t.get_name() == "octopus-idle-monitor"]
    asyncio.run(scenario())


def test_automatic_local_hook_cannot_bypass_remote_job_guard(fleet, monkeypatch, tmp_path):
    mcp, ctx, node = fleet
    node.lifecycle.shutdown_command = ""
    marker = tmp_path / "released"
    node.lifecycle.local_release_hook = f"touch '{marker}'"
    ctx.registry.upsert_node(node)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    asyncio.run(call(mcp, "probe_gpus"))
    now += 61
    asyncio.run(call(mcp, "probe_gpus"))
    assert not marker.exists()
    assert open_states(ctx) == ["active"]


def test_active_sync_and_its_completion_restart_idle_timer(fleet, monkeypatch):
    mcp, ctx, _ = fleet
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)

    async def sync(**kwargs):
        nonlocal now
        now += 61
        await call(mcp, "probe_gpus")
        return {"ok": True}

    monkeypatch.setattr("octopus.server.sync_files", sync)
    asyncio.run(call(mcp, "probe_gpus"))
    asyncio.run(call(mcp, "sync", node_id="one", local_path=".", remote_path="data"))
    now += 61
    asyncio.run(call(mcp, "probe_gpus"))
    assert ctx.runner.attempts == 0
    assert open_states(ctx) == ["active"]
    now += 61
    asyncio.run(call(mcp, "probe_gpus"))
    assert ctx.runner.attempts == 1


def test_shutdown_cannot_close_a_new_session_started_during_ssh(fleet, monkeypatch):
    mcp, ctx, node = fleet
    original = ctx.runner.run

    async def run(*args, **kwargs):
        ctx.ledger.start_session(node, project="later")
        return await original(*args, **kwargs)

    monkeypatch.setattr(ctx.runner, "run", run)
    asyncio.run(call(mcp, "shutdown_node", node_id="one"))
    assert [s.project for s in ctx.ledger.list_sessions(active_only=True)] == ["later"]
