"""Read-only observations for detached job cards, independent of idle shutdown."""

from __future__ import annotations

import csv
from dataclasses import replace
import math
from typing import Any, Awaitable, Callable

from octopus.cost import CostLedger
from octopus.models import BillingSession, CommandResult, ComputeNode, RemoteJob
from octopus.training import parse_training_metrics

_GPU_QUERY = (
    "nvidia-smi --query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total "
    "--format=csv,noheader,nounits"
)


def _number(raw: str) -> float | None:
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _card(index: int, uuid="", name="", util="", used="", total="") -> dict[str, Any]:
    percent = _number(util)
    capacity = _number(total) or None
    memory = _number(used)
    return {
        "index": index, "uuid": uuid or None, "name": name or None,
        "utilization_gpu_pct": percent if percent is not None and percent <= 100 else None,
        "memory_used_mib": None if capacity and memory and memory > capacity else memory,
        "memory_total_mib": capacity,
    }


async def query_cards(
    node: ComputeNode, run: Callable[[ComputeNode, str], Awaitable[CommandResult]],
) -> dict[int, dict[str, Any]]:
    """One sample per host. Preserve physical indices and distinguish N/A from zero."""
    cards = {}
    try:
        result = await run(node, _GPU_QUERY)
        if result.timed_out or result.exit_code != 0:
            return {}
        for row in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
            if not (2 <= len(row) <= 6) or not row[0].isdecimal():
                continue
            index = int(row[0])
            cards[index] = _card(index, *(s.strip() for s in row[1:]))
    except (OSError, RuntimeError, ValueError, csv.Error):
        return {}
    return cards


def _cost(
    job: RemoteJob, node: ComputeNode | None, jobs: list[RemoteJob],
    sessions: list[BillingSession], ledger: CostLedger, now: float,
) -> dict[str, Any] | None:
    """Clip charges to the run window. Shared sessions cannot be attributed to a single run."""
    start, end = job.started_at, min(job.finished_at or now, now)
    if not 0 < start <= end:
        return None
    shared = any(
        other.node_id == job.node_id and other.job_id != job.job_id
        and other.started_at < end and (other.finished_at or now) > start
        for other in jobs
    )
    relevant = [
        s for s in sessions if s.node_id == job.node_id and s.state != "stopped_storage"
        and "stopped_storage_from:" not in s.notes and s.started_at < end and (s.ended_at or now) > start
    ]
    if relevant:
        currency = relevant[0].currency
        amount = 0.0
        last_end = start
        for s in sorted(relevant, key=lambda s: s.started_at):
            left, right = max(start, s.started_at), min(end, s.ended_at or now)
            if left < last_end or currency != s.currency or right < left:
                return None  # ambiguous, overlapping sessions or different currencies
            clipped = replace(s, started_at=left, ended_at=right)
            amount += ledger.compute_session_cost(clipped)["total_cost"]
            last_end = right
            shared = shared or s.job_id != job.job_id
        scope = "node" if shared else "job"
    else:
        if not node or shared:
            return None
        policy = node.cost_policy
        count = 1
        if policy.billing_mode == "per_gpu":
            count = policy.gpu_count_override or len(set(job.gpu_indices))
        if count <= 0 or policy.hourly_rate <= 0:
            return None
        amount = (end - start) / 3600 * count * policy.hourly_rate
        currency, scope = policy.currency, "estimate"
    if not math.isfinite(amount) or amount < 0:
        return None
    return {"currency": currency, "amount": round(amount, 4), "scope": scope}


def job_samples(
    active: list[RemoteJob], jobs: list[RemoteJob], nodes: dict[str, ComputeNode],
    cards: dict[str, dict[int, dict[str, Any]]], logs: dict[str, str | None],
    ledger: CostLedger, now: float,
) -> dict[str, Any]:
    try:
        sessions = ledger.list_sessions() if active else []
    except (OSError, ValueError, TypeError, AttributeError):
        # Do not use a price estimate to mask a damaged or unreadable ledger.
        sessions = None
    samples = {}
    for job in active:
        devices = cards.get(job.node_id, {})
        indices = job.gpu_indices or sorted(devices)
        try:
            cost = _cost(job, nodes.get(job.node_id), jobs, sessions, ledger, now) if sessions is not None else None
        except (ValueError, TypeError, OverflowError):
            cost = None
        samples[job.job_id] = {
            "gpus": [devices[i] if i in devices else _card(i) for i in dict.fromkeys(indices)],
            "training": parse_training_metrics((logs.get(job.job_id) or "")[-65536:]),
            "cost": cost,
        }
    return samples
