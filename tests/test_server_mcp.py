"""TDD tests for Octopus FastMCP server, tool wiring, and MCP App UI resource (octopus/server.py)."""

import asyncio
import json

from octopus.models import CommandResult
from octopus.server import APP_URI, create_octopus_server


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def run(self, node, command: str, timeout: float = 60.0, env=None, stdin_data=None) -> CommandResult:
        self.calls.append((node.node_id, command))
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

    asyncio.run(_scenario())
