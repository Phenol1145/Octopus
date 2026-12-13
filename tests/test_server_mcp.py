"""TDD tests for Octopus FastMCP server, tool wiring, and MCP App UI resource (octopus/server.py)."""

import asyncio
import json

from octopus.models import CommandResult
from octopus.server import APP_URI, create_octopus_server


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.stdin_payloads: list[str | None] = []

    async def run(self, node, command: str, timeout: float = 60.0, env=None, stdin_data=None) -> CommandResult:
        self.calls.append((node.node_id, command))
        self.stdin_payloads.append(stdin_data)
        if "sbatch " in command:
            return CommandResult(node.node_id, command, 0, "Submitted batch job 98765\n", "", 0.02)
        if "===NVIDIA_GPU===" in command:
            stdout = (
                "===HOSTNAME===\ngpu-box-1\n"
                "===CPU_CORES===\n32\n"
                "===LOADAVG===\n0.40 0.30 0.20 1/200 100\n"
                "===MEM===\nMem: 128000 16000 112000 0 0 110000\n"
                "===DISK===\n/dev/nvme0n1 500000 100000 400000 20% /root/autodl-tmp\n"
                "===NVIDIA_GPU===\n"
                "0, NVIDIA GeForce RTX 4090, GPU-111, 200, 24564, 1, 0, 38, 22.5, 450.0\n"
                "===NVIDIA_PROCS===\n"
            )
            return CommandResult(node.node_id, command, 0, stdout, "", 0.025)
        if "BACKEND=" in command or ".octopus/jobs/" in command:
            return CommandResult(node.node_id, command, 0, "BACKEND=tmux\nPID=4321\n", "", 0.03)
        return CommandResult(node.node_id, command, 0, "hello-remote\n", "", 0.01)

    async def run_parallel(self, nodes, command, timeout: float = 60.0, max_concurrency: int = 8):
        out = []
        for n in nodes:
            cmd = command[n.node_id] if isinstance(command, dict) else command
            out.append(await self.run(n, cmd, timeout=timeout))
        return out

    def list_tunnels(self):
        return []

    def start_tunnel(self, node, local_port: int, remote_port: int, remote_host: str = "127.0.0.1"):
        return {
            "tunnel_id": "tun-1",
            "node_id": node.node_id,
            "local_port": local_port,
            "remote_host": remote_host,
            "remote_port": remote_port,
            "alive": True,
        }

    def stop_tunnel(self, tunnel_id: str) -> bool:
        return True


def test_mcp_server_registration_ui_resource_and_end_to_end_flows(tmp_path):
    async def _scenario():
        runner = FakeRunner()
        mcp, ctx = create_octopus_server(
            data_dir=tmp_path / "plugin_data",
            env_path=tmp_path / ".env",
            runner=runner,
            start_bridge=False,
        )

        # 1. Check registered tools & aux_pane metadata
        tools = await mcp.list_tools()
        tool_map = {t.name: t for t in tools}
        assert "octopus_dashboard" in tool_map
        assert "octopus_add_node" in tool_map
        assert "octopus_probe_gpus" in tool_map
        assert "octopus_launch_job" in tool_map
        assert "octopus_launch_parallel_jobs" in tool_map
        assert "octopus_cost_estimate" in tool_map
        assert "octopus_cost_summary" in tool_map
        assert "octopus_webdav_transfer" in tool_map
        assert "octopus_slurm_submit" in tool_map
        assert "octopus_app_refresh" in tool_map

        dash_meta = tool_map["octopus_dashboard"].meta or {}
        assert dash_meta.get("ui", {}).get("resourceUri") == APP_URI
        entrypoints = dash_meta.get("com.google.antigravity/ui", {}).get("entrypoints", [])
        assert any(ep.get("type") == "aux_pane" for ep in entrypoints)

        # 2. Check UI HTML resource
        resources = await mcp.list_resources()
        res_map = {str(r.uri): r for r in resources}
        assert APP_URI in res_map
        assert res_map[APP_URI].mimeType == "text/html;profile=mcp-app"

        read_contents = await mcp.read_resource(APP_URI)
        html_list = list(read_contents)
        assert len(html_list) == 1
        html_text = html_list[0].content
        assert "Octopus Cloud Compute" in html_text
        assert len(html_text) > 1000

        # 3. Call tools end-to-end: add node -> probe GPUs -> estimate cost -> launch job with billing -> cost summary
        await mcp.call_tool(
            "octopus_add_node",
            {
                "ssh_command": "ssh -p 38122 root@connect.westb.seetacloud.com",
                "node_id": "autodl-1",
                "hourly_rate": 2.48,
                "currency": "CNY",
                "billing_mode": "per_gpu",
            },
        )
        assert len(ctx.registry.list_nodes()) == 1
        assert ctx.registry.get_node("autodl-1").workdir == "/root/autodl-tmp"

        await mcp.call_tool("octopus_probe_gpus", {"node_id": "autodl-1"})
        assert "autodl-1" in ctx.latest_telemetry
        assert ctx.latest_telemetry["autodl-1"].gpus[0].name == "NVIDIA GeForce RTX 4090"

        await mcp.call_tool(
            "octopus_launch_job",
            {
                "node_id": "autodl-1",
                "command": "python train.py --steps 1000",
                "name": "ablation-lr",
                "gpu_indices": [0],
                "project": "octopus-demo",
                "start_billing": True,
            },
        )
        assert len(ctx.jobs.list_jobs()) == 1
        assert len(ctx.ledger.list_sessions(active_only=True)) == 1

        # 4. Dashboard zero-arg entrypoint call ({}) returns full structuredContent
        dash_res = await mcp.call_tool("octopus_dashboard", {})
        # FastMCP returns CallToolResult directly when tool returns CallToolResult
        structured = getattr(dash_res, "structuredContent", None)
        if structured is None and isinstance(dash_res, tuple) and len(dash_res) == 2:
            structured = dash_res[1]
        assert structured is not None
        assert len(structured["nodes"]) == 1
        assert len(structured["jobs"]) == 1
        assert structured["cost"]["active_session_count"] == 1
        assert structured["bridge"]["port"] == 27182
        assert isinstance(structured["providers"], list)
        assert any(p["provider_id"] == "autodl" for p in structured["providers"])

    asyncio.run(_scenario())


