"""TDD test suite for Octopus ProviderRegistry, template inheritance, propagation, and provider cost budgets."""

from __future__ import annotations

from pathlib import Path
import pytest

from octopus.cost import CostLedger
from octopus.models import ComputeNode, CostPolicy, LifecyclePolicy, ProviderProfile
from octopus.providers import BUILTIN_PROVIDERS, ProviderRegistry
from octopus.registry import NodeRegistry


REQUIRED_BUILTINS = [
    "autodl",
    "featurize",
    "matpool",
    "runpod",
    "vastai",
    "lambda",
    "slurm",
    "custom",
]


class TestBuiltinProviderCatalog:
    def test_builtin_catalog_contains_all_required_providers_and_sensible_defaults(self, tmp_path: Path) -> None:
        reg = ProviderRegistry(tmp_path)
        listed = {p.provider_id: p for p in reg.list_providers()}

        for pid in REQUIRED_BUILTINS:
            assert pid in BUILTIN_PROVIDERS, f"Missing {pid} in BUILTIN_PROVIDERS"
            assert pid in listed, f"Missing {pid} in list_providers()"
            prof = listed[pid]
            assert prof.builtin is True
            assert prof.display_name
            assert prof.form_mode in ("rental_password", "rental_key", "slurm_cluster", "direct_ssh")
            assert prof.category in ("rental", "slurm", "self_hosted", "cloud")

        assert listed["autodl"].form_mode == "rental_password"
        assert listed["autodl"].default_workdir == "/root/autodl-tmp"
        assert listed["autodl"].default_currency == "CNY"
        assert listed["autodl"].default_shutdown_command == "shutdown -h now"
        assert len(listed["autodl"].host_patterns) >= 1

        assert listed["featurize"].form_mode == "rental_password"
        assert listed["featurize"].default_currency == "CNY"
        assert len(listed["featurize"].host_patterns) >= 1

        assert listed["matpool"].form_mode == "rental_password"
        assert listed["matpool"].default_currency == "CNY"
        assert len(listed["matpool"].host_patterns) >= 1

        assert listed["runpod"].form_mode == "rental_key"
        assert listed["runpod"].default_workdir == "/workspace"
        assert listed["runpod"].default_currency == "USD"

        assert listed["vastai"].form_mode == "rental_key"
        assert listed["vastai"].default_workdir == "/workspace"
        assert listed["vastai"].default_currency == "USD"

        assert listed["lambda"].default_currency == "USD"
        assert len(listed["lambda"].host_patterns) >= 1

        assert listed["slurm"].category == "slurm"
        assert listed["slurm"].form_mode == "slurm_cluster"
        assert listed["slurm"].default_role == "slurm_login"

        assert listed["custom"].category == "self_hosted"
        assert listed["custom"].form_mode == "direct_ssh"
        assert listed["custom"].default_role == "direct"


