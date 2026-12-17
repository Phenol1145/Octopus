"""Verify the ChatGPT-only MCP boundary without accessing a real node."""
import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from octopus.chatgpt import create_monitor, APP_URI


def test_only_two_fixed_read_only_tools():
    async def exercise():
        mcp = create_monitor()
        tools = {t.name: t for t in await mcp.list_tools()}
        assert set(tools) == {"octopus_dashboard", "octopus_monitor_refresh"}
        for tool in tools.values():
            assert tool.annotations.readOnlyHint is True and tool.annotations.destructiveHint is False
            assert tool.inputSchema["properties"] == {}
        assert tools["octopus_dashboard"].meta["ui"]["resourceUri"] == APP_URI
        assert tools["octopus_monitor_refresh"].meta["ui"]["visibility"] == ["app"]
        resources = await mcp.list_resources()
        assert [str(r.uri) for r in resources] == [APP_URI]
        assert resources[0].mimeType == "text/html;profile=mcp-app"
        assert resources[0].meta["ui"]["csp"]["connectDomains"] == []
        assert not await mcp.list_prompts()
    asyncio.run(exercise())


def test_snapshot_errors_do_not_echo_paths_or_hostnames(monkeypatch):
    async def exercise():
        async def fail(**kwargs):
            raise RuntimeError("private_host.invalid/private/path")
        monkeypatch.setattr("octopus.chatgpt.demo_snapshot", fail)
        result = await create_monitor().call_tool("octopus_dashboard", {})
        assert result.isError and "private" not in result.model_dump_json()
    asyncio.run(exercise())


def test_empty_registry_is_live_and_not_replaced_by_demo(tmp_path):
    (tmp_path / "nodes.json").write_text('{"nodes":[]}')
    (tmp_path / "jobs.json").write_text('{"jobs":[]}')
    async def exercise():
        mcp = create_monitor(data_dir=tmp_path)
        result = await mcp.call_tool("octopus_dashboard", {})
        assert not result.isError
        assert result.structuredContent["demo"] is False
        assert result.structuredContent["jobs"] == []
        assert "模拟" not in result.content[0].text
        assert not (tmp_path / "bridge_token").exists()
    asyncio.run(exercise())


def test_demo_round_trip_over_stdio():
    async def exercise():
        params = StdioServerParameters(command=sys.executable, args=["-m","octopus.chatgpt","--demo"],
                                       cwd=str(Path(__file__).resolve().parents[1]))
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            result = await client.call_tool("octopus_dashboard", {})
            assert not result.isError
            assert result.structuredContent["demo"] and "模拟" in result.content[0].text
            assert result.meta["metric_history"] and "metric_history" not in result.structuredContent
            assert len(next(iter(result.structuredContent["metrics"].values()))["gpus"]) == 4
            update = await client.call_tool("octopus_monitor_refresh", {})
            assert update.structuredContent["demo"] and not update.isError
            assert not update.meta or "metric_history" not in update.meta
            assert (await client.call_tool("octopus_exec", {"command":"pwd"})).isError
            assert (await client.call_tool("octopus_dashboard", {"command":"pwd"})).isError
            if (Path(params.cwd) / "ui/dist/chatgpt.html").exists():
                page, = (await client.read_resource(APP_URI)).contents
                assert "octopus_monitor_refresh" in page.text
                assert "octopus_app_launch_job" not in page.text
    asyncio.run(exercise())


def test_overlapping_dashboard_calls_share_one_snapshot(monkeypatch, tmp_path):
    calls = 0

    async def read(source):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return {"demo": False, "jobs": [], "checked_at": 100, "metrics": {}, "unavailable_job_ids": []}

    async def exercise():
        monkeypatch.setattr("octopus.chatgpt.MonitorSnapshot.read", read)
        mcp = create_monitor(data_dir=tmp_path)
        first, second = await asyncio.gather(mcp.call_tool("octopus_dashboard", {}),
                                             mcp.call_tool("octopus_monitor_refresh", {}))
        assert not first.isError and first.structuredContent == second.structuredContent
        assert calls == 1
    asyncio.run(exercise())


def test_management_over_stdio_requires_confirmation_and_never_uses_an_ssh_proxy(tmp_path):
    """Exercise real MCP negotiation and approved writes against a fake, offline Colab CLI."""
    import json
    from mcp.types import ElicitResult
    from octopus.models import ComputeNode

    node = ComputeNode("sample", "never-connect.invalid", provider="colab", ssh_config_alias="demo-gpu")
    (tmp_path / "nodes.json").write_text(json.dumps([node.to_dict()]))
    (tmp_path / "jobs.json").write_text("[]")
    fake = tmp_path / "colab"
    fake.write_text("""#!/bin/sh
[ "$1 $2 $3 $4 $5 $6" = 'ssh -s demo-gpu -- bash -c' ] || exit 1
echo call >> "$HOME/calls"
case "$7" in
  nvidia-smi*) echo "0, card-0, A100, 0, 0, 81920";;
  *BACKEND=*) echo "BACKEND=tmux"; echo PID=4345;;
  *kill-session*) touch "$HOME/stopped";;
  *ALIVE=*) if [ -e "$HOME/stopped" ]; then echo ALIVE=0; else echo ALIVE=1; fi; echo EXIT_CODE=;;
  *) exit 1;;
esac
""")
    fake.chmod(0o700)
    prompts = []

    async def respond(context, params):
        prompts.append(params.message)
        if len(prompts) == 1:
            return ElicitResult(action="decline")
        return ElicitResult(action="accept", content={"confirm": True})

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "octopus.chatgpt", "--data-dir", str(tmp_path), "--manage"],
            env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"},
            cwd=str(Path(__file__).resolve().parents[1]),
        )
        async with stdio_client(params) as (r, w), ClientSession(r, w, elicitation_callback=respond) as client:
            await client.initialize()
            tools = {t.name for t in (await client.list_tools()).tools}
            assert tools == {"octopus_dashboard", "octopus_monitor_refresh", "octopus_list_nodes",
                             "octopus_cost_summary", "octopus_job_status", "octopus_probe_gpus",
                             "octopus_launch_job", "octopus_stop_job"}
            registered = await client.call_tool("octopus_list_nodes", {})
            args = {"node_id": registered.structuredContent["nodes"][0]["node_id"],
                    "script": "train.py", "gpu_indices": [0]}
            assert (await client.call_tool("octopus_launch_job", args)).isError
            assert not (tmp_path / "calls").exists()
            result = await client.call_tool("octopus_launch_job", args)
            assert not result.isError and result.structuredContent["status"] == "running"
            jid = result.structuredContent["job_id"]
            stopped = await client.call_tool("octopus_stop_job", {"job_id": jid})
            assert not stopped.isError and stopped.structuredContent["status"] == "stopped"
            assert len(prompts) == 3 and "train.py" in prompts[1] and jid in prompts[2]
    asyncio.run(exercise())
