"""Reference GPU pricing catalog, cost estimator, and atomic CostLedger for Octopus."""

from __future__ import annotations

import copy
import csv
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any
import uuid

from octopus.filelock import interprocess_lock
from octopus.models import BillingSession, ComputeNode, ProviderProfile


def _provider_rates(
    cny_base: float,
    usd_base: float,
    *,
    autodl_cny: float | None = None,
    runpod_usd: float | None = None,
    lambda_usd: float | None = None,
    vastai_usd: float | None = None,
    fx: float = 7.20,
) -> dict[str, dict[str, float]]:
    """Build per-provider CNY & USD reference hourly rates per GPU."""
    providers: dict[str, dict[str, float]] = {}
    a_cny = cny_base if autodl_cny is None else autodl_cny
    providers["autodl"] = {
        "cny_per_gpu_hr": round(a_cny, 4),
        "usd_per_gpu_hr": round(a_cny / fx, 4),
    }
    r_usd = usd_base if runpod_usd is None else runpod_usd
    providers["runpod"] = {
        "cny_per_gpu_hr": round(r_usd * fx, 4),
        "usd_per_gpu_hr": round(r_usd, 4),
    }
    l_usd = usd_base if lambda_usd is None else lambda_usd
    providers["lambda"] = {
        "cny_per_gpu_hr": round(l_usd * fx, 4),
        "usd_per_gpu_hr": round(l_usd, 4),
    }
    v_usd = (usd_base * 0.85) if vastai_usd is None else vastai_usd
    providers["vastai"] = {
        "cny_per_gpu_hr": round(v_usd * fx, 4),
        "usd_per_gpu_hr": round(v_usd, 4),
    }
    providers["slurm"] = {
        "cny_per_gpu_hr": 0.0,
        "usd_per_gpu_hr": 0.0,
    }
    return providers


GPU_PRICE_CATALOG: dict[str, dict[str, Any]] = {
    "RTX 4090": {
        "cny_per_gpu_hr": 2.30,
        "usd_per_gpu_hr": 0.44,
        "vram_gb": 24,
        "providers": _provider_rates(2.30, 0.44, autodl_cny=2.30, runpod_usd=0.44, vastai_usd=0.36),
    },
    "RTX 3090": {
        "cny_per_gpu_hr": 1.30,
        "usd_per_gpu_hr": 0.22,
        "vram_gb": 24,
        "providers": _provider_rates(1.30, 0.22, autodl_cny=1.30, runpod_usd=0.22, vastai_usd=0.19),
    },
    "L40S": {
        "cny_per_gpu_hr": 5.80,
        "usd_per_gpu_hr": 0.86,
        "vram_gb": 48,
        "providers": _provider_rates(5.80, 0.86, autodl_cny=5.80, runpod_usd=0.86, lambda_usd=1.14),
    },
    "A100-40G": {
        "cny_per_gpu_hr": 5.50,
        "usd_per_gpu_hr": 1.19,
        "vram_gb": 40,
        "providers": _provider_rates(5.50, 1.19, autodl_cny=5.50, runpod_usd=1.19, lambda_usd=1.29),
    },
    "A100-80G": {
        "cny_per_gpu_hr": 7.80,
        "usd_per_gpu_hr": 1.49,
        "vram_gb": 80,
        "providers": _provider_rates(7.80, 1.49, autodl_cny=7.80, runpod_usd=1.49, lambda_usd=1.79),
    },
    "A800-80G": {
        "cny_per_gpu_hr": 7.20,
        "usd_per_gpu_hr": 1.25,
        "vram_gb": 80,
        "providers": _provider_rates(7.20, 1.25, autodl_cny=7.20),
    },
    "H100-80G": {
        "cny_per_gpu_hr": 17.50,
        "usd_per_gpu_hr": 2.49,
        "vram_gb": 80,
        "providers": _provider_rates(17.50, 2.49, runpod_usd=2.49, lambda_usd=2.99, vastai_usd=2.19),
    },
    "H800-80G": {
        "cny_per_gpu_hr": 15.80,
        "usd_per_gpu_hr": 2.25,
        "vram_gb": 80,
        "providers": _provider_rates(15.80, 2.25, autodl_cny=15.80),
    },
    "H20-96G": {
        "cny_per_gpu_hr": 9.50,
        "usd_per_gpu_hr": 1.35,
        "vram_gb": 96,
        "providers": _provider_rates(9.50, 1.35, autodl_cny=9.50),
    },
    "V100-32G": {
        "cny_per_gpu_hr": 2.20,
        "usd_per_gpu_hr": 0.39,
        "vram_gb": 32,
        "providers": _provider_rates(2.20, 0.39, autodl_cny=2.20, vastai_usd=0.29),
    },
    "L4": {
        "cny_per_gpu_hr": 2.10,
        "usd_per_gpu_hr": 0.39,
        "vram_gb": 24,
        "providers": _provider_rates(2.10, 0.39, autodl_cny=2.10, runpod_usd=0.39),
    },
    "H200-141G": {
        "cny_per_gpu_hr": 24.00,
        "usd_per_gpu_hr": 3.59,
        "vram_gb": 141,
        "providers": _provider_rates(24.00, 3.59, runpod_usd=3.59, lambda_usd=3.79),
    },
    "RTX A6000": {
        "cny_per_gpu_hr": 3.80,
        "usd_per_gpu_hr": 0.59,
        "vram_gb": 48,
        "providers": _provider_rates(3.80, 0.59, autodl_cny=3.80, runpod_usd=0.59, lambda_usd=0.80),
    },
    "Slurm-Quota": {
        "cny_per_gpu_hr": 0.0,
        "usd_per_gpu_hr": 0.0,
        "vram_gb": 0,
        "providers": {
            "slurm": {"cny_per_gpu_hr": 0.0, "usd_per_gpu_hr": 0.0},
            "autodl": {"cny_per_gpu_hr": 0.0, "usd_per_gpu_hr": 0.0},
            "runpod": {"cny_per_gpu_hr": 0.0, "usd_per_gpu_hr": 0.0},
            "lambda": {"cny_per_gpu_hr": 0.0, "usd_per_gpu_hr": 0.0},
            "vastai": {"cny_per_gpu_hr": 0.0, "usd_per_gpu_hr": 0.0},
        },
    },
}