class TestProviderRegistryCrudAndPersistence:
    def test_create_custom_providers_override_builtins_reset_and_persist_atomically(
        self, tmp_path: Path
    ) -> None:
        reg = ProviderRegistry(tmp_path)

        pku = ProviderProfile(
            provider_id="pku-hpc",
            display_name="PKU HPC Slurm Cluster",
            category="slurm",
            form_mode="slurm_cluster",
            host_patterns=["*.hpc.pku.edu.cn", "162.105.*"],
            default_role="slurm_login",
            default_user="stu2026",
            default_proxy_jump="bastion.pku.edu.cn",
            default_workdir="/lustre/stu2026/work",
            default_slurm_partition="gpu-a800",
            default_slurm_account="ai_lab",
            default_slurm_qos="normal",
            default_setup_commands=["module load cuda/12.4"],
            default_currency="CNY",
            provider_budget_limit=500.0,
        )
        pai = ProviderProfile(
            provider_id="aliyun-pai",
            display_name="Aliyun PAI DSW",
            category="cloud",
            form_mode="rental_key",
            host_patterns=["*.pai.aliyuncs.com"],
            default_user="root",
            default_workdir="/mnt/workspace",
            default_currency="CNY",
            default_hourly_rate=15.0,
            provider_budget_limit=1000.0,
        )

        saved_pku = reg.upsert_provider(pku)
        saved_pai = reg.upsert_provider(pai)
        assert saved_pku.builtin is False
        assert saved_pai.builtin is False
        assert (tmp_path / "providers.json").exists()
        assert list(tmp_path.glob("*.tmp")) == []

        # Override a built-in provider
        autodl_override = reg.get_provider("autodl")
        autodl_override.provider_budget_limit = 300.0
        autodl_override.default_auto_shutdown_on_idle = True
        autodl_override.default_idle_timeout_minutes = 8
        autodl_override.builtin = False  # Registry must enforce builtin=True for built-in IDs
        saved_autodl = reg.upsert_provider(autodl_override)
        assert saved_autodl.builtin is True
        assert saved_autodl.provider_budget_limit == 300.0
        assert saved_autodl.default_auto_shutdown_on_idle is True

        # Reload from disk in a fresh ProviderRegistry
        reloaded = ProviderRegistry(tmp_path)
        assert reloaded.get_provider("pku-hpc").default_user == "stu2026"
        assert reloaded.get_provider("aliyun-pai").default_workdir == "/mnt/workspace"
        assert reloaded.get_provider("autodl").provider_budget_limit == 300.0
        assert reloaded.get_provider("autodl").default_idle_timeout_minutes == 8

        # Category filter
        slurm_provs = {p.provider_id for p in reloaded.list_providers(category="slurm")}
        assert "slurm" in slurm_provs
        assert "pku-hpc" in slurm_provs
        assert "autodl" not in slurm_provs

        # remove_provider on built-in resets back to factory default without deleting it
        assert reloaded.remove_provider("autodl") is True
        reset_autodl = reloaded.get_provider("autodl")
        assert reset_autodl.builtin is True
        assert reset_autodl.provider_budget_limit is None
        assert reset_autodl.default_auto_shutdown_on_idle is False
        assert reset_autodl.default_idle_timeout_minutes == 15

        # remove_provider on custom provider deletes it permanently
        assert reloaded.remove_provider("pku-hpc") is True
        with pytest.raises(KeyError):
            reloaded.get_provider("pku-hpc")

        # Confirm deletion persisted across reload
        reloaded_after = ProviderRegistry(tmp_path)
        with pytest.raises(KeyError):
            reloaded_after.get_provider("pku-hpc")
        assert reloaded_after.get_provider("autodl").provider_budget_limit is None
        assert reloaded_after.remove_provider("nonexistent-provider") is False


