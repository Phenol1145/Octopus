"""Dashboard metrics use read-only SSH observations and local ledger snapshots."""
import asyncio
import json
import time

import pytest

from octopus.models import CommandResult, ComputeNode, CostPolicy, RemoteJob
from octopus.server import create_octopus_server


class Samples:
    def __init__(self):
        self.calls = []
        self.active = self.peak = 0
        self.unreachable = set()
        self.failed_logs = set()
        self.finished = set()

    async def run(self, node, command, timeout):
        self.calls.append((node.node_id, command))
        assert 0 < timeout <= 5
        self.active += 1
        self.peak = max(self.active, self.peak)
        try:
            await asyncio.sleep(0.001)
            if node.node_id in self.unreachable:
                raise OSError("disconnected")
            if command.startswith("nvidia-smi "):
                assert "--query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total" in command
                output = (
                    "1, GPU-b, A100, N/A, 0, 81920\n"
                    "0, GPU-a, A100, 94, 51200, 81920\n"
                    "2, GPU-c, A100, 0, [N/A], 81920\n"
                )
            elif command.startswith("tail -c 65536 "):
                if node.node_id in self.failed_logs:
                    raise OSError("log failed")
                output = 'private log\n{"step": 17, "total_steps": 100, "loss": 0.123}\n'
            else:
                assert "ALIVE=" in command
                output = ("ALIVE=0\nEXIT_CODE=0\nFINISHED_AT=5400\n"
                          if node.node_id in self.finished else "ALIVE=1\nEXIT_CODE=\n")
            return CommandResult(node.node_id, command, 0, output, "", 0.001)
        finally:
            self.active -= 1


def setup_monitor(tmp_path, monkeypatch, jobs):
    monkeypatch.setattr(time, "time", lambda: 7200.0)
    (tmp_path / "jobs.json").write_text(json.dumps({"jobs": [j.to_dict() for j in jobs]}))
    mcp, ctx = create_octopus_server(tmp_path, tmp_path / "env", runner=Samples(), start_bridge=False)
    for nid in {j.node_id for j in jobs}:
        node = ComputeNode(nid, "test.invalid", cost_policy=CostPolicy(hourly_rate=3, billing_mode="per_gpu"))
        node.lifecycle.auto_shutdown_on_idle = True
        ctx.registry.upsert_node(node)

    def poll(**args):
        response = asyncio.run(mcp.call_tool("octopus_app_monitor", {"include_metrics": True, **args}))
        assert not response.isError
        return response.structuredContent

    return poll, ctx


def task(jid, node, gpus=(), **kwargs):
    return RemoteJob(jid, node, jid, "train", gpu_indices=list(gpus), started_at=3600, **kwargs)


def test_polling_caps_log_bytes_on_host_and_retains_only_last_80_lines(tmp_path, monkeypatch):
    poll, ctx = setup_monitor(tmp_path, monkeypatch, [task("train", "box")])
    original = ctx.runner.run

    async def noisy(node, command, timeout):
        result = await original(node, command, timeout)
        if command.startswith("tail "):
            result.stdout = "loss=9\n" + "noise\n" * 79 + "step=19\rstep=20\n"
        return result

    ctx.runner.run = noisy
    data = poll(log_job_id="train")
    assert data["log_output"] == "noise\n" * 79 + "step=19\rstep=20\n"
    assert data["metrics"]["train"]["training"]["step"] == 20
    assert data["metrics"]["train"]["training"]["loss"] is None


def test_per_device_metrics_preserve_indices_and_missing_values(tmp_path, monkeypatch):
    poll, ctx = setup_monitor(tmp_path, monkeypatch, [
        task("train", "box", [2, 0, 4]), task("second", "box", [1]), task("all", "box"),
        task("past", "finished", status="succeeded", finished_at=4200),
    ])
    node = ctx.registry.get_node("box")
    ctx.ledger.start_session(node, job_id="train", started_at=1800, gpu_count=2)
    before = (tmp_path / "cost_ledger.json").read_bytes()
    response = poll(log_job_id="train")
    assert "private log" in response["log_output"]
    metrics = response["metrics"]
    assert set(metrics) == {"train", "second", "all"}
    cards = metrics["train"]["gpus"]
    assert [g["index"] for g in cards] == [2, 0, 4]
    assert cards[0]["memory_used_mib"] is None and cards[0]["utilization_gpu_pct"] == 0
    assert cards[1] == dict(index=0, uuid="GPU-a", name="A100", utilization_gpu_pct=94,
                            memory_used_mib=51200, memory_total_mib=81920)
    assert cards[2]["utilization_gpu_pct"] is None and cards[2]["memory_total_mib"] is None
    second, = metrics["second"]["gpus"]
    assert second["utilization_gpu_pct"] is None and second["memory_used_mib"] == 0
    assert [g["index"] for g in metrics["all"]["gpus"]] == [0, 1, 2]
    assert metrics["train"]["training"]["loss"] == 0.123
    assert metrics["train"]["training"]["progress_pct"] == 17
    assert all(m["cost"] == {"amount": 6, "currency": "CNY", "scope": "node"} for m in metrics.values())
    assert sum("nvidia-smi" in cmd for _, cmd in ctx.runner.calls) == 1
    assert sum(cmd.startswith("tail ") for _, cmd in ctx.runner.calls) == 3
    assert all(n == "box" for n, _ in ctx.runner.calls)
    assert (tmp_path / "cost_ledger.json").read_bytes() == before
    assert not ctx.lifecycle.alerts
    assert "private log" not in json.dumps(poll())


