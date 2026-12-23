"""End-to-end TDD integration tests for Octopus v1.0 server, cooperative workspaces, and standalone Web-UI actions."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from octopus.server import create_octopus_server
from octopus.web import create_web_server


def _unwrap_mcp_call(res):
    if isinstance(res, tuple) and len(res) == 2:
        if isinstance(res[1], dict):
            return res[1]
        res = res[0]
    if isinstance(res, list):
        return json.loads(res[0].text)
    if hasattr(res, "content"):
        return json.loads(res.content[0].text)
    return res


def test_multi_agent_public_vs_private_mcp_isolation_and_force_takeover(tmp_path: Path):
    """Two concurrent MCP servers (GPT in private 'gpt-lab' vs Antigravity in private 'crystal-gen') sharing data_dir."""

    async def _scenario():
        shared_dir = tmp_path / "shared_octopus"
        env_path = tmp_path / ".env"

        mcp_gpt, ctx_gpt = create_octopus_server(
            data_dir=shared_dir,
            env_path=env_path,
            start_bridge=False,
            agent_id="codex-gpt",
            workspace_mode="private",
            workspace_id="gpt-lab",
        )
        mcp_agy, ctx_agy = create_octopus_server(
            data_dir=shared_dir,
            env_path=env_path,
            start_bridge=False,
            agent_id="antigravity",
            workspace_mode="private",
            workspace_id="crystal-gen",
        )

        # 1. GPT registers a private node (e.g. colab-gpu-2)
        await mcp_gpt.call_tool(
            "octopus_add_node",
            {"host": "colab-gpu-2.colab.local", "node_id": "colab-gpu-2", "provider": "colab"},
        )
        saved_gpt = ctx_gpt.registry.get_node("colab-gpu-2")
        assert saved_gpt.owner_agent == "codex-gpt"
        assert saved_gpt.visibility == "private"
        assert saved_gpt.workspace_id == "gpt-lab"

        # 2. Antigravity in private mode does NOT see GPT's private node by default
        agy_payload = _unwrap_mcp_call(await mcp_agy.call_tool("octopus_list_nodes", {}))
        assert agy_payload["count"] == 0

        # 3. Cooperative non-mandatory guard blocks accidental shutdown/remove by Antigravity (force=False)
        rem_data = _unwrap_mcp_call(await mcp_agy.call_tool("octopus_remove_node", {"node_id": "colab-gpu-2"}))
        assert rem_data["ok"] is False
        assert rem_data["advisory_conflict"] is True
        assert rem_data["owner_agent"] == "codex-gpt"

        # 4. Dynamic workspace switching via octopus_workspace_context
        ws_data = _unwrap_mcp_call(
            await mcp_agy.call_tool("octopus_workspace_context", {"action": "set", "workspace_mode": "public"})
        )
        assert ws_data["workspace"]["workspace_mode"] == "public"
        assert "codex" in ws_data["mcp_configs"]

        # 5. Explicit user-authorized cooperative takeover (force=True) succeeds
        force_data = _unwrap_mcp_call(
            await mcp_agy.call_tool("octopus_remove_node", {"node_id": "colab-gpu-2", "force": True})
        )
        assert force_data["ok"] is True

    asyncio.run(_scenario())


def test_standalone_web_console_serves_workspace_state_and_write_only_password_action(tmp_path: Path):
    """Standalone octopus-web server exposes full workspace/mcp_configs state and cooperative action endpoints."""
    data_dir = tmp_path / "web_data"
    env_file = tmp_path / ".env"
    srv = create_web_server(data_dir=data_dir, env_path=env_file, port=0, start_bridge=True)
    try:
        headers = {"X-Octopus-Token": srv.token, "Host": f"127.0.0.1:{srv.port}"}
        code, dash = srv.handle_api_request("GET", "/api/v1/dashboard", headers)
        assert code == 200
        assert "workspace" in dash["state"]
        assert "mcp_configs" in dash["state"]

        # Switch workspace to private via /api/v1/action (simulating standalone Web-UI click)
        code, act_ws = srv.handle_api_request(
            "POST",
            "/api/v1/action",
            headers,
            json.dumps(
                {
                    "tool": "octopus_app_set_workspace",
                    "args": {
                        "agent_id": "web-admin",
                        "workspace_mode": "private",
                        "workspace_id": "lab-alpha",
                        "include_public": True,
                        "include_foreign": False,
                    },
                }
            ),
        )
        assert code == 200
        assert act_ws["state"]["workspace"]["workspace_mode"] == "private"
        assert act_ws["state"]["workspace"]["workspace_id"] == "lab-alpha"

        # Add node with write-only password via Web-UI action -> secret goes to 0600 .env, never to nodes.json
        code, act_node = srv.handle_api_request(
            "POST",
            "/api/v1/action",
            headers,
            json.dumps(
                {
                    "tool": "octopus_app_add_node",
                    "args": {
                        "ssh_command": "ssh -p 31999 root@connect.bjb1.seetacloud.com",
                        "node_id": "web-adl-1",
                        "password": "WebConsoleOnlySecret#1",
                        "visibility": "private",
                    },
                }
            ),
        )
        assert code == 200
        assert (env_file.stat().st_mode & 0o777) == 0o600
        assert "WebConsoleOnlySecret#1" not in (data_dir / "nodes.json").read_text(encoding="utf-8")
        nodes = act_node["state"]["nodes"]
        assert len(nodes) == 1
        assert nodes[0]["visibility"] == "private"
        assert nodes[0]["owner_agent"] == "web-admin"
    finally:
        srv.stop()


def test_private_job_persistence_active_job_guard_and_scoped_probe_exec(tmp_path: Path):
    """Regression test: launched RemoteJob/BillingSession persist ownership to disk, block foreign shutdown, and private probe/exec skip foreign nodes."""
    from octopus.models import CommandResult

    class FakeRunner:
        def __init__(self) -> None:
            self.touched_nodes: list[str] = []

        async def run(self, node, cmd: str, timeout: float = 30.0, env=None) -> CommandResult:
            self.touched_nodes.append(node.node_id)
            if "BACKEND=" in cmd or "oct_job-" in cmd:
                out = "BACKEND=nohup\nPID=7788\nALIVE=1\nEXIT_CODE=\nFINISHED_AT=\n"
            else:
                out = "ok\n"
            return CommandResult(node_id=node.node_id, command=cmd, exit_code=0, stdout=out, stderr="", duration_sec=0.01)

        async def run_parallel(self, nodes, cmd_arg, timeout: float = 60.0, max_concurrency: int = 8):
            results = []
            for n in nodes:
                c = cmd_arg[n.node_id] if isinstance(cmd_arg, dict) else cmd_arg
                results.append(await self.run(n, c, timeout=timeout))
            return results

        def list_tunnels(self):
            return []

    async def _scenario():
        shared_dir = tmp_path / "shared_reg"
        env_path = tmp_path / ".env"
        runner_gpt = FakeRunner()
        runner_agy = FakeRunner()

        mcp_gpt, ctx_gpt = create_octopus_server(
            data_dir=shared_dir,
            env_path=env_path,
            runner=runner_gpt,
            start_bridge=False,
            agent_id="codex-gpt",
            workspace_mode="public",
        )
        # Verify `mode="private"` backward-compatible alias works identically to `workspace_mode="private"`
        ws_set = _unwrap_mcp_call(
            await mcp_gpt.call_tool(
                "octopus_workspace_context",
                {"mode": "private", "workspace_id": "gpt-train"},
            )
        )
        assert ws_set["workspace"]["workspace_mode"] == "private"
        assert ws_set["workspace"]["workspace_id"] == "gpt-train"

        mcp_agy, ctx_agy = create_octopus_server(
            data_dir=shared_dir,
            env_path=env_path,
            runner=runner_agy,
            start_bridge=False,
            agent_id="antigravity",
            workspace_mode="private",
            workspace_id="crystal-gen",
        )

        # GPT registers a shared public node + a private GPT node, and launches a job on the shared node
        await mcp_gpt.call_tool(
            "octopus_add_node",
            {"host": "10.0.0.10", "node_id": "shared-box", "hourly_rate": 5.0, "visibility": "public"},
        )
        await mcp_gpt.call_tool(
            "octopus_add_node",
            {"host": "10.0.0.11", "node_id": "gpt-private-box", "hourly_rate": 3.0},
        )
        launch_res = _unwrap_mcp_call(
            await mcp_gpt.call_tool(
                "octopus_launch_job",
                {"node_id": "shared-box", "command": "python train_gpt.py", "name": "gpt-run"},
            )
        )
        assert launch_res["ok"] is True
        jid = launch_res["job"]["job_id"]

        # Persisted `jobs.json` and `cost_ledger.json` MUST retain owner_agent='codex-gpt', visibility='private'
        reloaded_job = ctx_gpt.jobs.get_job(jid)
        assert reloaded_job.owner_agent == "codex-gpt"
        assert reloaded_job.workspace_id == "gpt-train"
        assert reloaded_job.visibility == "private"
        gpt_status = _unwrap_mcp_call(await mcp_gpt.call_tool("octopus_job_status", {"refresh": False}))
        assert any(j["job_id"] == jid for j in gpt_status["jobs"])
        assert ctx_gpt.ledger.list_sessions()[0].owner_agent == "codex-gpt"

        # Antigravity adds its own private node; fleet probe & exec_parallel MUST NOT touch `gpt-private-box`!
        await mcp_agy.call_tool(
            "octopus_add_node",
            {"host": "10.0.0.22", "node_id": "agy-private-box"},
        )
        runner_agy.touched_nodes.clear()
        await mcp_agy.call_tool("octopus_dashboard", {"probe": True})
        await mcp_agy.call_tool("octopus_exec_parallel", {"command": "nvidia-smi -L"})
        assert "gpt-private-box" not in runner_agy.touched_nodes
        assert "agy-private-box" in runner_agy.touched_nodes

        # Antigravity attempting to shut down `shared-box` while GPT's running job is active MUST hit advisory_conflict!
        shut_res = _unwrap_mcp_call(
            await mcp_agy.call_tool("octopus_shutdown_node", {"node_id": "shared-box"})
        )
        assert shut_res["ok"] is False
        assert shut_res["advisory_conflict"] is True
        assert shut_res["status"] == "advisory_conflict"
        assert jid in shut_res["active_foreign_jobs"]

    asyncio.run(_scenario())
