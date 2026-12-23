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
