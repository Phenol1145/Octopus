"""Comprehensive TDD test suite for Octopus GPU pricing catalog and CostLedger."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import pytest

from octopus.models import BillingSession, ComputeNode, CostPolicy
from octopus.cost import (
    CostLedger,
    GPU_PRICE_CATALOG,
    estimate_cost,
    suggest_gpu_rate,
)


REQUIRED_CATALOG_MODELS = [
    "RTX 4090",
    "RTX 3090",
    "L40S",
    "A100-40G",
    "A100-80G",
    "A800-80G",
    "H100-80G",
    "H800-80G",
    "H20-96G",
    "V100-32G",
    "L4",
    "Slurm-Quota",
]


def _make_node(
    node_id: str = "autodl-4090-1",
    provider: str = "autodl",
    hourly_rate: float = 2.4,
    currency: str = "CNY",
    billing_mode: str = "per_instance",
    stopped_storage_hourly_rate: float = 0.0,
    gpu_count_override: int | None = None,
    budget_limit: float | None = None,
) -> ComputeNode:
    return ComputeNode(
        node_id=node_id,
        host="connect.westb.seetacloud.com",
        port=22345,
        provider=provider,
        cost_policy=CostPolicy(
            hourly_rate=hourly_rate,
            currency=currency,
            billing_mode=billing_mode,
            stopped_storage_hourly_rate=stopped_storage_hourly_rate,
            gpu_count_override=gpu_count_override,
            budget_limit=budget_limit,
        ),
    )


class TestGpuPriceCatalogAndLookup:
    def test_catalog_contains_all_required_models_and_fields(self) -> None:
        for model in REQUIRED_CATALOG_MODELS:
            assert model in GPU_PRICE_CATALOG, f"Missing model {model} in catalog"
            entry = GPU_PRICE_CATALOG[model]
            assert "cny_per_gpu_hr" in entry
            assert "usd_per_gpu_hr" in entry
            assert "vram_gb" in entry
            assert "providers" in entry
            if model == "Slurm-Quota":
                assert entry["cny_per_gpu_hr"] == 0.0
                assert entry["usd_per_gpu_hr"] == 0.0
            else:
                assert entry["cny_per_gpu_hr"] > 0.0
                assert entry["usd_per_gpu_hr"] > 0.0
                assert entry["vram_gb"] > 0

    @pytest.mark.parametrize(
        ("raw_name", "expected_model", "expected_vram"),
        [
            ("NVIDIA GeForce RTX 4090", "RTX 4090", 24),
            ("nvidia geforce rtx 3090 ti", "RTX 3090", 24),
            ("NVIDIA L40S 48GB", "L40S", 48),
            ("NVIDIA A100-PCIE-40GB", "A100-40G", 40),
            ("NVIDIA A100-SXM4-80GB", "A100-80G", 80),
            ("NVIDIA A800-SXM4-80GB", "A800-80G", 80),
            ("NVIDIA H100 80GB HBM3", "H100-80G", 80),
            ("NVIDIA H800 80GB PCIe", "H800-80G", 80),
            ("NVIDIA H20 96GB", "H20-96G", 96),
            ("Tesla V100-SXM2-32GB", "V100-32G", 32),
            ("Tesla V100S-PCIE-32GB", "V100-32G", 32),
            ("NVIDIA H100SXM5-80GB", "H100-80G", 80),
            ("NVIDIA H20NVL 96GB", "H20-96G", 96),
            ("NVIDIA L4", "L4", 24),
            ("Slurm-Quota", "Slurm-Quota", 0),
        ],
    )
    def test_suggest_gpu_rate_fuzzy_normalization(
        self, raw_name: str, expected_model: str, expected_vram: int
    ) -> None:
        res = suggest_gpu_rate(raw_name, currency="cny", provider="autodl")
        assert res["matched_model"] == expected_model
        assert res["vram_gb"] == expected_vram
        assert res["currency"] == "CNY"
        assert res["provider"] == "autodl"
        assert res["catalog_entry"] is not None
        if expected_model == "Slurm-Quota":
            assert res["hourly_rate_per_gpu"] == 0.0
        else:
            assert res["hourly_rate_per_gpu"] > 0.0

    def test_suggest_gpu_rate_providers_and_currencies(self) -> None:
        autodl_cny = suggest_gpu_rate("NVIDIA GeForce RTX 4090", currency="CNY", provider="autodl")
        runpod_usd = suggest_gpu_rate("NVIDIA GeForce RTX 4090", currency="USD", provider="runpod")
        lambda_usd = suggest_gpu_rate("NVIDIA H100 80GB HBM3", currency="usd", provider="lambda")
        slurm_rate = suggest_gpu_rate("NVIDIA A100-SXM4-80GB", currency="CNY", provider="slurm")

        assert autodl_cny["currency"] == "CNY"
        assert autodl_cny["hourly_rate_per_gpu"] > 1.0
        assert runpod_usd["currency"] == "USD"
        assert 0.1 < runpod_usd["hourly_rate_per_gpu"] < autodl_cny["hourly_rate_per_gpu"]
        assert lambda_usd["matched_model"] == "H100-80G"
        assert lambda_usd["currency"] == "USD"
        assert lambda_usd["hourly_rate_per_gpu"] > 1.0
        assert slurm_rate["matched_model"] == "A100-80G"
        assert slurm_rate["hourly_rate_per_gpu"] == 0.0

    def test_suggest_gpu_rate_unknown_gpu(self) -> None:
        res = suggest_gpu_rate("Matrox Millennium G200", currency="usd", provider="runpod")
        assert res == {
            "matched_model": None,
            "hourly_rate_per_gpu": 0.0,
            "currency": "USD",
            "provider": "runpod",
            "vram_gb": None,
            "catalog_entry": None,
        }


class TestEstimateCost:
    def test_estimate_cost_per_instance_vs_per_gpu_and_storage(self) -> None:
        per_inst = estimate_cost(
            hourly_rate=10.0,
            duration_hours=2.5,
            gpu_count=4,
            billing_mode="per_instance",
            currency="cny",
            storage_hours=10.0,
            stopped_storage_hourly_rate=0.2,
        )
        assert per_inst["effective_hourly_rate"] == 10.0
        assert per_inst["compute_cost"] == 25.0
        assert per_inst["storage_cost"] == 2.0
        assert per_inst["total_cost"] == 27.0
        assert per_inst["currency"] == "CNY"
        assert per_inst["gpu_hours"] == 10.0

        per_gpu = estimate_cost(
            hourly_rate=2.5,
            duration_hours=3.0,
            gpu_count=8,
            billing_mode="per_gpu",
            currency="USD",
            storage_hours=5.0,
            stopped_storage_hourly_rate=0.1,
        )
        assert per_gpu["effective_hourly_rate"] == 20.0
        assert per_gpu["compute_cost"] == 60.0
        assert per_gpu["storage_cost"] == 0.5
        assert per_gpu["total_cost"] == 60.5
        assert per_gpu["currency"] == "USD"
        assert per_gpu["gpu_hours"] == 24.0

    def test_estimate_cost_clamps_negative_hours(self) -> None:
        est = estimate_cost(
            hourly_rate=5.0,
            duration_hours=-2.0,
            gpu_count=2,
            billing_mode="per_gpu",
            storage_hours=-4.0,
            stopped_storage_hourly_rate=0.5,
        )
        assert est["compute_cost"] == 0.0
        assert est["storage_cost"] == 0.0
        assert est["total_cost"] == 0.0


class TestCostLedgerLifecycleAndBilling:
    def test_start_stop_and_persistence(self, tmp_path: Path) -> None:
        node = _make_node(
            node_id="node-a100",
            hourly_rate=7.5,
            currency="CNY",
            billing_mode="per_gpu",
            gpu_count_override=4,
        )
        ledger = CostLedger(tmp_path)
        session = ledger.start_session(
            node=node,
            project="vision-moe",
            experiment="exp-01",
            job_id="job-123",
            gpu_count=1,  # overridden by gpu_count_override=4
            started_at=1000.0,
            notes="4xA100 ablation",
        )
        assert session.session_id.startswith("bill-")
        assert session.gpu_count == 4
        assert session.billing_mode == "per_gpu"
        assert session.state == "active"
        assert (tmp_path / "cost_ledger.json").exists()

        # Reload from a second CostLedger instance to verify atomic JSON persistence
        reloaded = CostLedger(tmp_path)
        assert len(reloaded.list_sessions(active_only=True)) == 1

        cost_live = reloaded.compute_session_cost(session, now_ts=2800.0)  # 0.5 hr
        assert cost_live["burn_rate_per_hour"] == 30.0
        assert cost_live["duration_hours"] == 0.5
        assert cost_live["total_cost"] == 15.0

        closed = reloaded.stop_session(session_id=session.session_id, ended_at=4600.0)  # 1.0 hr
        assert len(closed) == 1
        assert closed[0].state == "closed"
        assert closed[0].ended_at == 4600.0
        assert reloaded.list_sessions(active_only=True) == []
        assert len(reloaded.list_sessions(active_only=False)) == 1

        cost_final = reloaded.compute_session_cost(closed[0], now_ts=99999.0)
        assert cost_final["duration_hours"] == 1.0
        assert cost_final["total_cost"] == 30.0

    def test_switch_to_stopped_storage_with_positive_and_zero_rates(self, tmp_path: Path) -> None:
        ledger = CostLedger(tmp_path)
        node_with_storage = _make_node(
            node_id="autodl-storage",
            hourly_rate=4.0,
            currency="CNY",
            billing_mode="per_gpu",
            stopped_storage_hourly_rate=0.25,
        )
        s_active = ledger.start_session(
            node_with_storage,
            project="ckpt-hold",
            experiment="pause-resume",
            gpu_count=2,
            started_at=1000.0,
        )
        # Switch after 1 hour of 2-GPU compute (burn = 8.0 CNY/hr -> 8.0 CNY)
        s_storage = ledger.switch_to_stopped_storage(s_active.session_id, at_ts=4600.0)
        assert s_storage.session_id != s_active.session_id
        assert s_storage.state == "stopped_storage"
        assert s_storage.hourly_rate == 0.25
        assert s_storage.billing_mode == "per_instance"
        assert s_storage.project == "ckpt-hold"

        # Original compute session must be closed at 4600.0
        all_sessions = ledger.list_sessions(active_only=False)
        orig = next(s for s in all_sessions if s.session_id == s_active.session_id)
        assert orig.state == "closed"
        assert orig.ended_at == 4600.0
        assert ledger.compute_session_cost(orig)["total_cost"] == 8.0

        # Storage session accrues 0.25/hr (per_instance, NOT multiplied by gpu_count)
        storage_live = ledger.compute_session_cost(s_storage, now_ts=4600.0 + 7200.0)  # 2 hrs
        assert storage_live["burn_rate_per_hour"] == 0.25
        assert storage_live["total_cost"] == 0.5

        # Closing storage session via node_id preserves storage billing rate
        stopped_list = ledger.stop_session(node_id="autodl-storage", ended_at=4600.0 + 14400.0)  # 4 hrs
        assert len(stopped_list) == 1
        assert stopped_list[0].state == "closed"
        assert ledger.compute_session_cost(stopped_list[0])["total_cost"] == 1.0

        # Zero stopped_storage_hourly_rate closes compute session without opening storage session
        node_no_storage = _make_node(
            node_id="runpod-ephemeral",
            hourly_rate=2.0,
            currency="USD",
            stopped_storage_hourly_rate=0.0,
        )
        s_ephem = ledger.start_session(node_no_storage, started_at=5000.0)
        s_after = ledger.switch_to_stopped_storage(s_ephem.session_id, at_ts=6800.0)
        assert s_after.session_id == s_ephem.session_id
        assert s_after.state == "closed"
        assert s_after.ended_at == 6800.0

    def test_active_vs_idle_cost_attribution_and_clamping(self, tmp_path: Path) -> None:
        ledger = CostLedger(tmp_path)
        node = _make_node(
            node_id="idle-test-node",
            hourly_rate=12.0,
            currency="CNY",
            billing_mode="per_instance",
        )
        # Use a past timestamp where runtime is well-defined; also test clamping via recent start
        s = ledger.start_session(node, project="rlhf", started_at=10_000.0)

        # Busy sample should not add idle time
        ledger.record_telemetry_sample("idle-test-node", is_idle=False, elapsed_seconds=600.0)
        # Idle samples totaling 900s (0.25 hr)
        ledger.record_telemetry_sample("idle-test-node", is_idle=True, elapsed_seconds=300.0)
        updated = ledger.record_telemetry_sample("idle-test-node", is_idle=True, elapsed_seconds=600.0)
        assert len(updated) == 1
        assert updated[0].idle_seconds == 900.0

        # At 1 hour total runtime (13_600.0): 0.75 hr active (9.0 CNY), 0.25 hr idle (3.0 CNY)
        breakdown = ledger.compute_session_cost(updated[0], now_ts=13_600.0)
        assert breakdown["duration_hours"] == 1.0
        assert breakdown["active_hours"] == 0.75
        assert breakdown["idle_hours"] == 0.25
        assert breakdown["active_cost"] == 9.0
        assert breakdown["idle_cost"] == 3.0
        assert breakdown["total_cost"] == 12.0

        # Clamping check: idle_seconds exceeding session runtime must clamp cleanly
        import time as _time

        now = _time.time()
        recent_node = _make_node(node_id="clamp-node", hourly_rate=6.0)
        s_recent = ledger.start_session(recent_node, started_at=now - 30.0)
        clamped = ledger.record_telemetry_sample("clamp-node", is_idle=True, elapsed_seconds=600.0)
        assert clamped[0].idle_seconds <= 35.0


class TestMultiCurrencySummaryBudgetAlertsAndExport:
    def test_multi_currency_summarize_filters_and_budget_alerts(self, tmp_path: Path) -> None:
        ledger = CostLedger(tmp_path)
        node_cny_warn = _make_node(
            node_id="autodl-warn",
            hourly_rate=10.0,
            currency="CNY",
            billing_mode="per_instance",
            budget_limit=100.0,
        )
        node_usd_crit = _make_node(
            node_id="lambda-crit",
            provider="lambda",
            hourly_rate=2.5,
            currency="USD",
            billing_mode="per_gpu",
            budget_limit=20.0,
        )
        node_cny_ok = _make_node(
            node_id="autodl-ok",
            hourly_rate=5.0,
            currency="CNY",
            budget_limit=100.0,
        )

        # 8 hours * 10 CNY = 80 CNY (exact 80% of 100 CNY -> warn), still active
        s1 = ledger.start_session(node_cny_warn, project="multimodal", started_at=1000.0)
        ledger.record_telemetry_sample("autodl-warn", is_idle=True, elapsed_seconds=3600.0)  # 1h idle

        # 2.5 hours * (2.5 USD * 4 GPUs = 10 USD/hr) = 25 USD (125% of 20 USD -> critical), closed
        s2 = ledger.start_session(
            node_usd_crit, project="multimodal", gpu_count=4, started_at=1000.0
        )
        ledger.stop_session(session_id=s2.session_id, ended_at=1000.0 + 2.5 * 3600.0)

        # 2 hours * 5 CNY = 10 CNY (10% of 100 CNY -> no alert), different project, active
        s3 = ledger.start_session(node_cny_ok, project="baseline", started_at=1000.0)

        now_ts = 1000.0 + 8.0 * 3600.0
        # Stop s3 at 2 hours so s3 = 10 CNY and only s1 remains active
        ledger.stop_session(session_id=s3.session_id, ended_at=1000.0 + 2.0 * 3600.0)

        summary = ledger.summarize(
            nodes=[node_cny_warn, node_usd_crit, node_cny_ok],
            now_ts=now_ts,
        )

        assert summary["active_session_count"] == 1
        assert len(summary["sessions"]) == 3

        cny_totals = summary["totals_by_currency"]["CNY"]
        assert cny_totals["total_cost"] == 90.0  # 80 + 10
        assert cny_totals["idle_cost"] == 10.0  # 1h * 10 CNY
        assert cny_totals["active_cost"] == 80.0  # 70 + 10
        assert cny_totals["current_burn_rate_per_hour"] == 10.0  # only s1 is active
        assert cny_totals["total_hours"] == 10.0
        assert cny_totals["idle_hours"] == 1.0

        usd_totals = summary["totals_by_currency"]["USD"]
        assert usd_totals["total_cost"] == 25.0
        assert usd_totals["current_burn_rate_per_hour"] == 0.0  # s2 is closed
        assert usd_totals["total_hours"] == 2.5

        # Aggregations by node and project
        assert "autodl-warn" in summary["by_node"]
        assert "lambda-crit" in summary["by_node"]
        assert "multimodal" in summary["by_project"]
        assert "baseline" in summary["by_project"]

        # Budget alerts: autodl-warn => warn (80%), lambda-crit => critical (125%), autodl-ok => absent
        alerts_by_node = {a["node_id"]: a for a in summary["budget_alerts"]}
        assert set(alerts_by_node.keys()) == {"autodl-warn", "lambda-crit"}
        assert alerts_by_node["autodl-warn"]["level"] in ("warn", "warning")
        assert alerts_by_node["lambda-crit"]["level"] == "critical"

        # Project filter check
        proj_summary = ledger.summarize(project="baseline", now_ts=now_ts)
        assert len(proj_summary["sessions"]) == 1
        assert proj_summary["totals_by_currency"]["CNY"]["total_cost"] == 10.0
        assert "USD" not in proj_summary["totals_by_currency"]

    def test_export_report_csv_and_json(self, tmp_path: Path) -> None:
        ledger = CostLedger(tmp_path)
        node = _make_node(node_id="export-node", hourly_rate=3.0, currency="CNY")
        s = ledger.start_session(
            node, project="export-proj", experiment="e1", job_id="j1", started_at=1000.0
        )
        ledger.stop_session(session_id=s.session_id, ended_at=4600.0)

        csv_path = tmp_path / "reports" / "cost.csv"
        csv_text = ledger.export_report(fmt="csv", output_path=csv_path, now_ts=4600.0)
        assert csv_path.exists()
        assert csv_path.read_text(encoding="utf-8") == csv_text

        rows = list(csv.DictReader(io.StringIO(csv_text)))
        assert len(rows) == 1
        assert rows[0]["session_id"] == s.session_id
        assert rows[0]["node_id"] == "export-node"
        assert rows[0]["project"] == "export-proj"
        assert float(rows[0]["total_cost"]) == 3.0

        json_path = tmp_path / "reports" / "cost.json"
        json_text = ledger.export_report(fmt="json", output_path=json_path, now_ts=4600.0)
        assert json_path.exists()
        parsed = json.loads(json_text)
        assert parsed["totals_by_currency"]["CNY"]["total_cost"] == 3.0
        assert len(parsed["sessions"]) == 1

        with pytest.raises(ValueError):
            ledger.export_report(fmt="xml")