_FUZZY_GPU_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bSLURM\b|SLURM[-_\s]?QUOTA", re.IGNORECASE), "Slurm-Quota"),
    (re.compile(r"(?<![A-Z0-9])H200(?![0-9])", re.IGNORECASE), "H200-141G"),
    (re.compile(r"(?<![A-Z0-9])H100(?![0-9])", re.IGNORECASE), "H100-80G"),
    (re.compile(r"(?<![A-Z0-9])H800(?![0-9])", re.IGNORECASE), "H800-80G"),
    (re.compile(r"(?<![A-Z0-9])H20(?![0-9])", re.IGNORECASE), "H20-96G"),
    (re.compile(r"(?<![A-Z0-9])A800(?![0-9])", re.IGNORECASE), "A800-80G"),
    (re.compile(r"A100.*80\s*G|80\s*G.*A100", re.IGNORECASE), "A100-80G"),
    (re.compile(r"A100.*40\s*G|40\s*G.*A100", re.IGNORECASE), "A100-40G"),
    (re.compile(r"(?<![A-Z0-9])A100(?![0-9])", re.IGNORECASE), "A100-80G"),
    (re.compile(r"(?<![A-Z0-9])L40S?(?![0-9])", re.IGNORECASE), "L40S"),
    (re.compile(r"4090", re.IGNORECASE), "RTX 4090"),
    (re.compile(r"3090", re.IGNORECASE), "RTX 3090"),
    (re.compile(r"(?<![A-Z0-9])A6000(?![0-9])", re.IGNORECASE), "RTX A6000"),
    (re.compile(r"(?<![A-Z0-9])V100(?![0-9])", re.IGNORECASE), "V100-32G"),
    (re.compile(r"(?<![A-Z0-9])L4(?![A-Z0-9])", re.IGNORECASE), "L4"),
]


def _match_gpu_model(gpu_name: str) -> str | None:
    cleaned = (gpu_name or "").strip()
    if not cleaned:
        return None
    lower_map = {k.lower(): k for k in GPU_PRICE_CATALOG}
    if cleaned.lower() in lower_map:
        return lower_map[cleaned.lower()]
    for pattern, canonical in _FUZZY_GPU_PATTERNS:
        if pattern.search(cleaned):
            return canonical
    return None


