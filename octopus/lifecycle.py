"""Per-node shutdown and idle monitoring for the lifetime of one MCP server."""

from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
import logging
import subprocess
from typing import Any

from octopus.cost import CostLedger
from octopus.jobs import JobManager, build_idle_shutdown_script
from octopus.models import ComputeNode, NodeTelemetry
from octopus.registry import NodeRegistry
from octopus.telemetry import evaluate_idle_lifecycle, probe_node

POLL_SECONDS = 30
logger = logging.getLogger(__name__)


def _enabled(node: ComputeNode) -> bool:
    return (
        node.lifecycle.auto_shutdown_on_idle is True
        and node.lifecycle.idle_timeout_minutes > 0
        and node.role == "direct"
        and node.provider != "slurm"
    )


class LifecycleManager:
    def __init__(self, registry: NodeRegistry, runner: Any, ledger: CostLedger, jobs: JobManager) -> None:
        self.registry = registry
        self.runner = runner
        self.ledger = ledger
        self.jobs = jobs
        self.telemetry: dict[str, NodeTelemetry] = {}
        self.alerts: dict[str, dict[str, Any]] = {}
        self._nodes: dict[str, ComputeNode] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._in_flight: set[str] = set()
        self._busy: Counter[str] = Counter()

    @contextmanager
    def activity(self, *node_ids: str):
        """Protect foreground work, including transfers that have no GPU activity."""
        keys = set(node_ids)
        if self._in_flight.intersection(keys):
            raise RuntimeError("A selected node is shutting down.")
        self._busy.update(keys)
        for key in keys:
            self.alerts.pop(key, None)
        try:
            yield
        finally:
            for key in keys:
                self._busy[key] -= 1
                self.alerts.pop(key, None)

    @asynccontextmanager
    async def lifespan(self, server):
        monitor = asyncio.create_task(self._monitor(), name="octopus-idle-monitor")
        try:
            yield {}
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)

    async def _monitor(self) -> None:
        while True:
            try:
                nodes = [n for n in self.registry.list_nodes() if _enabled(n)]
                await self.probe(nodes)
            except Exception:
                logger.exception("Idle monitoring cycle failed")
            await asyncio.sleep(POLL_SECONDS)

    async def probe(self, nodes: list[ComputeNode]) -> list[tuple[NodeTelemetry, dict[str, Any]]]:
        # Serialize fresh observations per node, including probes initiated by the UI.
        limit = asyncio.Semaphore(8)

        async def sample(node: ComputeNode):
            async with self._locks.setdefault(node.node_id, asyncio.Lock()), limit:
                tel = await probe_node(node, self.runner)
                return tel, await self._record(node, tel)

        return list(await asyncio.gather(*(sample(n) for n in nodes)))

    async def _record(self, node: ComputeNode, tel: NodeTelemetry) -> dict[str, Any]:
        key = node.node_id
        prev = self.telemetry.get(key)
        last = self.alerts.get(key, {})
        elapsed = tel.probed_at - prev.probed_at if prev else 0
        # Never accumulate time across a suspended laptop, replacement node or changed GPU set.
        if (self._nodes.get(key) != node or not prev or not 0 <= elapsed <= 4 * POLL_SECONDS
                or prev.hostname != tel.hostname
                or [g.uuid for g in prev.gpus] != [g.uuid for g in tel.gpus]):
            last = {}
        self._nodes[key] = node
        self.telemetry[key] = tel
        event = evaluate_idle_lifecycle(node, tel, idle_since_ts=last.get("idle_since"), now_ts=tel.probed_at)
        if _enabled(node) and not tel.gpu_sample_valid:
            event.update(is_idle=False, idle_since=None, idle_minutes=0, alert=False,
                         should_shutdown=False, reason="GPU telemetry unavailable or incomplete")
        if prev and prev.reachable and tel.reachable and last:
            self.ledger.record_telemetry_sample(key, event["is_idle"], elapsed)
        if self._busy[key]:
            event.update(idle_since=None, alert=False, should_shutdown=False, reason="Node has active work")
        if event["should_shutdown"] and _enabled(node):
            if "shutdown" in last:
                event["shutdown"] = last["shutdown"]
            elif await self._has_unfinished_jobs(node):
                event.update(should_shutdown=False, idle_since=None, reason="Unfinished Octopus jobs")
            elif self.alerts.get(key) is last and self.registry.get_node(key) == node:
                result = await self.shutdown(node, keep_storage=True, automatic=True)
                event["shutdown"] = {"ok": result["ok"], "error": result.get("error")}
        else:
            event["should_shutdown"] = False
        self.alerts[key] = event
        return event

    async def _has_unfinished_jobs(self, node: ComputeNode) -> bool:
        for job in self.jobs.list_jobs(node_id=node.node_id):
            if job.status in ("running", "unknown"):
                job = await self.jobs.refresh_job(job.job_id, node, self.runner)
                if job.status in ("running", "unknown"):
                    return True
        return False

    async def shutdown(
        self, node: ComputeNode, *, keep_storage: bool = False, remote: bool = True, automatic: bool = False
    ) -> dict[str, Any]:
        """Update local billing only after every requested action has returned success."""
        key = node.node_id
        result: dict[str, Any] = {
            "node_id": key, "ok": False, "billing_updates": [],
            "remote_shutdown": None, "local_release_hook": None,
        }
        command = node.lifecycle.shutdown_command.strip() if remote else ""
        hook = node.lifecycle.local_release_hook
        if automatic and not command:
            return {**result, "error": "Automatic release requires a guarded remote command."}
        if self._busy[key]:
            return {**result, "error": "Node has active work."}
        if not command and not hook:
            return {**result, "error": "No release action configured. Use octopus_cost_stop for local billing only."}
        if key in self._in_flight:
            return {**result, "error": "Shutdown already in progress."}
        session_ids = {s.session_id for s in self.ledger.list_sessions(active_only=True) if s.node_id == key}
        self._in_flight.add(key)
        try:
            if command:
                if automatic:
                    command = build_idle_shutdown_script(command)
                res = await self.runner.run(node, command, timeout=15.0)
                result["remote_shutdown"] = res.to_dict()
                if res.timed_out or res.exit_code != 0:
                    detail = "timed out" if res.timed_out else f"exit {res.exit_code}"
                    return {**result, "error": f"Remote shutdown unconfirmed ({detail})."}
            if hook:
                proc = await asyncio.to_thread(
                    subprocess.run, hook, shell=True, capture_output=True, text=True, timeout=30,
                )
                result["local_release_hook"] = {
                    "exit_code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr,
                }
                if proc.returncode != 0:
                    return {**result, "error": f"Release hook failed (exit {proc.returncode})."}
            updates = []
            for session in self.ledger.list_sessions(active_only=True):
                if session.session_id not in session_ids:
                    continue
                if keep_storage and session.stopped_storage_hourly_rate > 0:
                    if session.state == "active":
                        updates.append(self.ledger.switch_to_stopped_storage(session.session_id))
                else:
                    updates.extend(self.ledger.stop_session(session_id=session.session_id))
            if not automatic:
                self.alerts.pop(key, None)
            return {**result, "ok": True, "billing_updates": [s.to_dict() for s in updates]}
        except (OSError, subprocess.TimeoutExpired, RuntimeError, ValueError) as exc:
            return {**result, "error": f"Shutdown unconfirmed ({type(exc).__name__})."}
        finally:
            self._in_flight.discard(key)
