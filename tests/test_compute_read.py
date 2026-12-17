"""Model-facing reads and management lookups use only the aliases shown to ChatGPT."""
import asyncio
import json

import pytest
from mcp.server.fastmcp import FastMCP

from octopus.compute_read import register_compute_reads, resolve_job, resolve_node
from octopus.models import BillingSession, CommandResult, ComputeNode, CostPolicy, RemoteJob
from octopus.monitor_snapshot import MonitorSnapshot


class Runner:
    def __init__(self):
        self.calls = []

    async def run(self, node, command, timeout):
        assert timeout <= 5
        self.calls.append((node.node_id, command))
        if node.node_id == "private-b":
            raise OSError("private-error")
        if command.startswith("nvidia-smi "):
            output = ("2, GPU-private-2, NVIDIA A100-80GB, 92, 2048, 81920\n"
                      "0, GPU-private-0, private-device, N/A, N/A, 81920\n")
        else:
            assert "ALIVE=" in command
            output = "ALIVE=0\nEXIT_CODE=0\nFINISHED_AT=900"
        return CommandResult(node.node_id, command, 0, output, "private-error", 0)


@pytest.fixture
def live(tmp_path):
    nodes = [
        ComputeNode("private-a", "private-host", provider="runpod", user="private-user", tags=["private-tag", "A100"],
                    cost_policy=CostPolicy(hourly_rate=3, billing_mode="per_gpu")),
        ComputeNode("private-b", "private-second", provider="private-id", password_env_var="private-secret"),
        ComputeNode("private-cluster", "private-login", role="slurm_login"),
    ]
    jobs = [RemoteJob("job-" + n.node_id, n.node_id, "private-name", "private-command",
                      started_at=100, gpu_indices=[2], auto_shutdown=True) for n in nodes]
    bills = [
        BillingSession("private-1", "private-a", hourly_rate=3, gpu_count=2, billing_mode="per_gpu",
                       started_at=3600, project="private-project"),
        BillingSession("private-2", "private-b", hourly_rate=2, currency="USD",
                       started_at=3600, ended_at=5400, state="closed"),
        BillingSession("private-3", "private-cluster", hourly_rate=99, started_at=3600),
    ]
    for path, items in (("nodes", nodes), ("jobs", jobs), ("cost_ledger", bills)):
        (tmp_path / f"{path}.json").write_text(json.dumps([v.to_dict() for v in items]))

    mcp = FastMCP("reads")
    source = MonitorSnapshot(tmp_path, runner=Runner())
    register_compute_reads(mcp, source)

    def call(tool, **args):
        response = asyncio.run(mcp.call_tool("octopus_" + tool, args))
        assert "private" not in response.model_dump_json()
        return response

    return source, mcp, call


def test_read_annotations_and_alias_resolvers(live):
    source, mcp, call = live
    tools = asyncio.run(mcp.list_tools())
    assert {tool.name for tool in tools} == {
        "octopus_list_nodes", "octopus_probe_gpus", "octopus_job_status", "octopus_cost_summary"
    }
    for tool in tools:
        assert tool.annotations.readOnlyHint and not tool.annotations.destructiveHint
        assert tool.annotations.idempotentHint
        assert set(tool.inputSchema["properties"]) <= {"node_id"}
    data = call("list_nodes").structuredContent
    assert len(data["nodes"]) == 2
    node_id = source._alias("node", "private-a")
    selected = next(n for n in data["nodes"] if n["node_id"] == node_id)
    assert selected["provider"] == "runpod" and selected["gpu_tags"] == ["A100"]
    assert sorted(n["provider"] for n in data["nodes"]) == ["custom", "runpod"]
    assert selected["hourly_rate"] == 3 and selected["billing_mode"] == "per_gpu"
    assert resolve_node(source, node_id).node_id == "private-a"
    alias = source._alias("job", "job-private-a")
    assert resolve_job(source, alias).job_id == "job-private-a"
    for raw in ("private-a", "", source._alias("node", "private-cluster")):
        with pytest.raises(ValueError):
            resolve_node(source, raw)
        assert call("probe_gpus", node_id=raw).isError
    for raw in ("job-private-a", "", source._alias("job", "job-private-cluster")):
        with pytest.raises(ValueError):
            resolve_job(source, raw)
    assert source.runner.calls == []


