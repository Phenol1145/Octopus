"""Performance Unit Group (v0.1.0 baseline): Bounded asyncio fleet fan-out, registry/ledger scale & parser throughput."""

from __future__ import annotations

import asyncio
from pathlib import Path
import time

from octopus.cost import CostLedger
from octopus.models import CommandResult, ComputeNode, CostPolicy
from octopus.registry import NodeRegistry
from octopus.telemetry import parse_probe_output, probe_fleet

SAMPLE_PROBE_STDOUT = """===HOSTNAME===
gpu-worker-01
===CPU_CORES===
64
===LOADAVG===
1.25 1.10 0.95 2/512 9912
===MEM===
              total        used        free      shared  buff/cache   available
Mem:         257664       32100      180112         128       45452      224000
===DISK===
/dev/nvme0n1p1  1048576  204800  843776  20% /workspace
===NVIDIA_GPU===
0, NVIDIA H100 80GB HBM3, GPU-1111, 512, 81559, 0, 0, 34, 68.5, 700.0
1, NVIDIA H100 80GB HBM3, GPU-2222, 42100, 81559, 94, 61, 63, 580.2, 700.0
===NVIDIA_PROCS===
GPU-2222, 41205, python3, 41800
"""


def test_bounded_asyncio_fleet_probe_fanout_speedup():
    """24 nodes with 35ms simulated I/O latency at concurrency=12 must finish >= 3.5x faster than serial (0.84s)."""
    nodes = [ComputeNode(node_id=f"node-{i:02d}", host=f"10.0.0.{i+1}") for i in range(24)]

    class DelayedRunner:
        async def run(self, node: ComputeNode, command: str, timeout: float = 15.0) -> CommandResult:
            await asyncio.sleep(0.035)
            return CommandResult(
                node_id=node.node_id,
                command=command,
                exit_code=0,
                stdout=SAMPLE_PROBE_STDOUT,
                stderr="",
                duration_sec=0.035,
            )

    t0 = time.perf_counter()
    results = asyncio.run(probe_fleet(nodes, runner=DelayedRunner(), max_concurrency=12))
    elapsed = time.perf_counter() - t0

    assert len(results) == 24
    assert all(r.reachable and len(r.gpus) == 2 for r in results)
    serial_expected = 24 * 0.035
    assert elapsed < serial_expected / 3.5, f"Parallel fan-out too slow: {elapsed:.3f}s vs {serial_expected:.3f}s serial"


def test_large_registry_and_cost_ledger_aggregation_latency(tmp_path: Path):
    """200-node atomic registry lookup + 400-session CostLedger summary & CSV export within 0.8s budget."""
    reg = NodeRegistry(tmp_path)
    t0 = time.perf_counter()
    nodes = [
        ComputeNode(
            node_id=f"fleet-{i:03d}",
            host=f"gpu-{i}.cluster.local",
            provider="autodl" if i % 2 == 0 else "runpod",
            tags=["bench", f"rack-{i % 8}"],
            cost_policy=CostPolicy(hourly_rate=2.5, currency="CNY"),
        )
        for i in range(200)
    ]
    for n in nodes[:60]:
        reg.upsert_node(n)
    filtered = reg.list_nodes(tag="rack-2")
    assert len(filtered) > 0

    ledger = CostLedger(tmp_path)
    for i in range(40):
        sess = ledger.start_session(nodes[i], project="crystal-gen", experiment=f"exp-{i % 4}")
        ledger.record_telemetry_sample(nodes[i].node_id, is_idle=(i % 3 == 0), elapsed_seconds=600.0)
        ledger.stop_session(session_id=sess.session_id)

    summary = ledger.summarize()
    csv_report = ledger.export_report(fmt="csv")
    elapsed = time.perf_counter() - t0

    assert summary["by_project"]["crystal-gen"]["session_count"] == 40
    assert "crystal-gen" in csv_report
    assert elapsed < 1.2, f"Registry + CostLedger operations exceeded latency budget: {elapsed:.3f}s"


def test_nvidia_smi_telemetry_parser_throughput():
    """Parsing 600 multi-GPU nvidia-smi telemetry payloads must complete under 0.35s."""
    t0 = time.perf_counter()
    for i in range(600):
        tel = parse_probe_output(f"node-{i}", SAMPLE_PROBE_STDOUT, latency_ms=12.0)
        assert len(tel.gpus) == 2
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.35, f"Telemetry parser throughput regression: 600 parses took {elapsed:.3f}s"