class TestHostMatchingAndProviderDefaults:
    def test_match_provider_for_host_custom_precedence_and_fallbacks(self, tmp_path: Path) -> None:
        reg = ProviderRegistry(tmp_path)
        reg.upsert_provider(
            ProviderProfile(
                provider_id="pku-hpc",
                display_name="PKU HPC",
                category="slurm",
                form_mode="slurm_cluster",
                host_patterns=["*.hpc.pku.edu.cn", "162.105.*"],
                default_role="slurm_login",
            )
        )
        reg.upsert_provider(
            ProviderProfile(
                provider_id="aliyun-pai",
                display_name="Aliyun PAI",
                category="cloud",
                form_mode="rental_key",
                host_patterns=["*.pai.aliyuncs.com"],
            )
        )
        # Custom provider overlapping a built-in pattern must win over built-in autodl
        reg.upsert_provider(
            ProviderProfile(
                provider_id="vip-seeta",
                display_name="Enterprise Seeta Dedicated",
                category="cloud",
                form_mode="rental_key",
                host_patterns=["vip-*.seetacloud.com"],
            )
        )

        assert reg.match_provider_for_host("login01.hpc.pku.edu.cn") == "pku-hpc"
        assert reg.match_provider_for_host("162.105.134.12") == "pku-hpc"
        assert reg.match_provider_for_host("dsw-gpu.pai.aliyuncs.com") == "aliyun-pai"
        assert reg.match_provider_for_host("vip-a800.seetacloud.com") == "vip-seeta"
        assert reg.match_provider_for_host("connect.westb.seetacloud.com") == "autodl"
        assert reg.match_provider_for_host("workspace.featurize.cn") == "featurize"
        assert reg.match_provider_for_host("hz.matpool.com") == "matpool"
        assert reg.match_provider_for_host("pod-1.ssh.runpod.io") == "runpod"
        assert reg.match_provider_for_host("ssh5.vast.ai") == "vastai"
        assert reg.match_provider_for_host("gpu-box.lambdalabs.com") == "lambda"

        # Fallbacks when no host_patterns match
        assert reg.match_provider_for_host("192.168.10.50", role="direct") == "custom"
        assert reg.match_provider_for_host("192.168.10.50", role="slurm_login") == "slurm"

    def test_apply_provider_defaults_respects_explicit_fields(self, tmp_path: Path) -> None:
        reg = ProviderRegistry(tmp_path)
        reg.upsert_provider(
            ProviderProfile(
                provider_id="lab-template",
                display_name="Lab GPU Cluster",
                category="slurm",
                form_mode="slurm_cluster",
                host_patterns=["*.lab.internal"],
                default_role="slurm_login",
                default_user="researcher",
                default_port=2222,
                default_auth_type="password_env",
                default_identity_file="~/.ssh/lab_ed25519",
                default_password_env_var="OCTOPUS_LAB_PASS",
                default_proxy_jump="jump.lab.internal",
                extra_ssh_opts=["-o", "Compression=yes"],
                default_workdir="/scratch/researcher",
                default_tags=["lab", "a800"],
                default_currency="USD",
                default_billing_mode="per_gpu",
                default_hourly_rate=3.5,
                default_stopped_storage_hourly_rate=0.15,
                default_idle_gpu_util_threshold=7.5,
                default_idle_timeout_minutes=25,
                default_auto_shutdown_on_idle=True,
                default_shutdown_command="sudo poweroff",
            )
        )

        # 1. Zero explicit fields -> inherits every single template field
        bare_node = ComputeNode(node_id="lab-1", host="login.lab.internal")
        reg.apply_provider_defaults(bare_node, explicit_fields=set(), provider_id="lab-template")

        assert bare_node.provider == "lab-template"
        assert bare_node.role == "slurm_login"
        assert bare_node.user == "researcher"
        assert bare_node.port == 2222
        assert bare_node.auth_type == "password_env"
        assert bare_node.identity_file == "~/.ssh/lab_ed25519"
        assert bare_node.password_env_var == "OCTOPUS_LAB_PASS"
        assert bare_node.proxy_jump == "jump.lab.internal"
        assert bare_node.extra_ssh_opts == ["-o", "Compression=yes"]
        assert bare_node.workdir == "/scratch/researcher"
        assert bare_node.tags == ["lab", "a800"]
        assert bare_node.cost_policy.hourly_rate == 3.5
        assert bare_node.cost_policy.currency == "USD"
        assert bare_node.cost_policy.billing_mode == "per_gpu"
        assert bare_node.cost_policy.stopped_storage_hourly_rate == 0.15
        assert bare_node.lifecycle.idle_gpu_util_threshold == 7.5
        assert bare_node.lifecycle.idle_timeout_minutes == 25
        assert bare_node.lifecycle.auto_shutdown_on_idle is True
        assert bare_node.lifecycle.shutdown_command == "sudo poweroff"

        # 2. Explicit fields MUST NOT be overwritten
        custom_node = ComputeNode(
            node_id="lab-2",
            host="node2.lab.internal",
            role="direct",
            user="alice",
            port=30022,
            auth_type="key",
            identity_file="~/.ssh/alice_key",
            password_env_var=None,
            proxy_jump="alice-jump.internal",
            extra_ssh_opts=["-o", "ForwardAgent=yes"],
            workdir="/home/alice/exp",
            tags=["custom-tag"],
            cost_policy=CostPolicy(
                hourly_rate=9.9,
                currency="CNY",
                billing_mode="per_instance",
                stopped_storage_hourly_rate=0.5,
                budget_limit=120.0,
            ),
            lifecycle=LifecyclePolicy(
                idle_gpu_util_threshold=2.0,
                idle_timeout_minutes=45,
                auto_shutdown_on_idle=False,
                shutdown_command="echo noop",
            ),
        )
        all_explicit = {
            "role",
            "user",
            "port",
            "auth_type",
            "identity_file",
            "password_env_var",
            "proxy_jump",
            "extra_ssh_opts",
            "workdir",
            "tags",
            "hourly_rate",
            "currency",
            "billing_mode",
            "stopped_storage_hourly_rate",
            "idle_gpu_util_threshold",
            "idle_timeout_minutes",
            "auto_shutdown_on_idle",
            "shutdown_command",
        }
        reg.apply_provider_defaults(custom_node, explicit_fields=all_explicit, provider_id="lab-template")

        assert custom_node.provider == "lab-template"
        assert custom_node.role == "direct"
        assert custom_node.user == "alice"
        assert custom_node.port == 30022
        assert custom_node.auth_type == "key"
        assert custom_node.identity_file == "~/.ssh/alice_key"
        assert custom_node.password_env_var is None
        assert custom_node.proxy_jump == "alice-jump.internal"
        assert custom_node.extra_ssh_opts == ["-o", "ForwardAgent=yes"]
        assert custom_node.workdir == "/home/alice/exp"
        assert custom_node.tags == ["custom-tag"]
        assert custom_node.cost_policy.hourly_rate == 9.9
        assert custom_node.cost_policy.currency == "CNY"
        assert custom_node.cost_policy.billing_mode == "per_instance"
        assert custom_node.cost_policy.stopped_storage_hourly_rate == 0.5
        assert custom_node.cost_policy.budget_limit == 120.0
        assert custom_node.lifecycle.idle_gpu_util_threshold == 2.0
        assert custom_node.lifecycle.idle_timeout_minutes == 45
        assert custom_node.lifecycle.auto_shutdown_on_idle is False
        assert custom_node.lifecycle.shutdown_command == "echo noop"


