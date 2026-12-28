"""Structural concurrency bounds, without relying on a particular machine speed."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

from octopus import cli, sources
from octopus.models import CommandResult


def test_fleet_probes_overlap_and_deduplicate(tmp_path):
    base = ["--data-dir", str(tmp_path)]
    for alias in ("host1", "host2"):
        asyncio.run(cli.run(base + ["node", "add", alias, "ssh", alias]))

    async def scenario():
        first_calls = []
        ready = asyncio.Event()

        async def probe(node, command, **options):
            first_calls.append(node.node_id)
            if len(first_calls) == 2:
                ready.set()
            await ready.wait()
            return CommandResult(node.node_id, command, 0, "", "", 0.01)

        result = await asyncio.wait_for(
            cli.run(base + ["gpu", "host1", "host2", "host1"], runner=SimpleNamespace(run=probe)),
            timeout=5,
        )
        assert first_calls == ["host1", "host2"]
        assert all(item["reachable"] for item in result["nodes"])

    asyncio.run(scenario())


def test_source_inventory_is_lazy_and_selected_module_is_loaded_once(tmp_path, monkeypatch):
    plugin = SimpleNamespace(SOURCE_NAME="testsource", SOURCE_API=1, run=Mock())
    entry = SimpleNamespace(name="testsource", load=Mock(return_value=plugin))
    monkeypatch.setattr(sources.metadata, "entry_points", lambda **kwargs: [entry])
    rows = asyncio.run(cli.run(["--data-dir", str(tmp_path), "source", "list"]))["sources"]
    assert any(row["name"] == entry.name and row["installed"] for row in rows)
    entry.load.assert_not_called()
    try:
        for _ in range(100):
            assert sources.require(entry.name) is plugin
        entry.load.assert_called_once()
    finally:
        sources.require.cache_clear()