def test_mcp_provider_tools_inheritance_ssh_import_slurm_defaults_and_app_tools(tmp_path):
    async def _scenario():
        runner = FakeRunner()
        mcp, ctx = create_octopus_server(
            data_dir=tmp_path / "prov_plugin_data",
            env_path=tmp_path / ".env",
            runner=runner,
            start_bridge=False,
        )

        tools = await mcp.list_tools()
        tool_map = {t.name: t for t in tools}
        for name in (
            "octopus_provider_list",
            "octopus_provider_upsert",
            "octopus_provider_remove",
            "octopus_provider_apply",
            "octopus_app_upsert_provider",
            "octopus_app_remove_provider",
            "octopus_app_apply_provider",
            "octopus_app_add_node",
        ):
            assert name in tool_map, f"Missing tool {name}"

        for app_tool in (
            "octopus_app_upsert_provider",
            "octopus_app_remove_provider",
            "octopus_app_apply_provider",
            "octopus_app_add_node",
        ):
            meta = tool_map[app_tool].meta or {}
            assert meta.get("ui", {}).get("visibility") == ["app"]

        # 1. Create custom Slurm provider `pku-hpc` via octopus_provider_upsert
        await mcp.call_tool(
            "octopus_provider_upsert",
            {
                "provider_id": "pku-hpc",
                "display_name": "PKU HPC Cluster",
                "category": "slurm",
                "form_mode": "slurm_cluster",
                "host_patterns": ["*.hpc.pku.edu.cn", "162.105.*"],
                "default_role": "slurm_login",
                "default_user": "stu2026",
                "default_proxy_jump": "bastion.pku.edu.cn",
                "default_workdir": "/lustre/stu2026/work",
                "default_slurm_partition": "gpu-a800",
                "default_slurm_account": "ai_lab",
                "default_slurm_qos": "high",
                "default_setup_commands": ["module load cuda/12.4", "source ~/venv/bin/activate"],
                "default_currency": "CNY",
                "provider_budget_limit": 200.0,
            },
        )
        assert ctx.providers.get_provider("pku-hpc").default_slurm_partition == "gpu-a800"

        # 2. Add node matching `*.hpc.pku.edu.cn` without specifying user/role/workdir/proxy_jump
        await mcp.call_tool(
            "octopus_add_node",
            {
                "node_id": "pku-1",
                "host": "login01.hpc.pku.edu.cn",
            },
        )
        pku_node = ctx.registry.get_node("pku-1")
        assert pku_node.provider == "pku-hpc"
        assert pku_node.role == "slurm_login"
        assert pku_node.user == "stu2026"
        assert pku_node.proxy_jump == "bastion.pku.edu.cn"
        assert pku_node.workdir == "/lustre/stu2026/work"

        # 3. Submit Slurm job with empty partition/account/qos/setup_commands -> falls back to ProviderProfile!
        await mcp.call_tool(
            "octopus_slurm_submit",
            {
                "node_id": "pku-1",
                "job_name": "nhdl-scale",
                "command": "srun python train.py",
                "gpus": 4,
            },
        )
        rendered_sbatch = runner.stdin_payloads[-1] or ""
        assert "#SBATCH --partition=gpu-a800" in rendered_sbatch
        assert "#SBATCH --account=ai_lab" in rendered_sbatch
        assert "#SBATCH --qos=high" in rendered_sbatch
        assert "module load cuda/12.4" in rendered_sbatch
        assert 'cd "/lustre/stu2026/work"' in rendered_sbatch or "cd /lustre/stu2026/work" in rendered_sbatch

        # 4. Import ~/.ssh/config -> matches custom & built-in host_patterns while preserving auth_type="ssh_config"
        ssh_cfg = tmp_path / "ssh_config"
        ssh_cfg.write_text(
            "Host pku-cfg\n"
            "    HostName 162.105.10.20\n\n"
            "Host matpool-cfg\n"
            "    HostName hz.matpool.com\n"
            "    Port 31022\n",
            encoding="utf-8",
        )
        await mcp.call_tool("octopus_import_ssh_config", {"config_path": str(ssh_cfg)})
        pku_cfg = ctx.registry.get_node("pku-cfg")
        assert pku_cfg.auth_type == "ssh_config"
        assert pku_cfg.provider == "pku-hpc"
        assert pku_cfg.role == "slurm_login"
        assert pku_cfg.user == "stu2026"
        assert pku_cfg.workdir == "/lustre/stu2026/work"

        mp_cfg = ctx.registry.get_node("matpool-cfg")
        assert mp_cfg.auth_type == "ssh_config"
        assert mp_cfg.provider == "matpool"
        assert mp_cfg.port == 31022
        assert mp_cfg.workdir == "/mnt"

        # 5. App-only upsert provider + app-only add node + batch apply + provider list node_counts
        await mcp.call_tool(
            "octopus_app_upsert_provider",
            {
                "provider_id": "aliyun-pai",
                "display_name": "Aliyun PAI",
                "category": "cloud",
                "form_mode": "rental_key",
                "host_patterns": ["*.pai.aliyuncs.com"],
                "default_user": "pai_user",
                "default_port": 2222,
                "default_workdir": "/mnt/pai",
                "default_currency": "CNY",
                "default_billing_mode": "per_gpu",
                "default_hourly_rate": 12.5,
                "provider_budget_limit": 10.0,
                "default_auto_shutdown_on_idle": True,
                "default_idle_timeout_minutes": 20,
            },
        )
        await mcp.call_tool(
            "octopus_app_add_node",
            {
                "provider": "aliyun-pai",
                "host": "dsw-01.pai.aliyuncs.com",
                "node_id": "pai-1",
            },
        )
        pai_node = ctx.registry.get_node("pai-1")
        assert pai_node.provider == "aliyun-pai"
        assert pai_node.user == "pai_user"
        assert pai_node.port == 2222
        assert pai_node.workdir == "/mnt/pai"
        assert pai_node.cost_policy.hourly_rate == 12.5
        assert pai_node.lifecycle.auto_shutdown_on_idle is True

        # Update hourly_rate on aliyun-pai and propagate via octopus_provider_apply
        await mcp.call_tool(
            "octopus_provider_upsert",
            {
                "provider_id": "aliyun-pai",
                "default_hourly_rate": 16.0,
            },
        )
        await mcp.call_tool(
            "octopus_provider_apply",
            {
                "provider_id": "aliyun-pai",
                "overwrite_cost": True,
            },
        )
        assert ctx.registry.get_node("pai-1").cost_policy.hourly_rate == 16.0

        # Start a past billing session on pai-1 to trigger provider_budget_alerts in dashboard state
        ctx.ledger.start_session(ctx.registry.get_node("pai-1"), started_at=1000.0)
        ctx.ledger.stop_session(node_id="pai-1", ended_at=4600.0)  # 1h * 16.0 CNY = 16.0 >= 10.0 budget

        dash_res = await mcp.call_tool("octopus_dashboard", {})
        structured = getattr(dash_res, "structuredContent", None)
        if structured is None and isinstance(dash_res, tuple) and len(dash_res) == 2:
            structured = dash_res[1]
        assert structured is not None
        assert structured["cost"]["by_provider"]["aliyun-pai"]["CNY"]["total_cost"] == 16.0
        prov_alerts = {a["provider_id"]: a for a in structured["cost"]["provider_budget_alerts"]}
        assert prov_alerts["aliyun-pai"]["severity"] == "critical"

        # Check octopus_provider_list node_counts & remove custom provider
        list_res = await mcp.call_tool("octopus_provider_list", {})
        list_payload = list_res[1] if isinstance(list_res, tuple) else json.loads(list_res[0].text)
        assert list_payload["node_counts"]["pku-hpc"] == 2
        assert list_payload["node_counts"]["aliyun-pai"] == 1

        await mcp.call_tool("octopus_app_remove_provider", {"provider_id": "aliyun-pai"})
        assert not ctx.providers.has_provider("aliyun-pai")

    asyncio.run(_scenario())