class TestPropagateToNodes:
    def test_propagate_to_nodes_selective_batch_overwrite(self, tmp_path: Path) -> None:
        prov_reg = ProviderRegistry(tmp_path)
        node_reg = NodeRegistry(tmp_path)

        prov_reg.upsert_provider(
            ProviderProfile(
                provider_id="autodl",
                display_name="AutoDL",
                builtin=True,
                category="rental",
                form_mode="rental_password",
                host_patterns=["*.seetacloud.com", "*autodl*"],
                default_user="autodl_admin",
                default_port=2200,
                default_workdir="/root/autodl-new",
                default_currency="CNY",
                default_billing_mode="per_gpu",
                default_hourly_rate=2.8,
                default_stopped_storage_hourly_rate=0.08,
                default_idle_timeout_minutes=10,
                default_auto_shutdown_on_idle=True,
                default_shutdown_command="shutdown -h now",
            )
        )

        n1 = node_reg.upsert_node(
            ComputeNode(
                node_id="autodl-1",
                host="connect.westb.seetacloud.com",
                user="root",
                port=38122,
                provider="autodl",
                workdir="/root/autodl-tmp/old",
                cost_policy=CostPolicy(hourly_rate=1.5, currency="CNY", budget_limit=88.0),
            )
        )
        n2 = node_reg.upsert_node(
            ComputeNode(
                node_id="runpod-1",
                host="pod.ssh.runpod.io",
                user="root",
                port=22111,
                provider="runpod",
                workdir="/workspace",
                cost_policy=CostPolicy(hourly_rate=0.44, currency="USD"),
            )
        )
        assert n1.node_id == "autodl-1" and n2.node_id == "runpod-1"

        # Default propagation: overwrite_cost=True, overwrite_lifecycle=True, overwrite_connection=False, overwrite_workdir=False
        updated = prov_reg.propagate_to_nodes("autodl", node_reg)
        assert [n.node_id for n in updated] == ["autodl-1"]

        after_default = node_reg.get_node("autodl-1")
        assert after_default.cost_policy.hourly_rate == 2.8
        assert after_default.cost_policy.billing_mode == "per_gpu"
        assert after_default.cost_policy.stopped_storage_hourly_rate == 0.08
        assert after_default.cost_policy.budget_limit == 88.0  # per-node budget preserved
        assert after_default.lifecycle.auto_shutdown_on_idle is True
        assert after_default.lifecycle.idle_timeout_minutes == 10
        # Connection and workdir NOT overwritten yet
        assert after_default.user == "root"
        assert after_default.port == 38122
        assert after_default.workdir == "/root/autodl-tmp/old"

        # Unrelated provider node untouched
        assert node_reg.get_node("runpod-1").cost_policy.hourly_rate == 0.44

        # Full propagation with overwrite_connection=True and overwrite_workdir=True
        prov_reg.propagate_to_nodes(
            "autodl",
            node_reg,
            overwrite_cost=True,
            overwrite_lifecycle=True,
            overwrite_connection=True,
            overwrite_workdir=True,
        )
        after_full = node_reg.get_node("autodl-1")
        assert after_full.user == "autodl_admin"
        assert after_full.port == 2200
        assert after_full.workdir == "/root/autodl-new"