def test_disconnected_or_partial_samples_do_not_block_others(tmp_path, monkeypatch):
    jobs = [task(f"job-{i}", str(i), [1]) for i in range(12)]
    poll, ctx = setup_monitor(tmp_path, monkeypatch, jobs)
    ctx.runner.unreachable.add("1")
    ctx.runner.failed_logs.add("2")
    ctx.registry.remove_node("3")
    response = poll()
    assert 1 < ctx.runner.peak <= 8
    assert set(response["unavailable_job_ids"]) == {"job-1", "job-3"}
    metrics = response["metrics"]
    assert metrics["job-1"]["gpus"][0]["memory_used_mib"] is None
    assert metrics["job-2"]["gpus"][0]["memory_used_mib"] == 0
    assert metrics["job-2"]["training"].get("loss") is None
    assert metrics["job-11"]["training"]["loss"] == 0.123
    assert "private log" not in json.dumps(response)


def test_cost_attribution_and_estimates_stop_at_completion(tmp_path, monkeypatch):
    poll, ctx = setup_monitor(tmp_path, monkeypatch, [
        task("owned", "box", [0, 1]), task("unbound", "rental", [0]),
        task("estimate", "private", [1, 2]), task("ambiguous", "unassigned"),
    ])
    ctx.ledger.start_session(ctx.registry.get_node("box"), job_id="owned", started_at=3600, gpu_count=2)
    ctx.ledger.start_session(ctx.registry.get_node("rental"), started_at=0, gpu_count=1)
    ctx.runner.finished.add("box")
    metrics = poll()["metrics"]
    assert metrics["owned"]["cost"] == {"scope": "job", "amount": 3, "currency": "CNY"}
    assert metrics["unbound"]["cost"] == {"scope": "node", "amount": 3, "currency": "CNY"}
    assert metrics["estimate"]["cost"] == {"scope": "estimate", "amount": 6, "currency": "CNY"}
    assert metrics["ambiguous"]["cost"] is None
    assert "owned" not in poll()["metrics"]


@pytest.mark.parametrize("currency, second_start", [("USD", 5400), ("CNY", 4900)])
def test_conflicting_sessions_are_not_combined(tmp_path, monkeypatch, currency, second_start):
    poll, ctx = setup_monitor(tmp_path, monkeypatch, [task("train", "box", [0])])
    node = ctx.registry.get_node("box")
    first = ctx.ledger.start_session(node, job_id="train", started_at=3600)
    ctx.ledger.stop_session(session_id=first.session_id, ended_at=5400)
    node.cost_policy.currency = currency
    ctx.ledger.start_session(node, job_id="train", started_at=second_start)
    assert poll()["metrics"]["train"]["cost"] is None


def test_unreadable_ledger_does_not_hide_training_or_device_samples(tmp_path, monkeypatch):
    poll, ctx = setup_monitor(tmp_path, monkeypatch, [task("train", "box", [0])])
    ctx.ledger.ledger_path.write_text("corrupt ledger")
    sample = poll()["metrics"]["train"]
    assert sample["cost"] is None
    assert sample["gpus"][0]["utilization_gpu_pct"] == 94
    assert sample["training"]["step"] == 17


def test_bad_device_fields_are_not_fabricated_or_discarded_wholesale(tmp_path, monkeypatch):
    poll, ctx = setup_monitor(tmp_path, monkeypatch, [task("train", "box", [0, 1])])
    original = ctx.runner.run

    async def partial(node, command, timeout):
        result = await original(node, command, timeout)
        if command.startswith("nvidia-smi "):
            result.stdout = "0, GPU-a, A100, 90, 1056\n1, GPU-b, A100, 108, NaN, 81920\n"
        return result

    ctx.runner.run = partial
    first, second = poll()["metrics"]["train"]["gpus"]
    assert first["utilization_gpu_pct"] == 90 and first["memory_total_mib"] is None
    assert second["memory_used_mib"] is None and second["utilization_gpu_pct"] is None
    assert second["memory_total_mib"] == 81920
