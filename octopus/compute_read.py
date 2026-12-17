"""Model-facing reads and alias resolution for direct Octopus nodes."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import wraps
import json
import math
import re
import time

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from octopus.cost import CostLedger, _accumulate_bucket, _empty_currency_bucket
from octopus.job_metrics import query_cards
from octopus.jobs import JobManager
from octopus.models import ComputeNode, RemoteJob
from octopus.monitor_snapshot import MonitorSnapshot
from octopus.registry import NodeRegistry

# Never disclose custom provider names, free-form tags or provider metadata.
_PUBLIC_PROVIDERS = {"autodl", "featurize", "matpool", "runpod", "vastai", "lambda", "colab"}


class _InvalidAlias(ValueError):
    pass


def _nodes(source: MonitorSnapshot) -> dict[str, ComputeNode]:
    if not source.directory.is_dir():
        raise ValueError("Missing registry directory")
    nodes = NodeRegistry(source.directory).list_nodes(role="direct")
    aliases = {source._alias("node", n.node_id): n for n in nodes}
    if len(aliases) != len(nodes):
        raise _InvalidAlias("Ambiguous node alias")
    return aliases


def resolve_node(source: MonitorSnapshot, node_id: str) -> ComputeNode:
    """Resolve an exact public alias against the current registry, never a host or raw ID."""
    node = _nodes(source).get(node_id)
    if node is None:
        raise _InvalidAlias("Unknown node alias")
    return node


def resolve_job(source: MonitorSnapshot, job_id: str) -> RemoteJob:
    """Resolve only jobs attached to an existing, unambiguous direct node."""
    direct = {node.node_id for node in _nodes(source).values()}
    jobs = JobManager(source.directory).list_jobs()
    found = [j for j in jobs if j.node_id in direct and source._alias("job", j.job_id) == job_id]
    if len(found) != 1:
        raise _InvalidAlias("Unknown or ambiguous job alias")
    return found[0]


def _selected(source: MonitorSnapshot, node_id: str | None) -> dict[str, ComputeNode]:
    return _nodes(source) if node_id is None else {node_id: resolve_node(source, node_id)}


def _result(fn):
    """Return the same filtered data to structured and text-only clients."""
    @wraps(fn)
    async def read(*args, **kwargs) -> CallToolResult:
        try:
            data = await fn(*args, **kwargs)
            text = json.dumps(data, ensure_ascii=False, allow_nan=False)
            return CallToolResult(content=[TextContent(type="text", text=text)], structuredContent=data)
        except _InvalidAlias:
            message = "节点代号无效，请先用 octopus_list_nodes 获取当前代号。"
        except Exception:
            # Registry paths, SSH messages and ledger details can contain secrets.
            message = "暂时无法读取算力信息，请在本机检查 Octopus 数据目录和节点连接。"
        return CallToolResult(isError=True, content=[TextContent(type="text", text=message)])
    return read


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _model(name: str | None) -> str | None:
    # Extract a GPU family only. Neither tags nor nvidia-smi strings are trusted text.
    match = re.search(r"\b(?:RTX\s*(?:[2-5]0[5-9]0|A[2456]000)|[AH][128]00|B[123]00|"
                      r"H20|A10G?|L40S?|L4|V100|T4)\b", (name or "").upper())
    return " ".join(match.group().split()) if match else None


def _gpu(card: dict) -> dict:
    used, total = card["memory_used_mib"], card["memory_total_mib"]
    return {
        "index": card["index"], "model": _model(card["name"]),
        "utilization_gpu_pct": card["utilization_gpu_pct"],
        "memory_used_mib": used, "memory_total_mib": total,
        "memory_free_mib": total - used if used is not None and total is not None else None,
    }


def register_compute_reads(mcp: FastMCP, source: MonitorSnapshot) -> None:
    local = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    remote = local.model_copy(update={"openWorldHint": True})

    @mcp.tool(title="列出算力节点", annotations=local)
    @_result
    async def octopus_list_nodes():
        """List registered direct nodes, their public node_id aliases and configured rates without SSH.
        Use these aliases for all other Octopus operations. GPU tags are hints only. Probe to verify."""
        rows = []
        for alias, node in _nodes(source).items():
            policy = node.cost_policy
            rows.append({
                "node_id": alias,
                "provider": node.provider if node.provider in _PUBLIC_PROVIDERS else "custom",
                "gpu_tags": sorted({model for tag in node.tags if (model := _model(tag))}),
                "hourly_rate": _number(policy.hourly_rate),
                "currency": policy.currency if re.fullmatch(r"CU|[A-Z]{3}", policy.currency) else None,
                "billing_mode": policy.billing_mode if policy.billing_mode in ("per_instance", "per_gpu") else None,
                "billing_gpu_count_override": _number(policy.gpu_count_override),
            })
        return {"nodes": rows}

    @mcp.tool(title="探测各卡利用率与显存", annotations=remote)
    @_result
    async def octopus_probe_gpus(node_id: str | None = None):
        """Read whole-device utilization and memory by physical GPU index on existing nodes.
        Pass a node_id from octopus_list_nodes or omit for all direct nodes. Missing readings are unknown."""
        async def probe(alias: str, node: ComputeNode) -> dict:
            cards = await query_cards(node, source.run)
            return {"node_id": alias, "sample_available": bool(cards),
                    "gpus": [_gpu(cards[i]) for i in sorted(cards)]}

        rows = await asyncio.gather(*(probe(k, n) for k, n in _selected(source, node_id).items()))
        return {"checked_at": time.time(), "nodes": rows}

    @mcp.tool(title="查询算力任务", annotations=remote)
    @_result
    async def octopus_job_status(node_id: str | None = None):
        """Get job_id aliases, GPU assignments and status on direct nodes. Optionally filter by node_id.
        Probe unfinished jobs. Unknown status means the job may still be running."""
        nodes = {node.node_id: node for node in _selected(source, node_id).values()}
        manager = JobManager(source.directory)

        async def status(job: RemoteJob) -> dict:
            if job.status in ("running", "unknown"):
                try:
                    job = await manager.refresh_job(job.job_id, nodes[job.node_id], source.run, persist=False)
                except (KeyError, OSError, RuntimeError, ValueError):
                    job = replace(job, status="unknown")
            known = ("running", "succeeded", "failed", "stopped", "unknown")
            return {
                "job_id": source._alias("job", job.job_id), "node_id": source._alias("node", job.node_id),
                "gpu_indices": [i for i in job.gpu_indices if type(i) is int and i >= 0],
                "status": job.status if job.status in known else "unknown",
                "started_at": _number(job.started_at), "finished_at": _number(job.finished_at),
                "exit_code": _number(job.exit_code),
            }

        jobs = await asyncio.gather(*(status(j) for j in manager.list_jobs() if j.node_id in nodes))
        return {"checked_at": time.time(), "jobs": jobs}

    @mcp.tool(title="汇总本地算力费用", annotations=local)
    @_result
    async def octopus_cost_summary(node_id: str | None = None):
        """Read estimated costs and current hourly rates by currency from the local ledger.
        Optionally filter by node_id. Check the provider invoice for actual charges."""
        selected = {node.node_id: alias for alias, node in _selected(source, node_id).items()}
        ledger = CostLedger(source.directory)
        now = time.time()
        totals, by_node = {}, {}
        for session in ledger.list_sessions():
            if session.node_id not in selected:
                continue
            currency = session.currency
            if not re.fullmatch(r"CU|[A-Z]{3}", currency):
                raise ValueError("Invalid currency")
            opened = session.state in ("active", "stopped_storage") and session.ended_at is None
            row = ledger.compute_session_cost(session, now_ts=now)
            per_node = by_node.setdefault(selected[session.node_id], {})
            for group in (totals, per_node):
                bucket = group.setdefault(currency, _empty_currency_bucket())
                _accumulate_bucket(bucket, row, opened)
        return {"checked_at": now, "totals_by_currency": totals, "by_node": by_node}