class TestCostLedgerProviderSummaryAndBudgets:
    def test_summarize_by_provider_and_provider_budget_alerts(self, tmp_path: Path) -> None:
        prov_reg = ProviderRegistry(tmp_path)
        ledger = CostLedger(tmp_path)

        # autodl: budget 100 CNY -> spend 85 CNY -> 85% -> warn
        autodl_prof = prov_reg.get_provider("autodl")
        autodl_prof.provider_budget_limit = 100.0
        prov_reg.upsert_provider(autodl_prof)

        # runpod: budget 50 USD -> spend 60 USD -> 120% -> critical
        runpod_prof = prov_reg.get_provider("runpod")
        runpod_prof.provider_budget_limit = 50.0
        prov_reg.upsert_provider(runpod_prof)

        # aliyun-pai: budget 200 CNY -> spend 30 CNY -> 15% -> no alert
        prov_reg.upsert_provider(
            ProviderProfile(
                provider_id="aliyun-pai",
                display_name="Aliyun PAI",
                category="cloud",
                default_currency="CNY",
                provider_budget_limit=200.0,
            )
        )

        n_autodl_1 = ComputeNode(
            node_id="autodl-1",
            host="connect.westb.seetacloud.com",
            provider="autodl",
            cost_policy=CostPolicy(hourly_rate=10.0, currency="CNY", billing_mode="per_instance"),
        )
        n_autodl_2 = ComputeNode(
            node_id="autodl-2",
            host="connect.east.seetacloud.com",
            provider="autodl",
            cost_policy=CostPolicy(hourly_rate=5.0, currency="CNY", billing_mode="per_instance"),
        )
        n_runpod = ComputeNode(
            node_id="runpod-1",
            host="pod.ssh.runpod.io",
            provider="runpod",
            cost_policy=CostPolicy(hourly_rate=15.0, currency="USD", billing_mode="per_instance"),
        )
        n_pai = ComputeNode(
            node_id="pai-1",
            host="dsw.pai.aliyuncs.com",
            provider="aliyun-pai",
            cost_policy=CostPolicy(hourly_rate=15.0, currency="CNY", billing_mode="per_instance"),
        )

        # autodl-1: 6h active/open at 10 CNY/hr = 60 CNY (with 1h idle = 10 CNY idle, 50 CNY active)
        ledger.start_session(n_autodl_1, project="llm", started_at=1000.0)
        ledger.record_telemetry_sample("autodl-1", is_idle=True, elapsed_seconds=3600.0)

        # autodl-2: 5h closed at 5 CNY/hr = 25 CNY (total autodl = 85 CNY, current burn = 10 CNY/hr)
        s_a2 = ledger.start_session(n_autodl_2, project="llm", started_at=1000.0)
        ledger.stop_session(session_id=s_a2.session_id, ended_at=1000.0 + 5.0 * 3600.0)

        # runpod-1: 4h open at 15 USD/hr = 60 USD (120% of 50 USD -> critical)
        ledger.start_session(n_runpod, project="llm", started_at=1000.0 + 2.0 * 3600.0)

        # pai-1: 2h closed at 15 CNY/hr = 30 CNY (15% of 200 CNY -> ok)
        s_pai = ledger.start_session(n_pai, project="llm", started_at=1000.0)
        ledger.stop_session(session_id=s_pai.session_id, ended_at=1000.0 + 2.0 * 3600.0)

        now_ts = 1000.0 + 6.0 * 3600.0
        summary = ledger.summarize(
            nodes=[n_autodl_1, n_autodl_2, n_runpod, n_pai],
            providers=prov_reg.list_providers(),
            now_ts=now_ts,
        )

        by_prov = summary["by_provider"]
        assert by_prov["autodl"]["CNY"]["total_cost"] == 85.0
        assert by_prov["autodl"]["CNY"]["active_cost"] == 75.0
        assert by_prov["autodl"]["CNY"]["idle_cost"] == 10.0
        assert by_prov["autodl"]["CNY"]["current_burn_rate_per_hour"] == 10.0

        assert by_prov["runpod"]["USD"]["total_cost"] == 60.0
        assert by_prov["runpod"]["USD"]["current_burn_rate_per_hour"] == 15.0

        assert by_prov["aliyun-pai"]["CNY"]["total_cost"] == 30.0
        assert by_prov["aliyun-pai"]["CNY"]["current_burn_rate_per_hour"] == 0.0

        alerts = {a["provider_id"]: a for a in summary["provider_budget_alerts"]}
        assert set(alerts.keys()) == {"autodl", "runpod"}

        assert alerts["autodl"]["display_name"] == "AutoDL"
        assert alerts["autodl"]["currency"] == "CNY"
        assert alerts["autodl"]["spent"] == 85.0
        assert alerts["autodl"]["budget_limit"] == 100.0
        assert alerts["autodl"]["pct"] == 85.0
        assert alerts["autodl"]["severity"] == "warn"

        assert alerts["runpod"]["display_name"] == "RunPod"
        assert alerts["runpod"]["currency"] == "USD"
        assert alerts["runpod"]["spent"] == 60.0
        assert alerts["runpod"]["budget_limit"] == 50.0
        assert alerts["runpod"]["pct"] == 120.0
        assert alerts["runpod"]["severity"] == "critical"
