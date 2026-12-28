"""Guardrails for isolated CLI installs, third-party plugins, and cloud writes."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from octopus import cli, compshare, sources
from octopus.models import CommandResult
from octopus.registry import NodeRegistry
from octopus.ssh_parser import build_ssh_argv
from octopus.sync import sync_files
from octopus.transport import SSHTransport


def test_private_alias_cannot_be_read_replaced_or_stopped(tmp_path, monkeypatch):
    base = ["--data-dir", str(tmp_path), "--workspace-mode", "private", "--agent-id"]
    asyncio.run(cli.run(base + ["owner", "node", "add", "box", "compshare", "cpod-old"]))
    other = base + ["other"]
    assert not asyncio.run(cli.run(other + ["node", "list"]))["nodes"]
    stop = AsyncMock()
    monkeypatch.setattr(compshare, "stop", stop)
    for args in (["compshare", "stop", "box", "--yes"], ["node", "add", "box", "ssh", "elsewhere"]):
        with pytest.raises(cli.UsageError):
            asyncio.run(cli.run(other + args))
    stop.assert_not_awaited()
    assert NodeRegistry(tmp_path).get_node("box").host == "cpod-old"


def test_concurrent_purchase_single_request(tmp_path, monkeypatch):
    args = [
        "--data-dir",
        str(tmp_path),
        "compshare",
        "create",
        "--region",
        "cn",
        "--zone",
        "cn-a",
        "--gpu",
        "4090",
        "--image",
        "image-a",
        "--node",
        "gpu",
        "--cpu",
        "8",
        "--memory-gib",
        "32",
        "--max-price",
        "5",
        "--yes",
    ]

    async def scenario():
        started, finish = asyncio.Event(), asyncio.Event()

        async def purchase(*spec):
            started.set()
            await finish.wait()
            return dict(instance_id="cpod-example", price_cny=3)

        create = AsyncMock(side_effect=purchase)
        monkeypatch.setattr(compshare, "create", create)
        task = asyncio.create_task(cli.run(args))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            with pytest.raises(cli.UsageError, match="pending"):
                await cli.run(args)
        finally:
            finish.set()
            await task
        with pytest.raises(cli.UsageError, match="already registered"):
            await cli.run(args)
        assert create.await_count == 1

    asyncio.run(scenario())


def test_unavailable_plugin_never_reverts_to_ssh(tmp_path, monkeypatch):
    base = ["--data-dir", str(tmp_path)]
    asyncio.run(cli.run(base + ["node", "add", "cs", "compshare", "cpod-test"]))
    monkeypatch.setattr(sources, "_checkout", lambda name: None)
    monkeypatch.setattr(sources, "_entries", lambda: {})
    sources.require.cache_clear()
    runner = SimpleNamespace(run=AsyncMock())
    with pytest.raises(sources.SourceError, match="octopus-source-compshare"):
        asyncio.run(cli.run(base + ["gpu", "cs"], runner=runner))
    runner.run.assert_not_awaited()
    assert asyncio.run(cli.run(base + ["node", "list"]))["nodes"][0]["node_id"] == "cs"
    asyncio.run(cli.run(base + ["node", "add", "lab", "ssh", "local-alias"]))
    runner.run.return_value = CommandResult("lab", "probe", 0, "", "", .01)
    fleet = asyncio.run(cli.run(base + ["gpu", "--all"], runner=runner))
    assert [node["node_id"] for node in fleet["nodes"]] == ["lab"]
    assert fleet["skipped"] == [dict(node_id="cs", source="compshare", reason="source_unavailable")]
    runner.run.assert_awaited_once()
    assert runner.run.await_args.args[0].node_id == "lab"


def test_new_plugin_can_run_and_cannot_fall_back_to_ssh(tmp_path, monkeypatch):
    plugin = SimpleNamespace(
        SOURCE_NAME="labcloud",
        SOURCE_API=1,
        run=AsyncMock(return_value=CommandResult("mine", "probe", 0, "", "", 0.1)),
    )
    ep = SimpleNamespace(name="labcloud", load=Mock(return_value=plugin))
    monkeypatch.setattr(sources, "_entries", lambda: {"labcloud": [ep]})
    base = ["--data-dir", str(tmp_path)]
    try:
        asyncio.run(cli.run(base + ["node", "add", "mine", "labcloud", "example"]))
        rows = asyncio.run(cli.run(base + ["gpu", "mine"]))["nodes"]
        assert rows[0]["reachable"] and plugin.run.await_count == 1
        node = NodeRegistry(tmp_path).get_node("mine")
        with pytest.raises(ValueError):
            build_ssh_argv(node)
        with pytest.raises(ValueError):
            asyncio.run(sync_files(node, "foo", "bar"))
        sources.require.cache_clear()
        monkeypatch.setattr(sources, "_entries", lambda: {"labcloud": [ep, ep]})
        with pytest.raises(sources.SourceError, match="Multiple"):
            asyncio.run(SSHTransport(tmp_path).run(node, "hostname"))
        ep.load.assert_called_once()
    finally:
        sources.require.cache_clear()


def test_compshare_private_file_override_and_sensitive_error(tmp_path, monkeypatch, capsys):
    base = ["--data-dir", str(tmp_path)]
    asyncio.run(cli.run(base + ["node", "add", "cs", "compshare", "cpod-a"]))
    path = tmp_path / "test.json"
    path.write_text("private", encoding="utf-8")
    monkeypatch.setenv("COMPSHARE_CONFIG_FILE", str(path))
    copy = AsyncMock()
    monkeypatch.setattr(compshare, "copy", copy)
    with pytest.raises(ValueError):
        asyncio.run(sync_files(NodeRegistry(tmp_path).get_node("cs"), str(path), "/workspace/foo"))
    copy.assert_not_awaited()
    monkeypatch.setattr(compshare, "instances", AsyncMock(side_effect=RuntimeError("private-token")))
    assert cli.main(base + ["--json", "compshare", "instances"]) == 1
    out = capsys.readouterr()
    assert "private-token" not in out.out + out.err and not json.loads(out.out)["ok"]


def test_unconfirmed_order_survives_cli_restart(tmp_path, monkeypatch):
    args = [
        "--data-dir",
        str(tmp_path),
        "compshare",
        "create",
        "--region",
        "cn",
        "--zone",
        "cn-a",
        "--gpu",
        "4090",
        "--image",
        "image-a",
        "--node",
        "order",
        "--cpu",
        "8",
        "--memory-gib",
        "32",
        "--max-price",
        "5",
        "--yes",
    ]
    request = AsyncMock(
        side_effect=[compshare.CompShareError("quote blocked"), compshare.PurchaseUnconfirmed("unconfirmed")]
    )
    monkeypatch.setattr(compshare, "create", request)
    with pytest.raises(compshare.CompShareError, match="quote blocked"):
        asyncio.run(cli.run(args))
    with pytest.raises(compshare.PurchaseUnconfirmed):
        asyncio.run(cli.run(args))
    with pytest.raises(cli.UsageError, match="Unresolved purchase"):
        asyncio.run(cli.run(args))
    assert request.await_count == 2


def test_legacy_colab_alias_does_not_trigger_ssh_proxy(tmp_path, monkeypatch):
    from octopus.models import ComputeNode

    saved = ComputeNode("old", "old.colab.local", auth_type="ssh_config",
                        ssh_config_alias="old", provider="colab")
    NodeRegistry(tmp_path).upsert_node(saved)
    plugin = sources.require("colab")
    run = AsyncMock(return_value=CommandResult("old", "probe", 1, "", "", .01))
    monkeypatch.setattr(plugin, "run_colab_command", run)
    monkeypatch.setattr("octopus.transport.build_ssh_argv", lambda *a, **kw: pytest.fail("Unexpected SSH"))
    rows = asyncio.run(cli.run(["--data-dir", str(tmp_path), "gpu", "--all"]))["nodes"]
    run.assert_awaited_once()
    assert not rows[0]["reachable"]