def test_probe_reports_whole_gpu_measurements_and_handles_offline_nodes(live):
    source, _, call = live
    node_id = source._alias("node", "private-a")
    report = call("probe_gpus", node_id=node_id).structuredContent
    node, = report["nodes"]
    assert node["node_id"] == node_id
    missing, busy = node["gpus"]
    assert missing["utilization_gpu_pct"] is None and missing["memory_free_mib"] is None
    assert busy["index"] == 2 and busy["utilization_gpu_pct"] == 92
    assert busy["memory_free_mib"] == 81920 - 2048 and "A100" in busy["model"]
    assert [nid for nid, _ in source.runner.calls] == ["private-a"]
    all_nodes = call("probe_gpus").structuredContent["nodes"]
    assert len(all_nodes) == 2
    offline = next(n for n in all_nodes if n["node_id"] != node_id)
    assert offline["gpus"] == [] and not offline["sample_available"]


def test_job_status_looks_up_only_direct_jobs_without_persisting_or_tailing(live):
    source, _, call = live
    before = {f.name: f.read_bytes() for f in source.directory.iterdir()}
    a = source._alias("node", "private-a")
    job, = call("job_status", node_id=a).structuredContent["jobs"]
    assert job["status"] == "succeeded" and job["finished_at"] == 900
    assert job["job_id"] == source._alias("job", "job-private-a")
    assert [nid for nid, _ in source.runner.calls] == ["private-a"]
    all_jobs = call("job_status").structuredContent["jobs"]
    assert sorted(j["status"] for j in all_jobs) == ["succeeded", "unknown"]
    assert all("ALIVE=" in command for _, command in source.runner.calls)
    assert {f.name: f.read_bytes() for f in source.directory.iterdir()} == before


def test_cost_summary_only_counts_direct_sessions_and_keeps_currencies_separate(live, monkeypatch):
    source, _, call = live
    monkeypatch.setattr("octopus.compute_read.time.time", lambda: 7200)
    data = call("cost_summary").structuredContent
    assert data["totals_by_currency"]["CNY"]["total_cost"] == 6
    assert data["totals_by_currency"]["CNY"]["current_burn_rate_per_hour"] == 6
    assert data["totals_by_currency"]["USD"]["total_cost"] == 1
    assert data["totals_by_currency"]["USD"]["current_burn_rate_per_hour"] == 0
    a = source._alias("node", "private-a")
    filtered = call("cost_summary", node_id=a).structuredContent
    assert list(filtered["totals_by_currency"]) == ["CNY"]
    assert list(filtered["by_node"]) == [a]
    assert source.runner.calls == []
    (source.directory / "cost_ledger.json").write_text("private-invalid")
    assert call("cost_summary").isError


def test_ambiguous_alias_is_refused(live, monkeypatch):
    source, _, call = live
    monkeypatch.setattr(source, "_alias", lambda *args: "same")
    with pytest.raises(ValueError):
        resolve_node(source, "same")
    with pytest.raises(ValueError):
        resolve_job(source, "same")
    assert call("probe_gpus", node_id="same").isError
    assert not source.runner.calls


def test_colab_compute_units_are_kept_separate_from_money(live):
    source, _, call = live
    path = source.directory / "cost_ledger.json"
    sessions = json.loads(path.read_text())
    sessions[1]["currency"] = "CU"
    path.write_text(json.dumps(sessions))
    result = call("cost_summary")
    assert not result.isError
    assert set(result.structuredContent["totals_by_currency"]) == {"CNY", "CU"}
