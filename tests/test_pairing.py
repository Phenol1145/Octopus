"""Browser pairing secrets only belong in the dedicated app action's private metadata."""

import asyncio

from mcp.shared.memory import create_connected_server_and_client_session

from octopus.server import create_octopus_server


def test_dashboard_and_refresh_never_include_pairing_credentials(tmp_path):
    async def scenario():
        mcp, ctx = create_octopus_server(tmp_path, env_path=tmp_path / ".env", start_bridge=False)
        async with create_connected_server_and_client_session(mcp) as client:
            for name in ("octopus_dashboard", "octopus_app_refresh", "octopus_bridge_info"):
                result = await client.call_tool(name, {})
                assert not result.isError
                wire = result.model_dump_json(by_alias=True)
                assert ctx.bridge.token not in wire
                assert "bridge_token" not in wire

    asyncio.run(scenario())


def test_reveal_is_app_only_and_sends_pairing_token_only_in_metadata(tmp_path):
    async def scenario():
        mcp, ctx = create_octopus_server(tmp_path, env_path=tmp_path / ".env", start_bridge=False)
        async with create_connected_server_and_client_session(mcp) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            name = "octopus_app_reveal_bridge_token"
            assert name in tools
            assert tools[name].meta["ui"]["visibility"] == ["app"]
            result = await client.call_tool(name, {})
        assert not result.isError
        payload = result.model_dump(by_alias=True)
        token = payload.pop("_meta")["octopus/bridgeToken"]
        assert token == ctx.bridge.token
        assert token not in str(payload)
        status, _ = ctx.bridge.handle_api_request("GET", "/api/v1/status", {"X-Octopus-Token": token})
        assert status == 200

    asyncio.run(scenario())
