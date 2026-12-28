"""FastMCP stdio server & MCP App UI backend for Octopus Cloud Compute."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

from octopus.bridge import DEFAULT_BRIDGE_PORT, BridgeServer, _slug_env_suffix, upsert_env_secret
from octopus.colab import is_colab_cli_node, stop_colab_session
from octopus.cost import GPU_PRICE_CATALOG, CostLedger, estimate_cost, suggest_gpu_rate
from octopus import sources
from octopus.jobs import JobManager
from octopus.models import (
    is_compshare_node,
    ComputeNode,
    CostPolicy,
    LifecyclePolicy,
    NodeTelemetry,
    ProviderProfile,
    SlurmJobSpec,
    StorageProfile,
)
from octopus.providers import (
    BUILTIN_PROVIDERS,
    ProviderRegistry,
    inspect_ssh_command_explicit_fields,
)
from octopus.registry import NodeRegistry
from octopus.ssh_parser import parse_ssh_command
from octopus.storage import CloudStorageBridge, StorageRegistry
from octopus.sync import sync_files
from octopus.telemetry import evaluate_idle_lifecycle, pick_idle_gpus, probe_fleet, probe_node
from octopus.transport import SSHTransport
from octopus.workspace import (
    WorkspaceContext,
    check_cooperative_action,
    filter_visible_resources,
    generate_mcp_client_configs,
    should_skip_foreign_idle_shutdown,
    stamp_ownership,
)

APP_URI = "ui://octopus/dashboard.html"

INLINE_META: dict[str, Any] = {"ui": {"resourceUri": APP_URI}}
PANE_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "Octopus Compute"},
            {"type": "global", "title": "Octopus Compute"},
        ]
    },
}
APP_ONLY_META: dict[str, Any] = {"ui": {"visibility": ["app"]}}


class OctopusContext:
    def __init__(
        self,
        data_dir: str | Path,
        env_path: str | Path = "~/.env",
        runner: Any = None,
        bridge_port: int = DEFAULT_BRIDGE_PORT,
        start_bridge: bool = True,
        workspace_context: WorkspaceContext | None = None,
        agent_id: str | None = None,
        workspace_mode: str | None = None,
        workspace_id: str | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.env_path = Path(env_path).expanduser()
        self.workspace = workspace_context or WorkspaceContext.from_env_and_args(
            agent_id=agent_id,
            workspace_mode=workspace_mode,
            workspace_id=workspace_id,
        )
        self.plugin_root = Path(__file__).resolve().parent.parent
        self.registry = NodeRegistry(self.data_dir)
        self.providers = ProviderRegistry(self.data_dir)
        self.runner = runner or SSHTransport(self.data_dir, env_path=self.env_path)
        self.ledger = CostLedger(self.data_dir)
        self.jobs = JobManager(self.data_dir)
        self.storage_registry = StorageRegistry(self.data_dir)
        self.storage = CloudStorageBridge(self.storage_registry, env_path=self.env_path)
        self.bridge = BridgeServer(
            data_dir=self.data_dir,
            registry=self.registry,
            ledger=self.ledger,
            env_path=self.env_path,
            port=bridge_port,
            provider_registry=self.providers,
            dashboard_provider=self.build_dashboard_state,
        )
        if start_bridge:
            self.bridge.start_in_thread()

        self.latest_telemetry: dict[str, NodeTelemetry] = {}
        self.idle_since_map: dict[str, float | None] = {}
        self.last_probe_ts: dict[str, float] = {}
        self.latest_slurm_jobs: list[dict[str, Any]] = []

    @property
    def slurm(self):
        return sources.require("slurm").SlurmClient()

    def record_probe_and_lifecycle(self, node: ComputeNode, tel: NodeTelemetry) -> dict[str, Any]:
        now = time.time()
        prev_ts = self.last_probe_ts.get(node.node_id)
        self.latest_telemetry[node.node_id] = tel
        self.last_probe_ts[node.node_id] = now

        eval_res = evaluate_idle_lifecycle(
            node,
            tel,
            idle_since_ts=self.idle_since_map.get(node.node_id),
            now_ts=now,
        )
        if should_skip_foreign_idle_shutdown(node, self.workspace):
            eval_res["should_shutdown"] = False
            eval_res["alert"] = False
            eval_res["reason"] = f"foreign/unclaimed node skipped by workspace '{self.workspace.workspace_id}'"
        self.idle_since_map[node.node_id] = eval_res.get("idle_since")

        if prev_ts is not None and tel.reachable:
            elapsed = max(0.0, min(1800.0, now - prev_ts))
            self.ledger.record_telemetry_sample(node.node_id, bool(eval_res["is_idle"]), elapsed)
        return eval_res

    def build_mcp_configs(self) -> dict[str, str]:
        return generate_mcp_client_configs(
            plugin_root=self.plugin_root,
            data_dir=self.data_dir,
            agent_id=self.workspace.agent_id,
            workspace_mode=self.workspace.workspace_mode,
            workspace_id=self.workspace.workspace_id,
        )

    def build_dashboard_state(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        all_nodes = self.registry.list_nodes()
        nodes = filter_visible_resources(all_nodes, self.workspace)
        visible_node_ids = {n.node_id for n in nodes}
        providers_list = self.providers.list_providers()
        idle_alerts = []
        for n in nodes:
            tel = self.latest_telemetry.get(n.node_id)
            if tel is not None:
                alert_ev = evaluate_idle_lifecycle(n, tel, idle_since_ts=self.idle_since_map.get(n.node_id))
                if should_skip_foreign_idle_shutdown(n, self.workspace):
                    alert_ev["should_shutdown"] = False
                    alert_ev["alert"] = False
                idle_alerts.append(alert_ev)
        visible_jobs = filter_visible_resources(self.jobs.list_jobs(), self.workspace)
        visible_storage = filter_visible_resources(self.storage_registry.list_profiles(), self.workspace)
        payload: dict[str, Any] = {
            "nodes": [n.to_dict() for n in nodes],
            "providers": [p.to_dict() for p in providers_list],
            "telemetry": {k: v.to_dict() for k, v in self.latest_telemetry.items() if k in visible_node_ids},
            "jobs": [j.to_dict() for j in visible_jobs],
            "cost": self.ledger.summarize(nodes=nodes, providers=providers_list),
            "catalog": GPU_PRICE_CATALOG,
            "storage_profiles": [p.to_dict() for p in visible_storage],
            "tunnels": self.runner.list_tunnels() if hasattr(self.runner, "list_tunnels") else [],
            "slurm_jobs": self.latest_slurm_jobs,
            "idle_alerts": idle_alerts,
            "workspace": self.workspace.to_dict(),
            "mcp_configs": self.build_mcp_configs(),
            "advisory_conflict": None,
            "bridge": self.bridge.info(),
        }
        if extra:
            payload.update(extra)
        return payload


def _tool_result(summary_text: str, structured: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=summary_text)],
        structuredContent=structured,
    )


def _load_dashboard_html() -> str:
    env_override = os.environ.get("OCTOPUS_APP_HTML")
    if env_override and Path(env_override).exists():
        return Path(env_override).read_text(encoding="utf-8")
    dist_path = Path(__file__).resolve().parent.parent / "ui" / "dist" / "dashboard.html"
    if dist_path.exists():
        return dist_path.read_text(encoding="utf-8")
    return "<!DOCTYPE html><html><body><h3>Octopus UI bundle missing. Run npm run build in ui/.</h3></body></html>"


def create_octopus_server(
    data_dir: str | Path | None = None,
    env_path: str | Path = "~/.env",
    runner: Any = None,
    bridge_port: int | None = None,
    start_bridge: bool = True,
    agent_id: str | None = None,
    workspace_mode: str | None = None,
    workspace_id: str | None = None,
) -> tuple[FastMCP, OctopusContext]:
    resolved_data = Path(data_dir or os.environ.get("OCTOPUS_DATA_DIR") or "~/.octopus").expanduser()
    resolved_port = bridge_port if bridge_port is not None else int(os.environ.get("OCTOPUS_BRIDGE_PORT", str(DEFAULT_BRIDGE_PORT)))

    ctx = OctopusContext(
        data_dir=resolved_data,
        env_path=env_path,
        runner=runner,
        bridge_port=resolved_port,
        start_bridge=start_bridge,
        agent_id=agent_id,
        workspace_mode=workspace_mode,
        workspace_id=workspace_id,
    )

    mcp = FastMCP(
        "octopus",
        instructions=(
            "Octopus orchestrates remote SSH GPU servers, AutoDL/RunPod/Vast.ai containers, "
            "university Slurm clusters, WebDAV/rclone cloud-drive data staging, detached jobs, "
            "and real-time GPU cost accounting. Never place raw secrets in arguments; use password_env_var."
        ),
    )

    @mcp.resource(
        APP_URI,
        name="Octopus Cloud Compute Dashboard",
        mime_type="text/html;profile=mcp-app",
        meta={"ui": {"prefersBorder": False}},
    )
    def octopus_dashboard_html() -> str:
        return _load_dashboard_html()

    # ------------------------------------------------------------------
    # 1. Dashboard & Node Registry Tools
    # ------------------------------------------------------------------
    @mcp.tool(name="octopus_dashboard", title="Octopus Compute", meta=PANE_META)
    async def octopus_dashboard(probe: bool = False) -> CallToolResult:
        """Open or refresh the Octopus Cloud Compute & Cost Accounting dashboard in the side pane."""
        visible_nodes = filter_visible_resources(ctx.registry.list_nodes(), ctx.workspace)
        if probe and visible_nodes:
            tels = await probe_fleet(visible_nodes, ctx.runner)
            for n, t in zip(visible_nodes, tels):
                ctx.record_probe_and_lifecycle(n, t)
        state = ctx.build_dashboard_state()
        msg = (
            f"Octopus Dashboard: {len(state['nodes'])} nodes visible, "
            f"{len(state['jobs'])} jobs tracked, "
            f"{state['cost'].get('active_session_count', 0)} active billing session(s)."
        )
        return _tool_result(msg, state)

    @mcp.tool()
    def octopus_workspace_context(
        action: str = "get",
        workspace_mode: str | None = None,
        mode: str | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        include_public: bool | None = None,
        include_foreign: bool | None = None,
    ) -> dict[str, Any]:
        """Inspect or dynamically declare the active MCP cooperative workspace context (`public` vs `private`)."""
        eff_mode = workspace_mode if workspace_mode is not None else mode
        has_updates = any(
            v is not None
            for v in (eff_mode, workspace_id, agent_id, include_public, include_foreign)
        )
        if action.strip().lower() == "set" or has_updates:
            ctx.workspace.update(
                agent_id=agent_id,
                workspace_mode=eff_mode,
                workspace_id=workspace_id,
                include_public=include_public,
                include_foreign=include_foreign,
            )
        return {
            "ok": True,
            "workspace": ctx.workspace.to_dict(),
            "mcp_configs": ctx.build_mcp_configs(),
            "web_console_url": ctx.bridge.url,
        }

    @mcp.tool()
    def octopus_source_list() -> dict[str, Any]:
        """List local compute source plugins without loading vendor credentials."""
        return {"sources": sources.list_sources()}

    @mcp.tool()
    async def octopus_compshare_status() -> dict[str, Any]:
        """Inspect local CompShare CLI version and credential presence without contacting the cloud."""
        return await sources.require("compshare").status()

    @mcp.tool()
    async def octopus_compshare_instances() -> dict[str, Any]:
        """List CompShare account instances without credentials or connection details."""
        return {"instances": await sources.require("compshare").instances()}

    @mcp.tool()
    async def octopus_compshare_zones() -> dict[str, Any]:
        """List CompShare regions and zones."""
        return {"zones": await sources.require("compshare").zones()}

    @mcp.tool()
    async def octopus_compshare_images(region: str, zone: str) -> dict[str, Any]:
        """List platform images available for CompShare."""
        return {"images": await sources.require("compshare").images(region, zone)}

    @mcp.tool()
    async def octopus_compshare_capacity(region: str, zone: str, gpu: str, image: str) -> dict[str, Any]:
        """List available CompShare Postpay configurations with a 100 GiB data disk."""
        return {"specs": await sources.require("compshare").capacity(region, zone, gpu, image)}

    @mcp.tool()
    async def octopus_compshare_quote(
        region: str, zone: str, gpu: str, image: str, count: int, cpu: int,
        memory_gib: int, disk_gib: int = 100,
    ) -> dict[str, Any]:
        """Dry-run a Postpay quote for ONE CompShare instance with count GPUs. No purchase."""
        return await sources.require("compshare").quote(region, zone, gpu, image, count, cpu, memory_gib, disk_gib)

    @mcp.tool()
    def octopus_provider_list(category: str | None = None) -> dict[str, Any]:
        """List built-in and custom compute ProviderProfiles along with registered node counts per provider."""
        provs = ctx.providers.list_providers(category=category)
        all_nodes = ctx.registry.list_nodes()
        node_counts: dict[str, int] = {p.provider_id: 0 for p in provs}
        for n in all_nodes:
            if category is None or n.provider in node_counts:
                node_counts[n.provider] = node_counts.get(n.provider, 0) + 1
        return {
            "count": len(provs),
            "providers": [p.to_dict() for p in provs],
            "node_counts": node_counts,
        }

    @mcp.tool()
    def octopus_provider_upsert(
        provider_id: str,
        display_name: str = "",
        category: str | None = None,
        form_mode: str | None = None,
        host_patterns: list[str] | None = None,
        default_role: str | None = None,
        default_user: str | None = None,
        default_port: int | None = None,
        default_auth_type: str | None = None,
        default_identity_file: str | None = None,
        default_password_env_var: str | None = None,
        default_proxy_jump: str | None = None,
        extra_ssh_opts: list[str] | None = None,
        default_workdir: str | None = None,
        shared_fs_dir: str | None = None,
        default_setup_commands: list[str] | None = None,
        default_slurm_partition: str | None = None,
        default_slurm_account: str | None = None,
        default_slurm_qos: str | None = None,
        default_tags: list[str] | None = None,
        default_currency: str | None = None,
        default_billing_mode: str | None = None,
        default_hourly_rate: float | None = None,
        default_stopped_storage_hourly_rate: float | None = None,
        provider_budget_limit: float | None = None,
        default_idle_gpu_util_threshold: float | None = None,
        default_idle_timeout_minutes: int | None = None,
        default_auto_shutdown_on_idle: bool | None = None,
        default_shutdown_command: str | None = None,
        description: str | None = None,
        apply_to_existing_nodes: bool = False,
    ) -> dict[str, Any]:
        """Create a custom ProviderProfile (e.g. university Slurm cluster, enterprise GPU cloud) or override built-in provider defaults."""
        pid = provider_id.strip()
        if not pid:
            raise ValueError("provider_id must not be empty")

        if ctx.providers.has_provider(pid):
            prof = ctx.providers.get_provider(pid)
            if display_name.strip():
                prof.display_name = display_name.strip()
        else:
            eff_cat = (category or "rental").strip()
            inferred_mode = (
                "slurm_cluster"
                if eff_cat == "slurm"
                else ("direct_ssh" if eff_cat == "self_hosted" else "rental_password")
            )
            inferred_role = "slurm_login" if eff_cat == "slurm" else "direct"
            prof = ProviderProfile(
                provider_id=pid,
                display_name=display_name.strip() or pid,
                category=eff_cat,
                form_mode=inferred_mode,
                default_role=inferred_role,
            )

        if category is not None:
            prof.category = category
        if form_mode is not None:
            prof.form_mode = form_mode
        if host_patterns is not None:
            prof.host_patterns = list(host_patterns)
        if default_role is not None:
            prof.default_role = default_role
        if default_user is not None:
            prof.default_user = default_user
        if default_port is not None:
            prof.default_port = int(default_port)
        if default_auth_type is not None:
            prof.default_auth_type = default_auth_type
        if default_identity_file is not None:
            prof.default_identity_file = default_identity_file
        if default_password_env_var is not None:
            prof.default_password_env_var = default_password_env_var
            if default_auth_type is None and prof.default_auth_type == "key" and not prof.default_identity_file:
                prof.default_auth_type = "password_env"
        if default_proxy_jump is not None:
            prof.default_proxy_jump = default_proxy_jump
        if extra_ssh_opts is not None:
            prof.extra_ssh_opts = list(extra_ssh_opts)
        if default_workdir is not None:
            prof.default_workdir = default_workdir
        if shared_fs_dir is not None:
            prof.shared_fs_dir = shared_fs_dir
        if default_setup_commands is not None:
            prof.default_setup_commands = list(default_setup_commands)
        if default_slurm_partition is not None:
            prof.default_slurm_partition = default_slurm_partition
        if default_slurm_account is not None:
            prof.default_slurm_account = default_slurm_account
        if default_slurm_qos is not None:
            prof.default_slurm_qos = default_slurm_qos
        if default_tags is not None:
            prof.default_tags = list(default_tags)
        if default_currency is not None:
            prof.default_currency = default_currency.strip().upper()
        if default_billing_mode is not None:
            prof.default_billing_mode = default_billing_mode
        if default_hourly_rate is not None:
            prof.default_hourly_rate = float(default_hourly_rate)
        if default_stopped_storage_hourly_rate is not None:
            prof.default_stopped_storage_hourly_rate = float(default_stopped_storage_hourly_rate)
        if provider_budget_limit is not None:
            prof.provider_budget_limit = float(provider_budget_limit)
        if default_idle_gpu_util_threshold is not None:
            prof.default_idle_gpu_util_threshold = float(default_idle_gpu_util_threshold)
        if default_idle_timeout_minutes is not None:
            prof.default_idle_timeout_minutes = int(default_idle_timeout_minutes)
        if default_auto_shutdown_on_idle is not None:
            prof.default_auto_shutdown_on_idle = bool(default_auto_shutdown_on_idle)
        if default_shutdown_command is not None:
            prof.default_shutdown_command = default_shutdown_command
        if description is not None:
            prof.description = description

        saved = ctx.providers.upsert_provider(prof)
        updated_nodes = (
            ctx.providers.propagate_to_nodes(saved.provider_id, ctx.registry)
            if apply_to_existing_nodes
            else []
        )
        return {
            "ok": True,
            "provider": saved.to_dict(),
            "updated_nodes_count": len(updated_nodes),
            "updated_node_ids": [n.node_id for n in updated_nodes],
        }

    @mcp.tool()
    def octopus_provider_remove(provider_id: str) -> dict[str, Any]:
        """Delete a custom ProviderProfile or reset a built-in ProviderProfile back to factory defaults."""
        pid = provider_id.strip()
        is_builtin = pid in BUILTIN_PROVIDERS
        ok = ctx.providers.remove_provider(pid)
        res: dict[str, Any] = {"ok": ok, "provider_id": pid, "reset_builtin": is_builtin}
        if is_builtin:
            res["provider"] = ctx.providers.get_provider(pid).to_dict()
        return res

    @mcp.tool()
    def octopus_provider_apply(
        provider_id: str,
        overwrite_cost: bool = True,
        overwrite_lifecycle: bool = True,
        overwrite_connection: bool = False,
        overwrite_workdir: bool = False,
    ) -> dict[str, Any]:
        """Batch-propagate a ProviderProfile's cost, lifecycle, connection, or workdir defaults to existing matching nodes."""
        updated = ctx.providers.propagate_to_nodes(
            provider_id=provider_id,
            node_registry=ctx.registry,
            overwrite_cost=overwrite_cost,
            overwrite_lifecycle=overwrite_lifecycle,
            overwrite_connection=overwrite_connection,
            overwrite_workdir=overwrite_workdir,
        )
        return {
            "ok": True,
            "provider_id": provider_id,
            "updated_count": len(updated),
            "nodes": [n.to_dict() for n in updated],
        }

    @mcp.tool()
    def octopus_add_node(
        ssh_command: str = "",
        node_id: str | None = None,
        host: str = "",
        user: str = "",
        port: int = 22,
        auth_type: str = "",
        identity_file: str | None = None,
        password_env_var: str | None = None,
        proxy_jump: str | None = None,
        role: str = "",
        provider: str = "",
        workdir: str = "",
        tags: list[str] | None = None,
        hourly_rate: float | None = None,
        currency: str = "",
        billing_mode: str = "",
        stopped_storage_hourly_rate: float | None = None,
        budget_limit: float | None = None,
        auto_shutdown_on_idle: bool | None = None,
        idle_timeout_minutes: int | None = None,
        shutdown_command: str = "",
        visibility: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        """Register or update an SSH / AutoDL / RunPod / Vast.ai / Slurm / custom-provider compute node.

        Pass either `ssh_command` (e.g. 'ssh -p 38122 root@connect.westb.seetacloud.com') or explicit `host`/`port`/`user`.
        For CompShare pass provider="compshare" and the instance ID as host, without login details.
        Omitted fields automatically inherit from the matched or specified `ProviderProfile`.
        Never pass plaintext passwords; store secrets in ~/.env and pass `password_env_var`.
        """
        explicit_fields: set[str] = set()

        if ssh_command.strip():
            explicit_fields |= inspect_ssh_command_explicit_fields(ssh_command)
            node = parse_ssh_command(
                ssh_command,
                node_id=node_id,
                password_env_var=password_env_var,
                role=role.strip() or "direct",
                workdir=workdir.strip() or "~/workspace",
            )
            if user.strip():
                node.user = user.strip()
                explicit_fields.add("user")
            if port != 22:
                node.port = port
                explicit_fields.add("port")
            if identity_file:
                node.identity_file = identity_file
                explicit_fields.update({"identity_file", "auth_type"})
            if proxy_jump:
                node.proxy_jump = proxy_jump
                explicit_fields.add("proxy_jump")
        else:
            if not host.strip():
                raise ValueError("Provide either ssh_command or host.")
            node = ComputeNode(
                node_id=node_id or host.strip().replace(".", "-"),
                host=host.strip(),
            )
            if user.strip():
                node.user = user.strip()
                explicit_fields.add("user")
            if port != 22:
                node.port = port
                explicit_fields.add("port")
            if identity_file:
                node.identity_file = identity_file
                explicit_fields.add("identity_file")
            if proxy_jump:
                node.proxy_jump = proxy_jump
                explicit_fields.add("proxy_jump")

        if password_env_var:
            node.password_env_var = password_env_var
            node.auth_type = "password_env"
            explicit_fields.update({"password_env_var", "auth_type"})
        elif auth_type.strip():
            node.auth_type = auth_type.strip()
            explicit_fields.add("auth_type")
        elif identity_file:
            node.auth_type = "key"
            explicit_fields.add("auth_type")

        if role.strip():
            norm_role = "direct" if role.strip() == "worker" else role.strip()
            node.role = norm_role
            explicit_fields.add("role")
        if workdir.strip():
            node.workdir = workdir.strip()
            explicit_fields.add("workdir")
        if tags is not None:
            node.tags = list(tags)
            explicit_fields.add("tags")

        node.cost_policy = CostPolicy(budget_limit=budget_limit)
        if hourly_rate is not None:
            node.cost_policy.hourly_rate = float(hourly_rate)
            explicit_fields.add("hourly_rate")
        if currency.strip():
            node.cost_policy.currency = currency.strip().upper()
            explicit_fields.add("currency")
        if billing_mode.strip():
            node.cost_policy.billing_mode = billing_mode.strip()
            explicit_fields.add("billing_mode")
        if stopped_storage_hourly_rate is not None:
            node.cost_policy.stopped_storage_hourly_rate = float(stopped_storage_hourly_rate)
            explicit_fields.add("stopped_storage_hourly_rate")

        node.lifecycle = LifecyclePolicy()
        if idle_timeout_minutes is not None:
            node.lifecycle.idle_timeout_minutes = int(idle_timeout_minutes)
            explicit_fields.add("idle_timeout_minutes")
        if auto_shutdown_on_idle is not None:
            node.lifecycle.auto_shutdown_on_idle = bool(auto_shutdown_on_idle)
            explicit_fields.add("auto_shutdown_on_idle")
        if shutdown_command.strip():
            node.lifecycle.shutdown_command = shutdown_command.strip()
            explicit_fields.add("shutdown_command")

        req_provider = provider.strip()
        if req_provider:
            explicit_fields.add("provider")
            target_pid = req_provider
        else:
            eff_role = node.role if "role" in explicit_fields else "direct"
            target_pid = ctx.providers.match_provider_for_host(node.host, role=eff_role)

        if ctx.providers.has_provider(target_pid):
            ctx.providers.apply_provider_defaults(
                node,
                explicit_fields=explicit_fields,
                provider_id=target_pid,
            )
        else:
            node.provider = target_pid

        try:
            existing_node = ctx.registry.get_node(node.node_id)
        except KeyError:
            existing_node = None

        if existing_node is not None:
            conflict = check_cooperative_action(
                existing_node,
                ctx.workspace,
                action="overwrite_node",
                target_id=node.node_id,
                active_jobs=ctx.jobs.list_jobs(node_id=node.node_id),
                force=force,
            )
            if conflict is not None:
                return {"ok": False, **conflict}

        vis_override = visibility.strip().lower() if visibility.strip() else None
        stamp_ownership(node, ctx.workspace, visibility_override=vis_override)

        saved = ctx.registry.upsert_node(node)
        return {"ok": True, "node": saved.to_dict()}

    @mcp.tool()
    def octopus_import_ssh_config(
        config_path: str = "~/.ssh/config",
        filter_aliases: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Batch-import concrete SSH hosts from ~/.ssh/config into the Octopus node registry with provider matching."""
        from octopus.ssh_parser import parse_ssh_config

        path = Path(config_path).expanduser()
        if not path.exists():
            return {"ok": True, "imported_count": 0, "nodes": [], "skipped_conflicts": []}

        parsed_nodes = parse_ssh_config(path.read_text(encoding="utf-8"))
        if filter_aliases is not None:
            allowed = set(filter_aliases)
            parsed_nodes = [
                n for n in parsed_nodes if n.ssh_config_alias in allowed or n.node_id in allowed
            ]

        enriched: list[ComputeNode] = []
        skipped_conflicts: list[dict[str, Any]] = []
        for node in parsed_nodes:
            try:
                existing_node = ctx.registry.get_node(node.node_id)
            except KeyError:
                existing_node = None

            if existing_node is not None:
                conflict = check_cooperative_action(
                    existing_node,
                    ctx.workspace,
                    action="import_ssh_config_overwrite",
                    target_id=node.node_id,
                    active_jobs=ctx.jobs.list_jobs(node_id=node.node_id),
                    force=force,
                )
                if conflict is not None:
                    skipped_conflicts.append(conflict)
                    continue

            explicit_fields: set[str] = {"auth_type", "password_env_var"}
            if node.user != "root":
                explicit_fields.add("user")
            if node.port != 22:
                explicit_fields.add("port")
            if node.identity_file:
                explicit_fields.add("identity_file")
            if node.proxy_jump:
                explicit_fields.add("proxy_jump")

            matched_pid = ctx.providers.match_provider_for_host(node.host, role=node.role)
            if ctx.providers.has_provider(matched_pid):
                ctx.providers.apply_provider_defaults(
                    node,
                    explicit_fields=explicit_fields,
                    provider_id=matched_pid,
                )
            node.auth_type = "ssh_config"
            stamp_ownership(node, ctx.workspace)
            enriched.append(ctx.registry.upsert_node(node))

        return {
            "ok": True,
            "imported_count": len(enriched),
            "nodes": [n.to_dict() for n in enriched],
            "skipped_conflicts": skipped_conflicts,
        }

    @mcp.tool()
    def octopus_list_nodes(
        tag: str | None = None,
        role: str | None = None,
        provider: str | None = None,
        include_public: bool | None = None,
        include_foreign: bool | None = None,
    ) -> dict[str, Any]:
        """List registered Octopus compute nodes scoped to the active `public`/`private` workspace."""
        raw_nodes = ctx.registry.list_nodes(tag=tag, role=role, provider=provider)
        nodes = filter_visible_resources(
            raw_nodes,
            ctx.workspace,
            include_public=include_public,
            include_foreign=include_foreign,
        )
        return {
            "count": len(nodes),
            "nodes": [n.to_dict() for n in nodes],
            "workspace": ctx.workspace.to_dict(),
            "bridge_url": ctx.bridge.url,
        }

    @mcp.tool()
    def octopus_remove_node(node_id: str, force: bool = False) -> dict[str, Any]:
        """Remove a compute node from the Octopus registry (respecting cooperative multi-agent ownership unless force=True)."""
        try:
            existing = ctx.registry.get_node(node_id)
        except KeyError:
            return {"ok": False, "node_id": node_id}
        conflict = check_cooperative_action(
            existing,
            ctx.workspace,
            action="remove_node",
            target_id=node_id,
            active_jobs=ctx.jobs.list_jobs(node_id=node_id),
            force=force,
        )
        if conflict is not None:
            return {"ok": False, **conflict}
        removed = ctx.registry.remove_node(node_id)
        return {"ok": removed, "node_id": node_id}

    @mcp.tool()
    def octopus_bridge_info() -> dict[str, Any]:
        """Return local 127.0.0.1 HTTP bridge URL, port, and token file path for pairing the Octopus Browser Extension."""
        tok_path = str(ctx.data_dir / "bridge_token")
        return {
            "url": ctx.bridge.url,
            "port": ctx.bridge.port,
            "running": ctx.bridge.running or ctx.bridge.running_externally,
            "token_file": tok_path,
            "instructions": (
                f"Open Chrome/Edge -> Load Unpacked `browser-extension/` -> "
                f"Copy the pairing token from `{tok_path}` or the Octopus Side-Pane UI."
            ),
        }

    # ------------------------------------------------------------------
    # 2. GPU Telemetry & Lifecycle Protection
    # ------------------------------------------------------------------
    @mcp.tool()
    async def octopus_probe_gpus(
        node_id: str | None = None,
        need_gpus: int = 1,
        min_free_mib: float = 4096.0,
        include_public: bool | None = None,
        include_foreign: bool | None = None,
    ) -> dict[str, Any]:
        """Probe NVIDIA GPUs (`nvidia-smi`), VRAM, utilization, CPU/RAM/disk, and idle-burn status across one node or the visible workspace fleet."""
        if node_id:
            nodes = [ctx.registry.get_node(node_id)]
        else:
            nodes = filter_visible_resources(
                ctx.registry.list_nodes(),
                ctx.workspace,
                include_public=include_public,
                include_foreign=include_foreign,
            )

        if not nodes:
            return {"nodes_probed": 0, "results": []}

        tels = await probe_fleet(nodes, ctx.runner)
        results = []
        for n, tel in zip(nodes, tels):
            lifecycle_eval = ctx.record_probe_and_lifecycle(n, tel)
            idle_picks = pick_idle_gpus(tel, count=need_gpus, min_free_mib=min_free_mib) if tel.reachable else []
            results.append(
                {
                    "node_id": n.node_id,
                    "provider": n.provider,
                    "telemetry": tel.to_dict(),
                    "recommended_idle_gpus": idle_picks,
                    "lifecycle": lifecycle_eval,
                }
            )
        return {"nodes_probed": len(results), "results": results}

    @mcp.tool()
    async def octopus_shutdown_node(
        node_id: str,
        keep_storage_billing: bool = False,
        execute_remote_shutdown: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Stop active compute billing and execute the node's shutdown/release hook (respecting cooperative ownership unless force=True)."""
        node = ctx.registry.get_node(node_id)
        if execute_remote_shutdown and is_colab_cli_node(node):
            sources.require("colab")
        if is_compshare_node(node):
            raise ValueError("Use octopus-cli compshare stop NODE to preview a verified shutdown")
        conflict = check_cooperative_action(
            node,
            ctx.workspace,
            action="shutdown_node",
            target_id=node_id,
            active_jobs=ctx.jobs.list_jobs(node_id=node_id),
            force=force,
        )
        if conflict is not None:
            return {"ok": False, **conflict}
        closed_or_switched = []
        if keep_storage_billing and node.cost_policy.stopped_storage_hourly_rate > 0:
            for s in ctx.ledger.list_sessions(active_only=True):
                if s.node_id == node_id and s.state == "active":
                    closed_or_switched.append(ctx.ledger.switch_to_stopped_storage(s.session_id).to_dict())
        else:
            closed_or_switched = [s.to_dict() for s in ctx.ledger.stop_session(node_id=node_id)]

        remote_res = None
        if execute_remote_shutdown and node.lifecycle.shutdown_command:
            res = await ctx.runner.run(node, node.lifecycle.shutdown_command, timeout=15.0)
            remote_res = res.to_dict()

        hook_output = None
        if node.lifecycle.local_release_hook:
            proc = subprocess.run(
                node.lifecycle.local_release_hook,
                shell=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            hook_output = {"exit_code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
        elif execute_remote_shutdown and is_colab_cli_node(node):
            hook_output = stop_colab_session(node)

        return {
            "ok": True,
            "node_id": node_id,
            "billing_updates": closed_or_switched,
            "remote_shutdown": remote_res,
            "local_release_hook": hook_output,
        }

    # ------------------------------------------------------------------
    # 3. Remote Execution, Multi-Node Parallelism & Tunnels
    # ------------------------------------------------------------------
    @mcp.tool()
    async def octopus_exec(
        node_id: str,
        command: str,
        workdir: str | None = None,
        timeout: float = 60.0,
        env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Execute a short-lived shell command (< 2 min) on a remote SSH node. For training jobs, use octopus_launch_job."""
        node = ctx.registry.get_node(node_id)
        target_dir = workdir or node.workdir
        full_cmd = command
        if target_dir:
            expanded = f"$HOME/{target_dir[2:]}" if target_dir.startswith("~/") else target_dir
            full_cmd = f'mkdir -p "{expanded}" && cd "{expanded}" && {command}'
        res = await ctx.runner.run(node, full_cmd, timeout=timeout, env=env)
        return res.to_dict()

    @mcp.tool()
    async def octopus_exec_parallel(
        command: str = "",
        per_node_commands: dict[str, str] | None = None,
        node_ids: list[str] | None = None,
        timeout: float = 60.0,
        max_concurrency: int = 8,
    ) -> dict[str, Any]:
        """Run a broadcast command or per-node command map concurrently across multiple SSH nodes."""
        if per_node_commands:
            nodes = [ctx.registry.get_node(nid) for nid in per_node_commands]
            cmd_arg: str | dict[str, str] = per_node_commands
        else:
            if not command.strip():
                raise ValueError("Provide either command or per_node_commands.")
            if node_ids:
                nodes = [ctx.registry.get_node(nid) for nid in node_ids]
            else:
                nodes = filter_visible_resources(ctx.registry.list_nodes(role="direct"), ctx.workspace)
            cmd_arg = command

        results = await ctx.runner.run_parallel(nodes, cmd_arg, timeout=timeout, max_concurrency=max_concurrency)
        return {
            "count": len(results),
            "all_succeeded": all(r.exit_code == 0 and not r.timed_out for r in results),
            "results": [r.to_dict() for r in results],
        }

    @mcp.tool()
    def octopus_tunnel(
        action: str = "list",
        node_id: str = "",
        local_port: int = 6006,
        remote_port: int = 6006,
        remote_host: str = "127.0.0.1",
        tunnel_id: str = "",
    ) -> dict[str, Any]:
        """Manage local SSH port-forwarding tunnels (`start`, `list`, `stop`) for TensorBoard, Jupyter, or inference servers."""
        if action == "list":
            return {"tunnels": ctx.runner.list_tunnels()}
        if action == "start":
            node = ctx.registry.get_node(node_id)
            info = ctx.runner.start_tunnel(node, local_port=local_port, remote_port=remote_port, remote_host=remote_host)
            return {"ok": True, "tunnel": info}
        if action == "stop":
            ok = ctx.runner.stop_tunnel(tunnel_id)
            return {"ok": ok, "tunnel_id": tunnel_id}
        raise ValueError(f"Unsupported tunnel action: {action}")

    # ------------------------------------------------------------------
    # 4. Detached Background Jobs (`tmux` / `nohup`) & Parallel Dispatch
    # ------------------------------------------------------------------
    @mcp.tool()
    async def octopus_launch_job(
        node_id: str,
        command: str,
        name: str = "",
        workdir: str | None = None,
        gpu_indices: list[int] | None = None,
        env_vars: dict[str, str] | None = None,
        project: str = "default",
        experiment: str = "",
        auto_shutdown: bool = False,
        start_billing: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Launch a disconnect-safe detached background job (`tmux` with `nohup` fallback) and optionally start GPU cost tracking."""
        node = ctx.registry.get_node(node_id)
        if auto_shutdown:
            conflict = check_cooperative_action(
                node,
                ctx.workspace,
                action="launch_job_auto_shutdown",
                target_id=node_id,
                active_jobs=ctx.jobs.list_jobs(node_id=node_id),
                force=force,
            )
            if conflict is not None:
                return {"ok": False, **conflict}
        job = await ctx.jobs.launch_job(
            node=node,
            runner=ctx.runner,
            command=command,
            name=name or command[:36],
            workdir=workdir,
            gpu_indices=gpu_indices,
            env_vars=env_vars,
            project=project,
            experiment=experiment,
            auto_shutdown=auto_shutdown,
            owner_agent=ctx.workspace.agent_id,
            workspace_id=ctx.workspace.workspace_id,
            visibility=ctx.workspace.workspace_mode,
        )
        stamp_ownership(job, ctx.workspace)
        ctx.jobs.upsert_job(job)
        billing_sess = None
        if start_billing and node.cost_policy.hourly_rate > 0:
            active_for_node = [s for s in ctx.ledger.list_sessions(active_only=True) if s.node_id == node_id]
            if not active_for_node:
                gpu_cnt = len(gpu_indices) if gpu_indices else 1
                billing_sess = ctx.ledger.start_session(
                    node,
                    project=project,
                    experiment=experiment,
                    job_id=job.job_id,
                    gpu_count=gpu_cnt,
                    owner_agent=ctx.workspace.agent_id,
                    workspace_id=ctx.workspace.workspace_id,
                    visibility=ctx.workspace.workspace_mode,
                ).to_dict()
        return {"ok": True, "job": job.to_dict(), "billing_session": billing_sess}

    @mcp.tool()
    async def octopus_launch_parallel_jobs(
        jobs_spec: list[dict[str, Any]],
        project: str = "default",
        start_billing: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Concurrently launch multiple detached ablation/training jobs across multiple SSH nodes/GPUs.

        Each item in `jobs_spec`: `{"node_id": str, "command": str, "name"?: str, "workdir"?: str, "gpu_indices"?: list[int], "experiment"?: str, "auto_shutdown"?: bool}`.
        """
        targets = []
        for item in jobs_spec:
            node = ctx.registry.get_node(item["node_id"])
            want_shutdown = bool(item.get("auto_shutdown", False))
            if want_shutdown:
                conflict = check_cooperative_action(
                    node,
                    ctx.workspace,
                    action="launch_parallel_job_auto_shutdown",
                    target_id=node.node_id,
                    active_jobs=ctx.jobs.list_jobs(node_id=node.node_id),
                    force=force,
                )
                if conflict is not None:
                    return {"ok": False, **conflict}
            targets.append(
                {
                    "node": node,
                    "command": item["command"],
                    "name": item.get("name", ""),
                    "workdir": item.get("workdir"),
                    "gpu_indices": item.get("gpu_indices"),
                    "env_vars": item.get("env_vars"),
                    "project": item.get("project", project),
                    "experiment": item.get("experiment", ""),
                    "auto_shutdown": want_shutdown,
                    "owner_agent": ctx.workspace.agent_id,
                    "workspace_id": ctx.workspace.workspace_id,
                    "visibility": ctx.workspace.workspace_mode,
                }
            )
        launched = await ctx.jobs.launch_parallel_jobs(targets, ctx.runner)
        for job in launched:
            stamp_ownership(job, ctx.workspace)
            ctx.jobs.upsert_job(job)
        started_sessions = []
        if start_billing:
            active_nodes = {s.node_id for s in ctx.ledger.list_sessions(active_only=True)}
            for job in launched:
                node = ctx.registry.get_node(job.node_id)
                if node.cost_policy.hourly_rate > 0 and node.node_id not in active_nodes:
                    sess = ctx.ledger.start_session(
                        node,
                        project=job.project,
                        experiment=job.experiment,
                        job_id=job.job_id,
                        gpu_count=len(job.gpu_indices) if job.gpu_indices else 1,
                        owner_agent=ctx.workspace.agent_id,
                        workspace_id=ctx.workspace.workspace_id,
                        visibility=ctx.workspace.workspace_mode,
                    )
                    active_nodes.add(node.node_id)
                    started_sessions.append(sess.to_dict())
        return {
            "ok": True,
            "launched_count": len(launched),
            "jobs": [j.to_dict() for j in launched],
            "billing_sessions_started": started_sessions,
        }

    @mcp.tool()
    async def octopus_job_status(
        job_id: str | None = None,
        node_id: str | None = None,
        refresh_running: bool = True,
        include_public: bool | None = None,
        include_foreign: bool | None = None,
    ) -> dict[str, Any]:
        """Check and refresh status (`running`, `succeeded`, `failed`, `stopped`) of detached remote jobs."""
        if job_id:
            j = ctx.jobs.get_job(job_id)
            if refresh_running:
                node = ctx.registry.get_node(j.node_id)
                j = await ctx.jobs.refresh_job(job_id, node, ctx.runner)
            return {"jobs": [j.to_dict()]}

        all_jobs = filter_visible_resources(
            ctx.jobs.list_jobs(node_id=node_id),
            ctx.workspace,
            include_public=include_public,
            include_foreign=include_foreign,
        )
        out = []
        for j in all_jobs:
            if refresh_running and j.status == "running":
                try:
                    node = ctx.registry.get_node(j.node_id)
                    j = await ctx.jobs.refresh_job(j.job_id, node, ctx.runner)
                except KeyError:
                    pass
            out.append(j.to_dict())
        return {"count": len(out), "jobs": out}

    @mcp.tool()
    async def octopus_job_logs(job_id: str, lines: int = 80) -> dict[str, Any]:
        """Tail the latest stdout/stderr lines of a detached remote job."""
        job = ctx.jobs.get_job(job_id)
        node = ctx.registry.get_node(job.node_id)
        text = await ctx.jobs.tail_logs(job_id, node, ctx.runner, lines=lines)
        return {"job_id": job_id, "node_id": job.node_id, "lines": lines, "logs": text}

    @mcp.tool()
    async def octopus_stop_job(job_id: str, force: bool = False) -> dict[str, Any]:
        """Stop/kill a running detached remote job (respecting cooperative ownership unless force=True)."""
        job = ctx.jobs.get_job(job_id)
        conflict = check_cooperative_action(
            job,
            ctx.workspace,
            action="stop_job",
            target_id=job_id,
            force=force,
        )
        if conflict is not None:
            return {"ok": False, **conflict}
        node = ctx.registry.get_node(job.node_id)
        updated = await ctx.jobs.stop_job(job_id, node, ctx.runner)
        return {"ok": True, "job": updated.to_dict()}

    # ------------------------------------------------------------------
    # 5. Incremental Sync & Cloud Storage (WebDAV / 网盘 rclone)
    # ------------------------------------------------------------------
    @mcp.tool()
    async def octopus_sync(
        node_id: str,
        local_path: str,
        remote_path: str,
        direction: str = "push",
        excludes: list[str] | None = None,
        delete: bool = False,
        dry_run: bool = False,
        timeout: float = 300.0,
    ) -> dict[str, Any]:
        """Incrementally sync files (`push` local->remote or `pull` remote->local) via rsync over SSH (with tar-over-SSH fallback)."""
        node = ctx.registry.get_node(node_id)
        return await sync_files(
            node=node,
            local_path=local_path,
            remote_path=remote_path,
            direction=direction,
            excludes=excludes,
            delete=delete,
            dry_run=dry_run,
            env_path=ctx.env_path,
            timeout=timeout,
        )

    @mcp.tool()
    def octopus_storage_add(
        profile_id: str,
        kind: str = "webdav",
        endpoint_url: str = "",
        username: str = "",
        password_env_var: str | None = None,
        rclone_remote: str = "",
        base_path: str = "/",
        notes: str = "",
    ) -> dict[str, Any]:
        """Register a WebDAV (Jianguoyun/Nextcloud/AList) or `rclone` cloud-drive (AliyunDrive/BaiduPCS/OneDrive/S3/OSS) profile."""
        prof = StorageProfile(
            profile_id=profile_id,
            kind=kind,
            endpoint_url=endpoint_url,
            username=username,
            password_env_var=password_env_var,
            rclone_remote=rclone_remote,
            base_path=base_path,
            notes=notes,
        )
        stamp_ownership(prof, ctx.workspace)
        saved = ctx.storage_registry.upsert_profile(prof)
        return {"ok": True, "profile": saved.to_dict()}

    @mcp.tool()
    def octopus_storage_list(
        include_public: bool | None = None,
        include_foreign: bool | None = None,
    ) -> dict[str, Any]:
        """List registered WebDAV and cloud-drive storage profiles scoped to the active workspace."""
        profs = filter_visible_resources(
            ctx.storage_registry.list_profiles(),
            ctx.workspace,
            include_public=include_public,
            include_foreign=include_foreign,
        )
        return {"profiles": [p.to_dict() for p in profs]}

    @mcp.tool()
    async def octopus_webdav_list(
        profile_id: str,
        dav_path: str = "/",
        node_id: str | None = None,
    ) -> dict[str, Any]:
        """List directory contents on a WebDAV server (either directly from a remote compute node or locally)."""
        node = ctx.registry.get_node(node_id) if node_id else None
        items = await ctx.storage.webdav_list(
            profile_id=profile_id,
            dav_path=dav_path,
            node=node,
            runner=ctx.runner if node else None,
        )
        return {"profile_id": profile_id, "dav_path": dav_path, "items": items}

    @mcp.tool()
    async def octopus_webdav_transfer(
        profile_id: str,
        node_id: str,
        direction: str,
        node_path: str,
        dav_path: str,
        timeout: float = 1800.0,
    ) -> dict[str, Any]:
        """Zero-dependency direct transfer (`upload` node->WebDAV or `download` WebDAV->node) bypassing local laptop bandwidth."""
        node = ctx.registry.get_node(node_id)
        return await ctx.storage.webdav_transfer(
            profile_id=profile_id,
            direction=direction,
            node_path=node_path,
            dav_path=dav_path,
            node=node,
            runner=ctx.runner,
            timeout=timeout,
        )

    @mcp.tool()
    async def octopus_rclone_transfer(
        profile_id: str,
        node_id: str,
        direction: str,
        node_path: str,
        cloud_path: str,
        mode: str = "copy",
        transfers: int = 8,
        timeout: float = 1800.0,
    ) -> dict[str, Any]:
        """Transfer datasets/checkpoints directly between a remote GPU node and an rclone cloud drive (`upload` or `download`)."""
        node = ctx.registry.get_node(node_id)
        res = await ctx.storage.rclone_transfer(
            profile_id=profile_id,
            direction=direction,
            node_path=node_path,
            cloud_path=cloud_path,
            node=node,
            runner=ctx.runner,
            mode=mode,
            transfers=transfers,
            timeout=timeout,
        )
        return res.to_dict()

    # ------------------------------------------------------------------
    # 6. University / Lab Slurm Cluster Tools
    # ------------------------------------------------------------------
    @mcp.tool()
    async def octopus_slurm_partitions(node_id: str) -> dict[str, Any]:
        """List Slurm partitions, node availability, time limits, and GRES GPUs via `sinfo`."""
        node = ctx.registry.get_node(node_id)
        parts = await ctx.slurm.partitions(node, ctx.runner)
        return {"node_id": node_id, "partitions": parts}

    @mcp.tool()
    async def octopus_slurm_submit(
        node_id: str,
        job_name: str,
        command: str,
        partition: str = "",
        gpus: int = 1,
        gpu_type: str = "",
        nodes: int = 1,
        cpus_per_task: int = 8,
        mem: str = "32G",
        time_limit: str = "24:00:00",
        workdir: str = "",
        account: str = "",
        qos: str = "",
        setup_commands: list[str] | None = None,
    ) -> dict[str, Any]:
        """Generate an `#SBATCH` batch script and submit a GPU/CPU job to a Slurm login node."""
        node = ctx.registry.get_node(node_id)
        prof = ctx.providers.get_provider(node.provider) if ctx.providers.has_provider(node.provider) else None
        eff_partition = partition or (prof.default_slurm_partition if prof else "")
        eff_account = account or (prof.default_slurm_account if prof else "")
        eff_qos = qos or (prof.default_slurm_qos if prof else "")
        eff_setup = list(setup_commands) if setup_commands else (list(prof.default_setup_commands) if prof else [])
        eff_workdir = workdir or node.workdir or (prof.default_workdir if prof else "~/workspace")
        spec = SlurmJobSpec(
            job_name=job_name,
            command=command,
            partition=eff_partition,
            gpus=gpus,
            gpu_type=gpu_type,
            nodes=nodes,
            cpus_per_task=cpus_per_task,
            mem=mem,
            time_limit=time_limit,
            workdir=eff_workdir,
            account=eff_account,
            qos=eff_qos,
            setup_commands=eff_setup,
        )
        return await ctx.slurm.submit(node, ctx.runner, spec)

    @mcp.tool()
    async def octopus_slurm_queue(node_id: str, user: str | None = None) -> dict[str, Any]:
        """Inspect queued and running Slurm jobs via `squeue`."""
        node = ctx.registry.get_node(node_id)
        jobs = await ctx.slurm.queue(node, ctx.runner, user=user)
        ctx.latest_slurm_jobs = [j.to_dict() for j in jobs]
        return {"node_id": node_id, "jobs": ctx.latest_slurm_jobs}

    @mcp.tool()
    async def octopus_slurm_cancel(node_id: str, slurm_id: str) -> dict[str, Any]:
        """Cancel a Slurm job via `scancel`."""
        node = ctx.registry.get_node(node_id)
        res = await ctx.slurm.cancel(node, ctx.runner, slurm_id)
        return res.to_dict()

    @mcp.tool()
    async def octopus_slurm_accounting(node_id: str, slurm_ids: list[str] | None = None) -> dict[str, Any]:
        """Fetch completed Slurm job runtime, exit code, and allocated GPUs via `sacct`."""
        node = ctx.registry.get_node(node_id)
        rows = await ctx.slurm.accounting(node, ctx.runner, slurm_ids=slurm_ids)
        return {"node_id": node_id, "records": rows}

    # ------------------------------------------------------------------
    # 7. GPU Cost Accounting & Billing Ledger Tools
    # ------------------------------------------------------------------
    @mcp.tool()
    def octopus_cost_estimate(
        gpu_model: str = "RTX 4090",
        hourly_rate: float | None = None,
        duration_hours: float = 1.0,
        gpu_count: int = 1,
        billing_mode: str = "per_gpu",
        currency: str = "CNY",
        provider: str = "autodl",
        storage_hours: float = 0.0,
        stopped_storage_hourly_rate: float = 0.0,
    ) -> dict[str, Any]:
        """Estimate compute & storage cost before launching experiments, using market preset rates or a custom hourly rate."""
        if currency.strip().upper() in ("CNY", "USD"):
            suggestion = suggest_gpu_rate(gpu_model, currency=currency, provider=provider)
        else:
            suggestion = {
                "matched_model": None,
                "hourly_rate_per_gpu": float(hourly_rate or 0.0),
                "currency": currency.strip().upper(),
                "provider": provider,
                "vram_gb": None,
                "catalog_entry": None,
            }
        eff_rate = hourly_rate if hourly_rate is not None else float(suggestion["hourly_rate_per_gpu"])
        est = estimate_cost(
            hourly_rate=eff_rate,
            duration_hours=duration_hours,
            gpu_count=gpu_count,
            billing_mode=billing_mode,
            currency=currency,
            storage_hours=storage_hours,
            stopped_storage_hourly_rate=stopped_storage_hourly_rate,
        )
        return {"rate_source": suggestion, "estimate": est}

    @mcp.tool()
    def octopus_cost_start(
        node_id: str,
        project: str = "default",
        experiment: str = "",
        gpu_count: int = 1,
        notes: str = "",
    ) -> dict[str, Any]:
        """Start an active GPU cost billing session for a registered node."""
        node = ctx.registry.get_node(node_id)
        sess = ctx.ledger.start_session(
            node,
            project=project,
            experiment=experiment,
            gpu_count=gpu_count,
            notes=notes,
            owner_agent=ctx.workspace.agent_id,
            workspace_id=ctx.workspace.workspace_id,
            visibility=ctx.workspace.workspace_mode,
        )
        return {"ok": True, "session": sess.to_dict()}

    @mcp.tool()
    def octopus_cost_stop(
        node_id: str | None = None,
        session_id: str | None = None,
        switch_to_storage_only: bool = False,
    ) -> dict[str, Any]:
        """Stop active GPU billing session(s) or switch a stopped rental container to disk-storage-only billing."""
        if switch_to_storage_only and session_id:
            s = ctx.ledger.switch_to_stopped_storage(session_id)
            return {"ok": True, "session": s.to_dict()}
        closed = ctx.ledger.stop_session(session_id=session_id, node_id=node_id)
        return {"ok": True, "stopped_count": len(closed), "sessions": [s.to_dict() for s in closed]}

    @mcp.tool(meta=INLINE_META)
    def octopus_cost_summary(
        project: str | None = None,
        node_id: str | None = None,
    ) -> CallToolResult:
        """Summarize GPU spend across currencies, projects, providers, and nodes (splitting active compute vs. idle waste and budget alerts)."""
        summary = ctx.ledger.summarize(
            nodes=ctx.registry.list_nodes(),
            project=project,
            node_id=node_id,
            providers=ctx.providers.list_providers(),
        )
        text = f"Octopus Cost Summary: {json.dumps(summary['totals_by_currency'], ensure_ascii=False)}"
        return _tool_result(text, ctx.build_dashboard_state({"cost": summary}))

    @mcp.tool()
    def octopus_cost_export(fmt: str = "csv", output_path: str | None = None) -> dict[str, Any]:
        """Export the full GPU cost accounting ledger as CSV or JSON."""
        report = ctx.ledger.export_report(fmt=fmt, output_path=output_path)
        return {"fmt": fmt, "output_path": output_path, "report": report}

    # ------------------------------------------------------------------
    # 8. App-Only Tools Driving Interactive Side-Pane Actions
    # ------------------------------------------------------------------
    @mcp.tool(meta=APP_ONLY_META)
    async def octopus_app_refresh(probe: bool = False) -> CallToolResult:
        visible_nodes = filter_visible_resources(ctx.registry.list_nodes(), ctx.workspace)
        if probe and visible_nodes:
            tels = await probe_fleet(visible_nodes, ctx.runner)
            for n, t in zip(visible_nodes, tels):
                ctx.record_probe_and_lifecycle(n, t)
        visible_running_jobs = filter_visible_resources(
            ctx.jobs.list_jobs(status="running"), ctx.workspace
        )
        for j in visible_running_jobs:
            try:
                node = ctx.registry.get_node(j.node_id)
                await ctx.jobs.refresh_job(j.job_id, node, ctx.runner)
            except Exception:
                pass
        return _tool_result("Refreshed", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    async def octopus_app_probe_node(node_id: str) -> CallToolResult:
        node = ctx.registry.get_node(node_id)
        tel = await probe_node(node, ctx.runner)
        ctx.record_probe_and_lifecycle(node, tel)
        return _tool_result(f"Probed {node_id}", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_import_ssh_config() -> CallToolResult:
        octopus_import_ssh_config()
        return _tool_result("Imported SSH config", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_upsert_provider(
        provider_id: str,
        display_name: str,
        category: str = "rental",
        form_mode: str = "rental_password",
        host_patterns: list[str] | None = None,
        default_role: str = "direct",
        default_user: str = "root",
        default_port: int = 22,
        default_auth_type: str = "key",
        default_identity_file: str | None = None,
        default_password_env_var: str | None = None,
        default_proxy_jump: str | None = None,
        default_workdir: str = "~/workspace",
        shared_fs_dir: str | None = None,
        default_slurm_partition: str = "",
        default_slurm_account: str = "",
        default_currency: str = "CNY",
        default_billing_mode: str = "per_gpu",
        default_hourly_rate: float = 0.0,
        default_stopped_storage_hourly_rate: float = 0.0,
        provider_budget_limit: float | None = None,
        default_auto_shutdown_on_idle: bool = False,
        default_idle_timeout_minutes: int = 15,
        apply_to_existing_nodes: bool = False,
    ) -> CallToolResult:
        pid = provider_id.strip()
        existing = ctx.providers.get_provider(pid) if ctx.providers.has_provider(pid) else None
        eff_auth = (
            "password_env"
            if (default_password_env_var and default_auth_type == "key" and not default_identity_file)
            else default_auth_type
        )
        prof = ProviderProfile(
            provider_id=pid,
            display_name=display_name.strip() or pid,
            builtin=pid in BUILTIN_PROVIDERS,
            category=category,
            form_mode=form_mode,
            host_patterns=list(host_patterns)
            if host_patterns is not None
            else (list(existing.host_patterns) if existing else []),
            default_role=default_role,
            default_user=default_user,
            default_port=int(default_port),
            default_auth_type=eff_auth,
            default_identity_file=default_identity_file,
            default_password_env_var=default_password_env_var,
            default_proxy_jump=default_proxy_jump,
            extra_ssh_opts=list(existing.extra_ssh_opts) if existing else [],
            default_workdir=default_workdir,
            shared_fs_dir=shared_fs_dir,
            default_setup_commands=list(existing.default_setup_commands) if existing else [],
            default_slurm_partition=default_slurm_partition,
            default_slurm_account=default_slurm_account,
            default_slurm_qos=existing.default_slurm_qos if existing else "",
            default_tags=list(existing.default_tags) if existing else [],
            default_currency=(default_currency or "CNY").strip().upper(),
            default_billing_mode=default_billing_mode,
            default_hourly_rate=float(default_hourly_rate),
            default_stopped_storage_hourly_rate=float(default_stopped_storage_hourly_rate),
            provider_budget_limit=provider_budget_limit,
            default_idle_gpu_util_threshold=(
                existing.default_idle_gpu_util_threshold if existing else 5.0
            ),
            default_idle_timeout_minutes=int(default_idle_timeout_minutes),
            default_auto_shutdown_on_idle=bool(default_auto_shutdown_on_idle),
            default_shutdown_command=(
                existing.default_shutdown_command
                if existing
                else ("shutdown -h now" if pid == "autodl" else "sudo -n shutdown -h now || shutdown -h now")
            ),
            description=existing.description if existing else "",
        )
        saved = ctx.providers.upsert_provider(prof)
        if apply_to_existing_nodes:
            ctx.providers.propagate_to_nodes(saved.provider_id, ctx.registry)
        return _tool_result(f"Saved provider {saved.display_name}", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_set_workspace(
        agent_id: str = "",
        workspace_mode: str = "public",
        workspace_id: str = "",
        include_public: bool = False,
        include_foreign: bool = False,
    ) -> CallToolResult:
        ctx.workspace.update(
            agent_id=agent_id.strip() or None,
            workspace_mode=workspace_mode,
            workspace_id=workspace_id.strip() or None,
            include_public=include_public,
            include_foreign=include_foreign,
        )
        return _tool_result(
            f"Workspace set to {ctx.workspace.workspace_mode} ({ctx.workspace.workspace_id})",
            ctx.build_dashboard_state(),
        )

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_remove_provider(provider_id: str) -> CallToolResult:
        ctx.providers.remove_provider(provider_id)
        return _tool_result(f"Removed provider {provider_id}", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_delete_provider(provider_id: str) -> CallToolResult:
        ctx.providers.remove_provider(provider_id)
        return _tool_result(f"Removed provider {provider_id}", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_apply_provider(
        provider_id: str,
        overwrite_cost: bool = True,
        overwrite_lifecycle: bool = True,
        overwrite_connection: bool = False,
        overwrite_workdir: bool = False,
    ) -> CallToolResult:
        updated = ctx.providers.propagate_to_nodes(
            provider_id=provider_id,
            node_registry=ctx.registry,
            overwrite_cost=overwrite_cost,
            overwrite_lifecycle=overwrite_lifecycle,
            overwrite_connection=overwrite_connection,
            overwrite_workdir=overwrite_workdir,
        )
        return _tool_result(
            f"Applied provider {provider_id} to {len(updated)} node(s)",
            ctx.build_dashboard_state(),
        )

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_add_node(
        provider: str = "",
        ssh_command: str = "",
        host: str = "",
        port: int = 22,
        user: str = "",
        node_id: str | None = None,
        identity_file: str | None = None,
        password_env_var: str | None = None,
        password: str = "",
        proxy_jump: str | None = None,
        role: str = "",
        workdir: str = "",
        hourly_rate: float | None = None,
        currency: str = "",
        billing_mode: str = "",
        budget_limit: float | None = None,
        auto_shutdown_on_idle: bool | None = None,
        visibility: str = "",
        force: bool = False,
    ) -> CallToolResult:
        eff_pw_var = password_env_var
        if password:
            slug_base = node_id or host or ssh_command or "NODE"
            eff_pw_var = eff_pw_var or f"OCTOPUS_SSH_PASS_{_slug_env_suffix(slug_base)}"
            upsert_env_secret(ctx.env_path, eff_pw_var, password)
        res = octopus_add_node(
            ssh_command=ssh_command,
            node_id=node_id,
            host=host,
            user=user,
            port=port,
            identity_file=identity_file,
            password_env_var=eff_pw_var,
            proxy_jump=proxy_jump,
            role=role,
            provider=provider,
            workdir=workdir,
            hourly_rate=hourly_rate,
            currency=currency,
            billing_mode=billing_mode,
            budget_limit=budget_limit,
            auto_shutdown_on_idle=auto_shutdown_on_idle,
            visibility=visibility,
            force=force,
        )
        if res.get("advisory_conflict"):
            retry_args = {
                "provider": provider,
                "ssh_command": ssh_command,
                "host": host,
                "port": port,
                "user": user,
                "node_id": node_id,
                "identity_file": identity_file,
                "password_env_var": eff_pw_var,
                "proxy_jump": proxy_jump,
                "role": role,
                "workdir": workdir,
                "hourly_rate": hourly_rate,
                "currency": currency,
                "billing_mode": billing_mode,
                "budget_limit": budget_limit,
                "auto_shutdown_on_idle": auto_shutdown_on_idle,
                "visibility": visibility,
            }
            return _tool_result(
                res.get("message", "Cooperative conflict"),
                ctx.build_dashboard_state(
                    {
                        "advisory_conflict": {
                            **res,
                            "node_id": res.get("target_id", node_id),
                            "retry_tool": "octopus_app_add_node",
                            "retry_args": retry_args,
                        }
                    }
                ),
            )
        return _tool_result("Added node", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_remove_node(node_id: str, force: bool = False) -> CallToolResult:
        res = octopus_remove_node(node_id=node_id, force=force)
        if res.get("advisory_conflict"):
            return _tool_result(
                res.get("message", "Cooperative conflict"),
                ctx.build_dashboard_state(
                    {
                        "advisory_conflict": {
                            **res,
                            "node_id": node_id,
                            "retry_tool": "octopus_app_remove_node",
                            "retry_args": {"node_id": node_id},
                        }
                    }
                ),
            )
        return _tool_result(f"Removed {node_id}", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_toggle_billing(node_id: str, active: bool) -> CallToolResult:
        if active:
            node = ctx.registry.get_node(node_id)
            ctx.ledger.start_session(
                node,
                owner_agent=ctx.workspace.agent_id,
                workspace_id=ctx.workspace.workspace_id,
                visibility=ctx.workspace.workspace_mode,
            )
        else:
            ctx.ledger.stop_session(node_id=node_id)
        return _tool_result("Updated billing", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    async def octopus_app_shutdown_node(node_id: str, force: bool = False) -> CallToolResult:
        res = await octopus_shutdown_node(node_id=node_id, force=force)
        if res.get("advisory_conflict"):
            return _tool_result(
                res.get("message", "Cooperative conflict"),
                ctx.build_dashboard_state(
                    {
                        "advisory_conflict": {
                            **res,
                            "node_id": node_id,
                            "retry_tool": "octopus_app_shutdown_node",
                            "retry_args": {"node_id": node_id},
                        }
                    }
                ),
            )
        return _tool_result(f"Shutdown {node_id}", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    async def octopus_app_job_action(job_id: str, action: str, force: bool = False) -> CallToolResult:
        job = ctx.jobs.get_job(job_id)
        node = ctx.registry.get_node(job.node_id)
        extra: dict[str, Any] = {}
        if action == "refresh":
            await ctx.jobs.refresh_job(job_id, node, ctx.runner)
        elif action == "tail":
            extra["log_output"] = await ctx.jobs.tail_logs(job_id, node, ctx.runner, lines=100)
        elif action == "stop":
            stop_res = await octopus_stop_job(job_id=job_id, force=force)
            if stop_res.get("advisory_conflict"):
                extra["advisory_conflict"] = {
                    **stop_res,
                    "job_id": job_id,
                    "retry_tool": "octopus_app_job_action",
                    "retry_args": {"job_id": job_id, "action": "stop"},
                }
        return _tool_result(f"Job {action}", ctx.build_dashboard_state(extra))

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_export_cost(fmt: str = "csv") -> CallToolResult:
        report = ctx.ledger.export_report(fmt=fmt)
        return _tool_result("Exported cost", ctx.build_dashboard_state({"report": report}))

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_add_storage(
        profile_id: str,
        kind: str = "webdav",
        endpoint_url: str = "",
        rclone_remote: str = "",
        username: str = "",
        password_env_var: str | None = None,
    ) -> CallToolResult:
        octopus_storage_add(
            profile_id=profile_id,
            kind=kind,
            endpoint_url=endpoint_url,
            rclone_remote=rclone_remote,
            username=username,
            password_env_var=password_env_var,
        )
        return _tool_result("Added storage", ctx.build_dashboard_state())

    @mcp.tool(meta=APP_ONLY_META)
    def octopus_app_stop_tunnel(tunnel_id: str) -> CallToolResult:
        ctx.runner.stop_tunnel(tunnel_id)
        return _tool_result("Stopped tunnel", ctx.build_dashboard_state())

    async def _server_action_handler(tool: str, args: dict[str, Any]) -> Any:
        return await mcp.call_tool(tool, args)

    ctx.bridge.action_handler = _server_action_handler
    return mcp, ctx


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Octopus Cloud Compute FastMCP Server")
    parser.add_argument("--data-dir", default=os.environ.get("OCTOPUS_DATA_DIR", "~/.octopus"))
    parser.add_argument("--env-path", default="~/.env")
    parser.add_argument("--bridge-port", type=int, default=int(os.environ.get("OCTOPUS_BRIDGE_PORT", str(DEFAULT_BRIDGE_PORT))))
    parser.add_argument("--agent-id", default=os.environ.get("OCTOPUS_AGENT_ID"))
    parser.add_argument("--workspace-mode", default=os.environ.get("OCTOPUS_WORKSPACE_MODE"))
    parser.add_argument("--workspace-id", default=os.environ.get("OCTOPUS_WORKSPACE_ID"))
    parser.add_argument("--no-bridge", action="store_true")
    parser.add_argument("--print-bridge-token", action="store_true", help="Print the local browser extension pairing token and exit")
    args = parser.parse_args(argv)

    mcp, ctx = create_octopus_server(
        data_dir=args.data_dir,
        env_path=args.env_path,
        bridge_port=args.bridge_port,
        start_bridge=not args.no_bridge and not args.print_bridge_token,
        agent_id=args.agent_id,
        workspace_mode=args.workspace_mode,
        workspace_id=args.workspace_id,
    )
    if args.print_bridge_token:
        sys.stdout.write(ctx.bridge.token + "\n")
        return

    try:
        mcp.run(transport="stdio")
    finally:
        ctx.bridge.stop()


if __name__ == "__main__":
    main()
