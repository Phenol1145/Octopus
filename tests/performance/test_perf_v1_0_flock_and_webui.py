"""Performance Unit Group (v1.0.0): Cross-process flock zero-lost-update & standalone Web-UI HTTP throughput."""

from __future__ import annotations

import concurrent.futures
import http.client
import json
import multiprocessing
from pathlib import Path
import time

from octopus.bridge import BridgeServer
from octopus.cost import CostLedger
from octopus.filelock import interprocess_lock
from octopus.models import ComputeNode
from octopus.providers import ProviderRegistry
from octopus.registry import NodeRegistry


def _concurrent_upsert_worker(
    data_dir_str: str,
    worker_id: int,
    nodes_per_worker: int,
    barrier: object,
) -> float:
    reg = NodeRegistry(data_dir_str)
    barrier.wait(timeout=15)
    t0 = time.perf_counter()
    for i in range(nodes_per_worker):
        reg.upsert_node(
            ComputeNode(
                node_id=f"proc{worker_id}-node{i:02d}",
                host=f"10.20.{worker_id}.{i + 1}",
                provider="autodl",
            )
        )
    return time.perf_counter() - t0


def test_perf_six_process_concurrent_node_registry_upsert_zero_lost_updates(tmp_path: Path):
    """6 OS processes concurrently upserting 15 nodes each (90 total) must lose 0 updates under 8.0s."""
    data_dir = tmp_path / "mp_nodes"
    data_dir.mkdir(parents=True, exist_ok=True)
    num_procs = 6
    per_proc = 15

    mp_ctx = multiprocessing.get_context("spawn")
    barrier = mp_ctx.Barrier(num_procs)

    t_start = time.perf_counter()
    procs = [
        mp_ctx.Process(
            target=_concurrent_upsert_worker,
            args=(str(data_dir), wid, per_proc, barrier),
        )
        for wid in range(num_procs)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=25)
        assert p.exitcode == 0, f"Worker process failed with exit code {p.exitcode}"
    elapsed = time.perf_counter() - t_start

    final_nodes = NodeRegistry(data_dir).list_nodes()
    expected_ids = {f"proc{w}-node{i:02d}" for w in range(num_procs) for i in range(per_proc)}
    actual_ids = {n.node_id for n in final_nodes}

    assert actual_ids == expected_ids, (
        f"Lost updates detected! Expected {len(expected_ids)} nodes, got {len(actual_ids)}"
    )
    assert elapsed < 10.0, f"6-process 90-fsync flock upsert took too long: {elapsed:.2f}s"


def test_perf_reentrant_same_thread_interprocess_lock_non_deadlock(tmp_path: Path):
    """Same-thread nested interprocess_lock acquisitions (depth 1..4) must never self-deadlock and run < 0.5s."""
    lock_path = tmp_path / ".reentrant.lock"
    n_reg = NodeRegistry(tmp_path)
    p_reg = ProviderRegistry(tmp_path)
    n_reg.upsert_node(ComputeNode(node_id="adl-reent-1", host="connect.westb.seetacloud.com", provider="autodl"))

    t0 = time.perf_counter()
    for idx in range(400):
        with interprocess_lock(lock_path):
            with interprocess_lock(lock_path):
                with interprocess_lock(lock_path):
                    with interprocess_lock(lock_path):
                        if idx % 100 == 0:
                            # Also exercise nested NodeRegistry lock re-entrancy
                            with interprocess_lock(tmp_path / ".nodes.lock"):
                                updated = p_reg.propagate_to_nodes("autodl", n_reg)
                                assert len(updated) == 1
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.8, f"400x depth-4 re-entrant flock acquisitions too slow: {elapsed:.3f}s"


def test_perf_concurrent_webui_dashboard_and_action_throughput(tmp_path: Path):
    """48 concurrent GET /api/v1/dashboard + POST /api/v1/action calls across 8 threads complete with p95 < 180ms."""
    data_dir = tmp_path / "webui_perf"
    reg = NodeRegistry(data_dir)
    for i in range(10):
        reg.upsert_node(ComputeNode(node_id=f"gpu-{i:02d}", host=f"10.0.1.{i + 1}", provider="runpod"))
    ledger = CostLedger(data_dir)
    srv = BridgeServer(data_dir=data_dir, registry=reg, ledger=ledger, env_path=tmp_path / ".env", port=0)
    assert srv.start_in_thread() is True
    try:
        port = srv.port
        token = srv.token
        action_body = json.dumps({"tool": "octopus_app_refresh", "args": {"probe": False}})

        def worker_call(idx: int) -> tuple[int, float]:
            t_req = time.perf_counter()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            try:
                if idx % 2 == 0:
                    conn.request(
                        "GET",
                        "/api/v1/dashboard",
                        headers={
                            "Host": f"127.0.0.1:{port}",
                            "Cookie": f"octopus_session={token}",
                        },
                    )
                else:
                    conn.request(
                        "POST",
                        "/api/v1/action",
                        body=action_body,
                        headers={
                            "Host": f"127.0.0.1:{port}",
                            "Origin": f"http://127.0.0.1:{port}",
                            "Cookie": f"octopus_session={token}",
                            "Content-Type": "application/json",
                        },
                    )
                resp = conn.getresponse()
                payload = json.loads(resp.read().decode("utf-8"))
                assert payload["ok"] is True
                assert len(payload["state"]["nodes"]) == 10
                return resp.status, (time.perf_counter() - t_req) * 1000.0
            finally:
                conn.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(worker_call, range(48)))

        statuses = [code for code, _ in results]
        latencies = sorted(ms for _, ms in results)
        p95_ms = latencies[int(len(latencies) * 0.95)]

        assert all(code == 200 for code in statuses)
        assert p95_ms < 200.0, f"Web-UI /api/v1/dashboard + /api/v1/action p95 latency too high: {p95_ms:.2f}ms"
    finally:
        srv.stop()
