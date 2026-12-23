"""Functional Unit Group (v1.0.0): Multi-Agent Workspace Isolation, Ownership Metadata & Host-Neutral MCP Configs."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib
import pytest

from octopus.models import BillingSession, ComputeNode, RemoteJob, StorageProfile
from octopus.workspace import (
    VALID_WORKSPACE_MODES,
    WorkspaceContext,
    filter_visible_resources,
    generate_mcp_client_configs,
    is_owned_by_context,
    stamp_ownership,
)


def test_workspace_context_normalization_env_loading_and_dynamic_switching(monkeypatch: pytest.MonkeyPatch):
    """WorkspaceContext normalizes modes, derives default workspace_id, reads env vars, and switches in-place."""
    assert VALID_WORKSPACE_MODES == ("public", "private")

    # Default context is public
    default_ctx = WorkspaceContext()
    assert default_ctx.agent_id == "default"
    assert default_ctx.workspace_mode == "public"
    assert default_ctx.workspace_id == "public"
    assert default_ctx.include_public is False
    assert default_ctx.include_foreign is False

    # Private mode auto-derives workspace_id from agent_id when workspace_id is empty or "public"
    priv_ctx = WorkspaceContext(agent_id="codex-alpha", workspace_mode="private")
    assert priv_ctx.workspace_mode == "private"
    assert priv_ctx.workspace_id == "codex-alpha"

    explicit_priv = WorkspaceContext(agent_id="codex-alpha", workspace_mode="private", workspace_id="ablation-42")
    assert explicit_priv.workspace_id == "ablation-42"

    # Invalid workspace_mode raises ValueError
    with pytest.raises(ValueError, match="workspace_mode"):
        WorkspaceContext(agent_id="codex", workspace_mode="secret")

    # Environment variable resolution and explicit arg precedence
    monkeypatch.setenv("OCTOPUS_AGENT_ID", "claude-worker")
    monkeypatch.setenv("OCTOPUS_WORKSPACE_MODE", "PRIVATE")
    monkeypatch.setenv("OCTOPUS_WORKSPACE_ID", "")
    env_ctx = WorkspaceContext.from_env_and_args()
    assert env_ctx.agent_id == "claude-worker"
    assert env_ctx.workspace_mode == "private"
    assert env_ctx.workspace_id == "claude-worker"

    arg_override = WorkspaceContext.from_env_and_args(
        agent_id="cursor-main",
        workspace_mode="public",
        workspace_id="lab-shared",
    )
    assert arg_override.agent_id == "cursor-main"
    assert arg_override.workspace_mode == "public"
    assert arg_override.workspace_id == "lab-shared"

    # Dynamic in-place update
    updated = env_ctx.update(workspace_mode="public", include_foreign=True)
    assert updated["workspace_mode"] == "public"
    assert updated["workspace_id"] == "public"
    assert updated["include_foreign"] is True

    updated_priv = env_ctx.update(workspace_mode="private", include_public=True, include_foreign=False)
    assert updated_priv["workspace_mode"] == "private"
    assert updated_priv["workspace_id"] == "claude-worker"
    assert updated_priv["include_public"] is True
    assert updated_priv["include_foreign"] is False

    # Failed update must not corrupt state
    with pytest.raises(ValueError):
        env_ctx.update(workspace_mode="bogus")
    assert env_ctx.workspace_mode == "private"


def test_legacy_v0_2_deserialization_and_ownership_stamping():
    """Legacy v0.2.0 JSON dicts deserialize safely with public defaults; stamp_ownership sets metadata."""
    legacy_node_json = {
        "node_id": "autodl-legacy",
        "host": "connect.westb.seetacloud.com",
        "port": 22022,
        "provider": "autodl",
    }
    legacy_job_json = {
        "job_id": "job-legacy",
        "node_id": "autodl-legacy",
        "name": "pretrain",
        "command": "python train.py",
    }
    legacy_bill_json = {
        "session_id": "bill-legacy",
        "node_id": "autodl-legacy",
        "hourly_rate": 2.5,
    }
    legacy_storage_json = {
        "profile_id": "nas-legacy",
        "kind": "webdav",
        "endpoint_url": "https://dav.example.com",
    }

    node = ComputeNode.from_dict(legacy_node_json)
    job = RemoteJob.from_dict(legacy_job_json)
    bill = BillingSession.from_dict(legacy_bill_json)
    storage = StorageProfile.from_dict(legacy_storage_json)

    for item in (node, job, bill, storage):
        assert item.owner_agent == ""
        assert item.workspace_id == "public"
        assert item.visibility == "public"

    priv_ctx = WorkspaceContext(agent_id="agent-a", workspace_mode="private", workspace_id="ws-a")
    stamp_ownership(node, priv_ctx)
    assert node.owner_agent == "agent-a"
    assert node.workspace_id == "ws-a"
    assert node.visibility == "private"
    assert is_owned_by_context(node, priv_ctx) is True

    # Roundtrip preserves new ownership fields
    restored_node = ComputeNode.from_dict(node.to_dict())
    assert restored_node.owner_agent == "agent-a"
    assert restored_node.workspace_id == "ws-a"
    assert restored_node.visibility == "private"

    # Explicit visibility override
    stamp_ownership(storage, priv_ctx, visibility_override="public")
    assert storage.owner_agent == "agent-a"
    assert storage.workspace_id == "ws-a"
    assert storage.visibility == "public"


def test_public_mode_resource_filtering_hides_other_agents_private_items():
    """In public mode, agents see all public items plus their own private items, hiding foreign private items."""
    ctx_a = WorkspaceContext(agent_id="agent-a", workspace_mode="public")

    legacy_pub = ComputeNode(node_id="n-legacy", host="10.0.0.1")
    pub_b = stamp_ownership(
        ComputeNode(node_id="n-pub-b", host="10.0.0.2"),
        WorkspaceContext(agent_id="agent-b", workspace_mode="public"),
    )
    priv_a = stamp_ownership(
        ComputeNode(node_id="n-priv-a", host="10.0.0.3"),
        WorkspaceContext(agent_id="agent-a", workspace_mode="private", workspace_id="ws-a"),
    )
    priv_b = stamp_ownership(
        ComputeNode(node_id="n-priv-b", host="10.0.0.4"),
        WorkspaceContext(agent_id="agent-b", workspace_mode="private", workspace_id="ws-b"),
    )

    items = [legacy_pub, pub_b, priv_a, priv_b]
    visible = filter_visible_resources(items, ctx_a)
    assert [n.node_id for n in visible] == ["n-legacy", "n-pub-b", "n-priv-a"]

    # Opting into include_foreign reveals foreign private items for inspection
    all_visible = filter_visible_resources(items, ctx_a, include_foreign=True)
    assert [n.node_id for n in all_visible] == ["n-legacy", "n-pub-b", "n-priv-a", "n-priv-b"]


def test_private_mode_resource_filtering_and_include_public_include_foreign_flags():
    """In private mode, agents see only matching (agent_id, workspace_id) items unless opting into public/foreign."""
    ctx_a_ws1 = WorkspaceContext(agent_id="agent-a", workspace_mode="private", workspace_id="ws-1")
    ctx_a_ws2 = WorkspaceContext(agent_id="agent-a", workspace_mode="private", workspace_id="ws-2")
    ctx_b = WorkspaceContext(agent_id="agent-b", workspace_mode="private", workspace_id="ws-b")

    legacy_pub = RemoteJob(job_id="j-pub", node_id="n1", name="shared", command="echo 1")
    own_ws1 = stamp_ownership(
        RemoteJob(job_id="j-a-ws1", node_id="n1", name="exp1", command="echo 2"),
        ctx_a_ws1,
    )
    own_ws2 = stamp_ownership(
        RemoteJob(job_id="j-a-ws2", node_id="n1", name="exp2", command="echo 3"),
        ctx_a_ws2,
    )
    foreign_priv = stamp_ownership(
        RemoteJob(job_id="j-b-priv", node_id="n2", name="expb", command="echo 4"),
        ctx_b,
    )

    jobs = [legacy_pub, own_ws1, own_ws2, foreign_priv]

    # Strict private view: only ws-1
    assert [j.job_id for j in filter_visible_resources(jobs, ctx_a_ws1)] == ["j-a-ws1"]

    # With include_public=True: own ws-1 + public items, still no ws-2 or foreign private
    with_pub = filter_visible_resources(jobs, ctx_a_ws1, include_public=True)
    assert [j.job_id for j in with_pub] == ["j-pub", "j-a-ws1"]

    # Context-level include_public default is respected and overridable per call
    ctx_a_ws1.update(include_public=True)
    assert [j.job_id for j in filter_visible_resources(jobs, ctx_a_ws1)] == ["j-pub", "j-a-ws1"]
    assert [j.job_id for j in filter_visible_resources(jobs, ctx_a_ws1, include_public=False)] == ["j-a-ws1"]

    # include_foreign=True shows everything
    assert [j.job_id for j in filter_visible_resources(jobs, ctx_a_ws1, include_foreign=True)] == [
        "j-pub",
        "j-a-ws1",
        "j-a-ws2",
        "j-b-priv",
    ]


def test_generate_mcp_client_configs_across_five_host_clients(tmp_path: Path):
    """generate_mcp_client_configs emits valid Codex, Claude Code, Cursor, Antigravity, and CLI/Web snippets."""
    plugin_root = tmp_path / "Octopus"
    data_dir = "~/.octopus"
    configs = generate_mcp_client_configs(
        plugin_root=plugin_root,
        data_dir=data_dir,
        agent_id="codex-researcher",
        workspace_mode="private",
        workspace_id="",
    )

    expected_keys = {"codex", "claude_code", "cursor", "antigravity", "cli_web"}
    assert set(configs.keys()) == expected_keys

    expected_launcher = f"{plugin_root}/bin/octopus-mcp"
    for name, snippet in configs.items():
        assert expected_launcher in snippet, f"{name} missing launcher path"
        assert "--data-dir" in snippet, f"{name} missing --data-dir"
        assert data_dir in snippet, f"{name} missing data_dir value"
        assert "OCTOPUS_AGENT_ID" in snippet, f"{name} missing OCTOPUS_AGENT_ID"
        assert "codex-researcher" in snippet, f"{name} missing agent_id"
        assert "OCTOPUS_WORKSPACE_MODE" in snippet, f"{name} missing OCTOPUS_WORKSPACE_MODE"
        assert "private" in snippet, f"{name} missing workspace_mode"
        assert "OCTOPUS_WORKSPACE_ID" in snippet, f"{name} missing OCTOPUS_WORKSPACE_ID"

    # Validate TOML & JSON structural correctness for structured clients
    codex_parsed = tomllib.loads(configs["codex"])
    assert codex_parsed["mcp_servers"]["octopus"]["env"]["OCTOPUS_WORKSPACE_ID"] == "codex-researcher"

    cursor_parsed = json.loads(configs["cursor"])
    assert cursor_parsed["mcpServers"]["octopus"]["env"]["OCTOPUS_AGENT_ID"] == "codex-researcher"

    agy_parsed = json.loads(configs["antigravity"])
    assert agy_parsed["mcpServers"]["octopus"]["env"]["OCTOPUS_WORKSPACE_MODE"] == "private"
