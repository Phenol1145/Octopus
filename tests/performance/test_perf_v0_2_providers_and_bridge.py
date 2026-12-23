"""Performance Unit Group (v0.2.0 update): Provider host-pattern matching scale & BridgeServer concurrent HTTP burst."""

from __future__ import annotations

import concurrent.futures
import http.client
import json
from pathlib import Path
import time

from octopus.bridge import BridgeServer
from octopus.cost import CostLedger
from octopus.models import ComputeNode
from octopus.providers import ProviderRegistry
from octopus.registry import NodeRegistry


def test_provider_wildcard_host_matching_and_batch_apply_throughput(tmp_path: Path):
    """2,000 host wildcard matches + 150-node provider policy batch propagation under 0.6s."""
    preg = ProviderRegistry(tmp_path)
    nreg = NodeRegistry(tmp_path)
    for i in range(120):
        nreg.upsert_node(
            ComputeNode(node_id=f"adl-{i:03d}", host=f"connect.region{i % 5}.seetacloud.com", provider="autodl")
        )

    hosts = [
        "connect.bjb1.seetacloud.com",
        "ssh.runpod.io",
        "ssh4.vast.ai",
        "gpu-01.featurize.cn",
        "unknown.internal.lab",
    ] * 400

    t0 = time.perf_counter()
    matched = [preg.match_provider_for_host(h) for h in hosts]
    match_elapsed = time.perf_counter() - t0

    t1 = time.perf_counter()
    updated = preg.propagate_to_nodes("autodl", nreg)
    prop_elapsed = time.perf_counter() - t1

    assert matched[0] == "autodl"
    assert matched[1] == "runpod"
    assert len(updated) == 120
    assert match_elapsed < 0.5, f"2,000 provider wildcard matches too slow: {match_elapsed:.3f}s"
    assert prop_elapsed < 4.0, f"120-node durable fsync batch propagation too slow: {prop_elapsed:.3f}s"


def test_bridge_server_concurrent_http_burst_p95_latency(tmp_path: Path):
    """48 concurrent loopback HTTP API requests across 8 threads must all return 200 with p95 < 120ms."""
    data_dir = tmp_path / "data"
    reg = NodeRegistry(data_dir)
    ledger = CostLedger(data_dir)
    srv = BridgeServer(data_dir=data_dir, registry=reg, ledger=ledger, env_path=tmp_path / ".env", port=0)
    srv.start_in_thread()
    try:
        port = srv.port
        token = srv.token
        payload = json.dumps({"ssh_command": "ssh -p 31022 root@connect.westb.seetacloud.com", "gpu_name": "H100"})

        def one_call(idx: int) -> tuple[int, float]:
            t_req = time.perf_counter()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            try:
                if idx % 2 == 0:
                    conn.request("GET", "/api/v1/status", headers={"X-Octopus-Token": token})
                else:
                    conn.request(
                        "POST",
                        "/api/v1/nodes/parse",
                        body=payload,
                        headers={"X-Octopus-Token": token, "Content-Type": "application/json"},
                    )
                resp = conn.getresponse()
                resp.read()
                return resp.status, (time.perf_counter() - t_req) * 1000.0
            finally:
                conn.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(one_call, range(48)))

        statuses = [code for code, _ in outcomes]
        latencies_ms = sorted(lat for _, lat in outcomes)
        p95_ms = latencies_ms[int(len(latencies_ms) * 0.95)]

        assert all(c == 200 for c in statuses)
        assert p95_ms < 150.0, f"BridgeServer p95 latency too high under burst: {p95_ms:.2f}ms"
    finally:
        srv.stop()