def suggest_gpu_rate(
    gpu_name: str,
    currency: str = "CNY",
    provider: str = "autodl",
) -> dict[str, Any]:
    """Normalize a raw GPU name and return a reference per-GPU hourly market rate."""
    currency_norm = (currency or "CNY").strip().upper()
    if currency_norm not in ("CNY", "USD"):
        raise ValueError(f"Unsupported catalog lookup currency: {currency!r} (expected 'CNY' or 'USD')")

    matched = _match_gpu_model(gpu_name)
    if matched is None:
        return {
            "matched_model": None,
            "hourly_rate_per_gpu": 0.0,
            "currency": currency_norm,
            "provider": provider,
            "vram_gb": None,
            "catalog_entry": None,
        }

    entry = GPU_PRICE_CATALOG[matched]
    rate_field = "usd_per_gpu_hr" if currency_norm == "USD" else "cny_per_gpu_hr"
    provider_norm = (provider or "").strip().lower()

    if provider_norm == "slurm" or matched == "Slurm-Quota":
        rate = 0.0
    elif provider_norm in entry.get("providers", {}) and rate_field in entry["providers"][provider_norm]:
        rate = float(entry["providers"][provider_norm][rate_field])
    else:
        rate = float(entry[rate_field])

    return {
        "matched_model": matched,
        "hourly_rate_per_gpu": round(rate, 4),
        "currency": currency_norm,
        "provider": provider,
        "vram_gb": int(entry["vram_gb"]),
        "catalog_entry": copy.deepcopy(entry),
    }


def estimate_cost(
    hourly_rate: float,
    duration_hours: float,
    gpu_count: int = 1,
    billing_mode: str = "per_instance",
    currency: str = "CNY",
    storage_hours: float = 0.0,
    stopped_storage_hourly_rate: float = 0.0,
) -> dict[str, Any]:
    """Estimate pre-run compute + stopped-storage spend."""
    mode = (billing_mode or "per_instance").strip().lower()
    if mode not in ("per_instance", "per_gpu"):
        raise ValueError(f"Invalid billing_mode: {billing_mode!r} (expected 'per_instance' or 'per_gpu')")

    clamped_duration = max(0.0, float(duration_hours))
    clamped_storage = max(0.0, float(storage_hours))
    gpus = max(0, int(gpu_count))

    effective_hourly_rate = float(hourly_rate) * (gpus if mode == "per_gpu" else 1)
    compute_cost = effective_hourly_rate * clamped_duration
    storage_cost = float(stopped_storage_hourly_rate) * clamped_storage
    total_cost = compute_cost + storage_cost
    gpu_hours = clamped_duration * gpus

    return {
        "effective_hourly_rate": round(effective_hourly_rate, 4),
        "compute_cost": round(compute_cost, 4),
        "storage_cost": round(storage_cost, 4),
        "total_cost": round(total_cost, 4),
        "currency": (currency or "CNY").strip().upper(),
        "gpu_hours": round(gpu_hours, 4),
    }


_CSV_COLUMNS = [
    "session_id",
    "node_id",
    "project",
    "experiment",
    "job_id",
    "state",
    "currency",
    "burn_rate_per_hour",
    "duration_hours",
    "active_hours",
    "idle_hours",
    "active_cost",
    "idle_cost",
    "total_cost",
]


def _empty_currency_bucket() -> dict[str, float]:
    return {
        "total_cost": 0.0,
        "active_cost": 0.0,
        "idle_cost": 0.0,
        "current_burn_rate_per_hour": 0.0,
        "total_hours": 0.0,
        "idle_hours": 0.0,
    }


def _accumulate_bucket(bucket: dict[str, float], cost_row: dict[str, Any], is_open: bool) -> None:
    bucket["total_cost"] = round(bucket["total_cost"] + cost_row["total_cost"], 4)
    bucket["active_cost"] = round(bucket["active_cost"] + cost_row["active_cost"], 4)
    bucket["idle_cost"] = round(bucket["idle_cost"] + cost_row["idle_cost"], 4)
    if is_open:
        bucket["current_burn_rate_per_hour"] = round(
            bucket["current_burn_rate_per_hour"] + cost_row["burn_rate_per_hour"], 4
        )
    bucket["total_hours"] = round(bucket["total_hours"] + cost_row["duration_hours"], 4)
    bucket["idle_hours"] = round(bucket["idle_hours"] + cost_row["idle_hours"], 4)


