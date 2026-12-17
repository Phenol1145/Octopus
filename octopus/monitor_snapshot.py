"""Observation-only data source for the ChatGPT widget, independent of the control plane."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import hmac
import math
from pathlib import Path
import re
import secrets
import tempfile
import time
from typing import Any

from octopus.colab_transport import ColabTransport
from octopus.cost import CostLedger
from octopus.job_metrics import job_samples, query_cards
from octopus.jobs import JobManager
from octopus.models import ComputeNode, RemoteJob
from octopus.registry import NodeRegistry
from octopus.transport import SSHTransport


_ACTIVE = ("running", "unknown")
_READ_ERRORS = (KeyError, OSError, RuntimeError, ValueError)
_SSH_OPTIONS = [
    "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=no",
    "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "RequestTTY=no",
]


def _empty() -> dict[str, Any]:
    return {"demo": False, "checked_at": time.time(), "jobs": [], "metrics": {}, "unavailable_job_ids": []}


class MonitorSnapshot:
    """Read current detached jobs from an explicitly selected local Octopus directory."""

    def __init__(self, data_dir: str | Path, env_path: str | Path = "~/.env", runner: Any = None):
        if not data_dir or not Path(data_dir).expanduser().is_dir():
            raise ValueError("Select an existing Octopus data directory")
        self.directory = Path(data_dir).expanduser()
        self.env_path = env_path
        self.runner = runner
        self._key = secrets.token_bytes(32)
        self._limit = asyncio.Semaphore(8)
        self._colab = ColabTransport()
        self.changed = False
        self._runtime: tempfile.TemporaryDirectory | None = None

    def _alias(self, kind: str, original: str) -> str:
        # Stable within this server instance. Never forward real job IDs, hosts or GPU UUIDs.
        digest = hmac.digest(self._key, f"{kind}/{original}".encode(), "sha256").hex()
        return f"{kind}-{digest[:10]}"

    def _export(self, job: RemoteJob, sample: dict[str, Any]) -> tuple[dict, dict]:
        jid = self._alias("job", job.job_id)
        public_job = {
            "job_id": jid, "node_id": self._alias("node", job.node_id), "name": jid,
            "started_at": job.started_at, "status": job.status, "gpu_indices": job.gpu_indices,
        }
        # The node's stdout is untrusted. Keep numeric values and pseudonyms only.
        devices = [{
            "index": g["index"],
            "uuid": self._alias("gpu", g["uuid"]) if g["uuid"] else None,
            "utilization_gpu_pct": g["utilization_gpu_pct"],
            "memory_used_mib": g["memory_used_mib"],
            "memory_total_mib": g["memory_total_mib"],
        } for g in sample["gpus"]]
        cost = sample["cost"]
        if cost and not re.fullmatch(r"CU|[A-Z]{3}", str(cost["currency"])):
            cost = None
        return public_job, {"gpus": devices, "training": sample["training"], "cost": cost}

    async def run(self, node: ComputeNode, command: str, *, timeout: float = 5.0):
        if node.role != "direct" or node.user.startswith("-") or (node.ssh_config_alias or "").startswith("-"):
            raise ValueError("Invalid SSH target")
        if node.provider == "colab":
            # The ordinary ProxyCommand can create a new paid runtime. Command
            # mode only addresses an existing session and has no SSH fallback.
            return await self._colab.run(node, command, timeout=max(15.0, timeout))

        async with self._limit:
            if self.runner is None:
                self._runtime = tempfile.TemporaryDirectory(prefix="oct-", dir="/tmp" if Path("/tmp").is_dir() else None)
                self.runner = SSHTransport(self._runtime.name, env_path=self.env_path, require_known_hosts=True)
            # A configured proxy command can allocate resources before SSH
            # authenticates. Auto-discovery must never trigger such hooks.
            options = _SSH_OPTIONS if node.proxy_jump else [*_SSH_OPTIONS, "-o", "ProxyCommand=none"]
            safe_node = replace(node, extra_ssh_opts=options)
            return await self.runner.run(safe_node, command, timeout=timeout)

    async def read(self) -> dict[str, Any]:
        # Reload the on-disk state on every request. No server, bridge or lifecycle is started.
        if not self.directory.is_dir():
            raise RuntimeError("Octopus data directory unavailable")
        manager = JobManager(self.directory)
        jobs = manager.list_jobs()
        active = [j for j in jobs if j.status in _ACTIVE]
        if not active:
            return _empty()
        for job in active:
            if (type(job.started_at) not in (int, float) or not math.isfinite(job.started_at)
                    or not isinstance(job.gpu_indices, list)
                    or any(type(index) is not int or index < 0 for index in job.gpu_indices)):
                raise ValueError("Invalid Octopus job metadata")
        nodes = {n.node_id: n for n in NodeRegistry(self.directory).list_nodes(role="direct")}
        targets = sorted({j.node_id for j in active if j.node_id in nodes})
        run = self.run

        async def probe(job: RemoteJob) -> RemoteJob:
            try:
                return await manager.refresh_job(job.job_id, nodes[job.node_id], run, persist=False)
            except _READ_ERRORS:
                return replace(job, status="unknown")

        async def tail(job: RemoteJob) -> str | None:
            try:
                return await manager.tail_logs(job.job_id, nodes[job.node_id], run, lines=80, max_bytes=65536)
            except _READ_ERRORS:
                return None

        observed, tails, cards = await asyncio.gather(
            asyncio.gather(*(probe(j) for j in active)),
            asyncio.gather(*(tail(j) for j in active)),
            asyncio.gather(*(query_cards(nodes[nid], run) for nid in targets)),
        )
        now = time.time()
        current = [j for j in observed if j.status in _ACTIVE]
        if not current:
            return _empty()
        try:
            ledger = CostLedger(self.directory)
        except (OSError, ValueError, TypeError, AttributeError):
            # The shared sampler leaves costs unknown on an unavailable ledger.
            ledger = None
        completed = [j for j in jobs if j.status not in _ACTIVE]
        samples = job_samples(current, completed + observed, nodes, dict(zip(targets, cards)),
                              {j.job_id: tail for j, tail in zip(active, tails)}, ledger, now)
        exported = [self._export(j, samples[j.job_id]) for j in current]
        return {
            "demo": False, "checked_at": now,
            "jobs": [j for j, _ in exported],
            "metrics": {j["job_id"]: sample for j, sample in exported},
            "unavailable_job_ids": [j["job_id"] for j, _ in exported if j["status"] == "unknown"],
        }


_demo_start: int | None = None


async def demo_snapshot(*, include_history: bool = True) -> dict[str, Any]:
    """Four synthetic cards, including a drop in GPU 2 activity despite high VRAM use."""
    global _demo_start
    now = int(time.time())
    if _demo_start is None:
        _demo_start = now
    tick = (now - _demo_start) // 10
    checked = _demo_start + 10 * tick
    jid = "demo-ddp"

    def frame(k: int) -> dict:
        step = min(9999, 6060 + 10 * k)
        utilization = [round(base + 3 * math.sin(k + i)) for i, base in enumerate((97, 91, 92, 87))]
        if (k + 3) % 30 < 12:
            utilization[2] = 45 if (k + 3) % 30 == 0 else round(12 + 3 * math.sin(k))
        devices = [{
            "index": i, "name": "A100 80GB", "uuid": f"demo-{i}",
            "memory_total_mib": 81920, "memory_used_mib": round(mib + 220 * math.sin(k)),
            "utilization_gpu_pct": utilization[i],
        } for i, mib in enumerate((63693, 61133, 62157, 60723))]
        training = {
            "step": step, "total_steps": 10000, "epoch": 1 + step // 500, "total_epochs": 20,
            "progress_pct": step / 100, "loss": round(0.5476 * math.exp(-k / 400) + 0.02 * math.sin(k), 4),
        }
        cost = {"scope": "job", "currency": "CNY", "amount": round((3060 + 10 * k) * 25.92 / 3600, 4)}
        return {"checked_at": checked + 10 * (k - tick),
                "metrics": {jid: {"gpus": devices, "training": training, "cost": cost}}}

    data = {
        "demo": True, **frame(tick), "unavailable_job_ids": [],
        "jobs": [{"job_id": jid, "name": "多卡微调", "node_id": "demo-01", "status": "running",
                  "gpu_indices": [0, 1, 2, 3], "started_at": _demo_start - 3060}],
    }
    if include_history:
        data["metric_history"] = [frame(k) for k in range(tick - 12, tick)]
    return data