class CostLedger:
    """Thread-safe and cross-process-safe atomically persisted billing session ledger (`cost_ledger.json`)."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_path = self.data_dir / "cost_ledger.json"
        self.lock_path = self.data_dir / ".cost_ledger.lock"
        self._lock = threading.RLock()
        self._sessions: list[BillingSession] = []
        with self._lock, interprocess_lock(self.lock_path):
            self._load_locked()

    def _load_locked(self) -> None:
        if not self.ledger_path.exists():
            self._sessions = []
            return
        raw_text = self.ledger_path.read_text(encoding="utf-8").strip()
        if not raw_text:
            self._sessions = []
            return
        payload = json.loads(raw_text)
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            items = payload.get("sessions", [])
        else:
            items = []
        self._sessions = [BillingSession.from_dict(item) for item in items]

    def _save_locked(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": time.time(),
            "sessions": [s.to_dict() for s in self._sessions],
        }
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=str(self.data_dir),
                prefix=".cost_ledger.",
                suffix=".tmp",
                encoding="utf-8",
                delete=False,
            ) as fh:
                tmp_path = fh.name
                json.dump(payload, fh, indent=2, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.ledger_path)
        except Exception:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise

    def _new_session_id(self) -> str:
        existing = {s.session_id for s in self._sessions}
        while True:
            candidate = f"bill-{uuid.uuid4().hex[:8]}"
            if candidate not in existing:
                return candidate

    def start_session(
        self,
        node: ComputeNode,
        project: str = "default",
        experiment: str = "",
        job_id: str | None = None,
        gpu_count: int = 1,
        started_at: float | None = None,
        notes: str = "",
        owner_agent: str | None = None,
        workspace_id: str | None = None,
        visibility: str | None = None,
    ) -> BillingSession:
        """Open and persist a new active compute billing session using `node.cost_policy`."""
        with self._lock, interprocess_lock(self.lock_path):
            self._load_locked()
            policy = node.cost_policy
            effective_gpus = policy.gpu_count_override or gpu_count
            ts = started_at if started_at is not None else time.time()
            eff_owner = owner_agent if owner_agent is not None else (node.owner_agent or "")
            eff_vis = visibility if visibility is not None else (node.visibility or "public")
            eff_ws = workspace_id if workspace_id is not None else (node.workspace_id or "public")
            session = BillingSession(
                session_id=self._new_session_id(),
                node_id=node.node_id,
                project=project,
                experiment=experiment,
                job_id=job_id,
                currency=(policy.currency or "CNY").strip().upper(),
                hourly_rate=float(policy.hourly_rate),
                billing_mode=policy.billing_mode,
                gpu_count=int(effective_gpus),
                stopped_storage_hourly_rate=float(policy.stopped_storage_hourly_rate),
                state="active",
                started_at=float(ts),
                ended_at=None,
                idle_seconds=0.0,
                notes=notes,
                owner_agent=eff_owner,
                workspace_id=eff_ws,
                visibility=eff_vis,
            )
            self._sessions.append(session)
            self._save_locked()
            return copy.deepcopy(session)

    def record_telemetry_sample(
        self,
        node_id: str,
        is_idle: bool,
        elapsed_seconds: float,
    ) -> list[BillingSession]:
        """Accumulate idle GPU duration on active sessions for `node_id` (clamped to session runtime)."""
        with self._lock, interprocess_lock(self.lock_path):
            self._load_locked()
            matching = [s for s in self._sessions if s.node_id == node_id and s.state == "active"]
            if is_idle and elapsed_seconds > 0 and matching:
                now = time.time()
                for s in matching:
                    runtime = max(0.0, now - s.started_at)
                    s.idle_seconds = min(runtime, max(0.0, s.idle_seconds) + float(elapsed_seconds))
                self._save_locked()
            return [copy.deepcopy(s) for s in matching]

    def switch_to_stopped_storage(
        self,
        session_id: str,
        at_ts: float | None = None,
    ) -> BillingSession:
        """Close an active compute session and optionally open a linked `stopped_storage` session."""
        with self._lock, interprocess_lock(self.lock_path):
            self._load_locked()
            target = next((s for s in self._sessions if s.session_id == session_id), None)
            if target is None:
                raise KeyError(f"Billing session not found: {session_id}")

            if target.state == "stopped_storage":
                return copy.deepcopy(target)

            ts = float(at_ts if at_ts is not None else time.time())
            if target.state == "active":
                target.ended_at = ts
                target.state = "closed"
                target.idle_seconds = min(
                    max(0.0, target.idle_seconds),
                    max(0.0, ts - target.started_at),
                )

            if target.stopped_storage_hourly_rate > 0:
                link_note = f"stopped_storage_from:{target.session_id}"
                notes = f"{target.notes} | {link_note}" if target.notes else link_note
                storage_session = BillingSession(
                    session_id=self._new_session_id(),
                    node_id=target.node_id,
                    project=target.project,
                    experiment=target.experiment,
                    job_id=target.job_id,
                    currency=target.currency,
                    hourly_rate=float(target.stopped_storage_hourly_rate),
                    billing_mode="per_instance",
                    gpu_count=target.gpu_count,
                    stopped_storage_hourly_rate=float(target.stopped_storage_hourly_rate),
                    state="stopped_storage",
                    started_at=ts,
                    ended_at=None,
                    idle_seconds=0.0,
                    notes=notes,
                    owner_agent=target.owner_agent,
                    workspace_id=target.workspace_id,
                    visibility=target.visibility,
                )
                self._sessions.append(storage_session)
                self._save_locked()
                return copy.deepcopy(storage_session)

            self._save_locked()
            return copy.deepcopy(target)

    def stop_session(
        self,
        session_id: str | None = None,
        node_id: str | None = None,
        ended_at: float | None = None,
    ) -> list[BillingSession]:
        """Close matching open (`active` or `stopped_storage`) billing sessions."""
        with self._lock, interprocess_lock(self.lock_path):
            self._load_locked()
            ts = float(ended_at if ended_at is not None else time.time())
            closed: list[BillingSession] = []
            for s in self._sessions:
                if s.state not in ("active", "stopped_storage"):
                    continue
                if session_id is not None and s.session_id != session_id:
                    continue
                if node_id is not None and s.node_id != node_id:
                    continue
                s.ended_at = ts
                s.state = "closed"
                s.idle_seconds = min(max(0.0, s.idle_seconds), max(0.0, ts - s.started_at))
                closed.append(copy.deepcopy(s))
            if closed:
                self._save_locked()
            return closed

    def compute_session_cost(
        self,
        session: BillingSession,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Compute active vs. idle hours and cost breakdown for a single `BillingSession`."""
        end = (
            session.ended_at
            if session.ended_at is not None
            else (now_ts if now_ts is not None else time.time())
        )
        duration_sec = max(0.0, float(end) - float(session.started_at))
        idle_sec = min(duration_sec, max(0.0, float(session.idle_seconds)))
        active_sec = duration_sec - idle_sec

        if session.state == "stopped_storage":
            burn_rate = float(session.stopped_storage_hourly_rate or session.hourly_rate)
        else:
            multiplier = session.gpu_count if session.billing_mode == "per_gpu" else 1
            burn_rate = float(session.hourly_rate) * multiplier

        return {
            "session_id": session.session_id,
            "node_id": session.node_id,
            "project": session.project,
            "experiment": session.experiment,
            "job_id": session.job_id,
            "state": session.state,
            "currency": session.currency,
            "burn_rate_per_hour": round(burn_rate, 4),
            "duration_hours": round(duration_sec / 3600.0, 4),
            "active_hours": round(active_sec / 3600.0, 4),
            "idle_hours": round(idle_sec / 3600.0, 4),
            "active_cost": round(burn_rate * active_sec / 3600.0, 4),
            "idle_cost": round(burn_rate * idle_sec / 3600.0, 4),
            "total_cost": round(burn_rate * duration_sec / 3600.0, 4),
        }

    def list_sessions(self, active_only: bool = False) -> list[BillingSession]:
        """List all sessions or only currently open (`active` / `stopped_storage`) sessions."""
        with self._lock, interprocess_lock(self.lock_path):
            self._load_locked()
            if active_only:
                return [
                    copy.deepcopy(s)
                    for s in self._sessions
                    if s.state in ("active", "stopped_storage")
                ]
            return [copy.deepcopy(s) for s in self._sessions]

    def summarize(
        self,
        nodes: list[ComputeNode] | None = None,
        project: str | None = None,
        node_id: str | None = None,
        now_ts: float | None = None,
        providers: list[ProviderProfile] | None = None,
    ) -> dict[str, Any]:
        """Aggregate multi-currency spend by currency, node, provider, and project, and evaluate budget alerts."""
        with self._lock, interprocess_lock(self.lock_path):
            self._load_locked()
            ref_now = float(now_ts if now_ts is not None else time.time())

            filtered = [
                s
                for s in self._sessions
                if (project is None or s.project == project)
                and (node_id is None or s.node_id == node_id)
            ]

            node_provider_map: dict[str, str] = {
                n.node_id: (n.provider or "custom") for n in (nodes or [])
            }

            totals_by_currency: dict[str, dict[str, float]] = {}
            node_currency_buckets: dict[str, dict[str, dict[str, float]]] = {}
            node_session_counts: dict[str, int] = {}
            proj_currency_buckets: dict[str, dict[str, dict[str, float]]] = {}
            proj_session_counts: dict[str, int] = {}
            by_provider: dict[str, dict[str, dict[str, float]]] = {}
            computed_sessions: list[dict[str, Any]] = []
            active_session_count = 0

            for s in filtered:
                row = self.compute_session_cost(s, now_ts=ref_now)
                computed_sessions.append(row)
                is_open = s.state in ("active", "stopped_storage") and s.ended_at is None
                if is_open:
                    active_session_count += 1

                cur = s.currency
                if cur not in totals_by_currency:
                    totals_by_currency[cur] = _empty_currency_bucket()
                _accumulate_bucket(totals_by_currency[cur], row, is_open)

                nid = s.node_id
                node_session_counts[nid] = node_session_counts.get(nid, 0) + 1
                node_cur_map = node_currency_buckets.setdefault(nid, {})
                if cur not in node_cur_map:
                    node_cur_map[cur] = _empty_currency_bucket()
                _accumulate_bucket(node_cur_map[cur], row, is_open)

                pid = node_provider_map.get(nid, "custom")
                prov_cur_map = by_provider.setdefault(pid, {})
                if cur not in prov_cur_map:
                    prov_cur_map[cur] = _empty_currency_bucket()
                _accumulate_bucket(prov_cur_map[cur], row, is_open)

                proj = s.project
                proj_session_counts[proj] = proj_session_counts.get(proj, 0) + 1
                proj_cur_map = proj_currency_buckets.setdefault(proj, {})
                if cur not in proj_cur_map:
                    proj_cur_map[cur] = _empty_currency_bucket()
                _accumulate_bucket(proj_cur_map[cur], row, is_open)

            by_node: dict[str, dict[str, Any]] = {}
            for nid, cur_map in node_currency_buckets.items():
                by_node[nid] = self._format_group_summary(
                    key_field="node_id",
                    key_val=nid,
                    cur_map=cur_map,
                    session_count=node_session_counts[nid],
                )

            by_project: dict[str, dict[str, Any]] = {}
            for proj, cur_map in proj_currency_buckets.items():
                by_project[proj] = self._format_group_summary(
                    key_field="project",
                    key_val=proj,
                    cur_map=cur_map,
                    session_count=proj_session_counts[proj],
                )

            budget_alerts: list[dict[str, Any]] = []
            if nodes:
                for node in nodes:
                    if node_id is not None and node.node_id != node_id:
                        continue
                    limit = node.cost_policy.budget_limit
                    if limit is None or limit <= 0:
                        continue
                    node_cur = (node.cost_policy.currency or "CNY").strip().upper()
                    spent = (
                        node_currency_buckets.get(node.node_id, {})
                        .get(node_cur, {})
                        .get("total_cost", 0.0)
                    )
                    ratio = round(spent / float(limit), 6)
                    if ratio >= 0.8:
                        level = "critical" if ratio >= 1.0 else "warn"
                        usage_pct = round((spent / float(limit)) * 100.0, 2)
                        budget_alerts.append(
                            {
                                "node_id": node.node_id,
                                "level": level,
                                "severity": level,
                                "currency": node_cur,
                                "spent": round(spent, 4),
                                "budget_limit": round(float(limit), 4),
                                "usage_pct": usage_pct,
                                "message": (
                                    f"Node '{node.node_id}' spend {spent:.2f} {node_cur} is at "
                                    f"{usage_pct:.1f}% of budget {float(limit):.2f} {node_cur} ({level})."
                                ),
                            }
                        )

            provider_budget_alerts: list[dict[str, Any]] = []
            if providers:
                for prof in providers:
                    limit = prof.provider_budget_limit
                    if limit is None or limit <= 0:
                        continue
                    prof_cur = (prof.default_currency or "CNY").strip().upper()
                    spent = (
                        by_provider.get(prof.provider_id, {})
                        .get(prof_cur, {})
                        .get("total_cost", 0.0)
                    )
                    ratio = round(spent / float(limit), 6)
                    if ratio >= 0.8:
                        severity = "critical" if ratio >= 1.0 else "warn"
                        pct = round((spent / float(limit)) * 100.0, 2)
                        provider_budget_alerts.append(
                            {
                                "provider_id": prof.provider_id,
                                "display_name": prof.display_name,
                                "currency": prof_cur,
                                "spent": round(spent, 4),
                                "budget_limit": round(float(limit), 4),
                                "pct": pct,
                                "usage_pct": pct,
                                "severity": severity,
                                "level": severity,
                                "message": (
                                    f"Provider '{prof.display_name}' ({prof.provider_id}) spend "
                                    f"{spent:.2f} {prof_cur} is at {pct:.1f}% of budget "
                                    f"{float(limit):.2f} {prof_cur} ({severity})."
                                ),
                            }
                        )

            return {
                "totals_by_currency": totals_by_currency,
                "by_node": by_node,
                "by_provider": by_provider,
                "by_project": by_project,
                "active_session_count": active_session_count,
                "sessions": computed_sessions,
                "budget_alerts": budget_alerts,
                "provider_budget_alerts": provider_budget_alerts,
            }

    @staticmethod
    def _format_group_summary(
        key_field: str,
        key_val: str,
        cur_map: dict[str, dict[str, float]],
        session_count: int,
    ) -> dict[str, Any]:
        currencies = list(cur_map.keys())
        if len(currencies) == 1:
            only_cur = currencies[0]
            b = cur_map[only_cur]
            return {
                key_field: key_val,
                "currency": only_cur,
                "session_count": session_count,
                **b,
                "totals_by_currency": copy.deepcopy(cur_map),
            }
        return {
            key_field: key_val,
            "currency": "MIXED",
            "session_count": session_count,
            "total_cost": round(sum(b["total_cost"] for b in cur_map.values()), 4),
            "active_cost": round(sum(b["active_cost"] for b in cur_map.values()), 4),
            "idle_cost": round(sum(b["idle_cost"] for b in cur_map.values()), 4),
            "current_burn_rate_per_hour": round(
                sum(b["current_burn_rate_per_hour"] for b in cur_map.values()), 4
            ),
            "total_hours": round(sum(b["total_hours"] for b in cur_map.values()), 4),
            "idle_hours": round(sum(b["idle_hours"] for b in cur_map.values()), 4),
            "totals_by_currency": copy.deepcopy(cur_map),
        }

    def export_report(
        self,
        fmt: str = "csv",
        output_path: str | Path | None = None,
        now_ts: float | None = None,
    ) -> str:
        """Export billing report in `csv` or `json` format, optionally writing to `output_path`."""
        fmt_norm = (fmt or "csv").strip().lower()
        if fmt_norm not in ("csv", "json"):
            raise ValueError(f"Unsupported export format: {fmt!r} (expected 'csv' or 'json')")

        summary = self.summarize(now_ts=now_ts)
        if fmt_norm == "json":
            rendered = json.dumps(summary, indent=2, ensure_ascii=False)
        else:
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=_CSV_COLUMNS, lineterminator="\n")
            writer.writeheader()
            for row in summary["sessions"]:
                writer.writerow({col: row.get(col, "") for col in _CSV_COLUMNS})
            rendered = buf.getvalue()

        if output_path is not None:
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(rendered, encoding="utf-8")

        return rendered
