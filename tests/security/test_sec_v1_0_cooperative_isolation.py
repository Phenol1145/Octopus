"""Security Unit Group (v1.0.0): Cooperative Multi-Agent Guardrails, Foreign Active-Job & Colab Session Protection."""

from __future__ import annotations

from types import SimpleNamespace

from octopus.models import ComputeNode, RemoteJob
from octopus.workspace import (
    WorkspaceContext,
    check_cooperative_action,
    should_skip_foreign_idle_shutdown,
    stamp_ownership,
)


def test_cross_private_shutdown_and_claimed_public_node_disruption_blocked():
    """Agent A cannot shut down or remove Agent B's private node (or claimed public node) without force=True."""
    ctx_a = WorkspaceContext(agent_id="agent-a", workspace_mode="public")
    ctx_b_priv = WorkspaceContext(agent_id="agent-b", workspace_mode="private", workspace_id="ws-b")

    priv_node_b = stamp_ownership(
        ComputeNode(node_id="autodl-b-priv", host="connect.bjb1.seetacloud.com", port=31022),
        ctx_b_priv,
    )

    conflict = check_cooperative_action(
        target=priv_node_b,
        ctx=ctx_a,
        action="shutdown_node",
    )
    assert conflict is not None
    assert conflict["advisory_conflict"] is True
    assert conflict["action"] == "shutdown_node"
    assert conflict["target_id"] == "autodl-b-priv"
    assert conflict["owner_agent"] == "agent-b"
    assert conflict["workspace_id"] == "ws-b"
    assert conflict["visibility"] == "private"
    assert "force=True" in conflict["hint"]

    # Even in public mode, a node claimed by named agent-b warns before destructive shutdown/remove
    ctx_b_pub = WorkspaceContext(agent_id="agent-b", workspace_mode="public")
    pub_node_b = stamp_ownership(ComputeNode(node_id="runpod-b-pub", host="1.2.3.4"), ctx_b_pub)
    pub_conflict = check_cooperative_action(target=pub_node_b, ctx=ctx_a, action="remove_node")
    assert pub_conflict is not None
    assert pub_conflict["advisory_conflict"] is True
    assert pub_conflict["owner_agent"] == "agent-b"

    # Own node is allowed without conflict
    own_node_a = stamp_ownership(ComputeNode(node_id="autodl-a", host="5.6.7.8"), ctx_a)
    assert check_cooperative_action(target=own_node_a, ctx=ctx_a, action="shutdown_node") is None


def test_foreign_active_job_blocks_destructive_node_action():
    """Shutting down even an owned or shared public node is blocked while another agent has a running job on it."""
    ctx_a = WorkspaceContext(agent_id="agent-a", workspace_mode="public")
    shared_node = ComputeNode(node_id="shared-8xh100", host="10.20.0.5")

    foreign_running = RemoteJob(
        job_id="job-claude-train",
        node_id="shared-8xh100",
        name="llama-70b",
        command="torchrun train.py",
        status="running",
        owner_agent="claude-code",
    )
    foreign_finished = RemoteJob(
        job_id="job-claude-done",
        node_id="shared-8xh100",
        name="prep",
        command="python prep.py",
        status="succeeded",
        owner_agent="claude-code",
    )
    state_based_foreign = SimpleNamespace(
        job_id="job-codex-eval",
        state="running",
        owner_agent="codex-cli",
    )
    own_running = RemoteJob(
        job_id="job-a-own",
        node_id="shared-8xh100",
        name="eval",
        command="python eval.py",
        status="running",
        owner_agent="agent-a",
    )

    conflict = check_cooperative_action(
        target=shared_node,
        ctx=ctx_a,
        action="shutdown_node",
        active_jobs=[foreign_running, foreign_finished, state_based_foreign, own_running],
    )
    assert conflict is not None
    assert conflict["advisory_conflict"] is True
    assert conflict["active_foreign_jobs"] == ["job-claude-train", "job-codex-eval"]
    assert conflict["target_id"] == "shared-8xh100"

    # Once foreign jobs finish (only finished foreign + own running jobs remain), action is allowed
    no_conflict = check_cooperative_action(
        target=shared_node,
        ctx=ctx_a,
        action="shutdown_node",
        active_jobs=[foreign_finished, own_running],
    )
    assert no_conflict is None


def test_colab_foreign_session_protection_and_idle_shutdown_immunity():
    """Issue #10: In private mode, unclaimed/external Colab sessions are protected from shutdown & auto-idle kill."""
    priv_ctx = WorkspaceContext(agent_id="agent-a", workspace_mode="private", workspace_id="ws-a")
    pub_ctx = WorkspaceContext(agent_id="agent-a", workspace_mode="public")

    # External/browser-created Colab session discovered without owner_agent
    unclaimed_colab = ComputeNode(
        node_id="colab-user-notebook",
        host="colab://interactive-nb",
        auth_type="colab_cli",
    )
    foreign_colab = ComputeNode(
        node_id="colab-agent-b",
        host="colab://agent-b-run",
        auth_type="colab_cli",
        owner_agent="agent-b",
    )
    own_colab = stamp_ownership(
        ComputeNode(node_id="colab-agent-a", host="colab://agent-a-run", auth_type="colab_cli"),
        priv_ctx,
    )

    # Private mode blocks destructive action on unclaimed Colab runtime as "external"
    colab_conflict = check_cooperative_action(
        target=unclaimed_colab,
        ctx=priv_ctx,
        action="shutdown_node",
    )
    assert colab_conflict is not None
    assert colab_conflict["advisory_conflict"] is True
    assert colab_conflict["owner_agent"] == "external"
    assert colab_conflict["target_id"] == "colab-user-notebook"

    # Idle auto-shutdown immunity checks
    assert should_skip_foreign_idle_shutdown(unclaimed_colab, priv_ctx) is True
    assert should_skip_foreign_idle_shutdown(foreign_colab, priv_ctx) is True
    assert should_skip_foreign_idle_shutdown(foreign_colab, pub_ctx) is True
    assert should_skip_foreign_idle_shutdown(own_colab, priv_ctx) is False


def test_cooperative_force_override_permits_explicit_user_approved_takeover():
    """Cooperative isolation is non-mandatory: force=True overrides advisory blocks after user confirmation."""
    ctx_a = WorkspaceContext(agent_id="agent-a", workspace_mode="private", workspace_id="ws-a")
    ctx_b = WorkspaceContext(agent_id="agent-b", workspace_mode="private", workspace_id="ws-b")

    foreign_node = stamp_ownership(
        ComputeNode(node_id="colab-b", host="colab://b-sess", auth_type="colab_cli"),
        ctx_b,
    )
    foreign_job = stamp_ownership(
        RemoteJob(job_id="job-b-1", node_id="colab-b", name="train", command="python run.py", status="running"),
        ctx_b,
    )

    # Without force=True -> advisory_conflict dict returned
    blocked = check_cooperative_action(
        target=foreign_node,
        ctx=ctx_a,
        action="shutdown_node",
        active_jobs=[foreign_job],
        force=False,
    )
    assert blocked is not None and blocked["advisory_conflict"] is True

    # Also verify RemoteJob target_id resolution & stop_job advisory block
    job_blocked = check_cooperative_action(target=foreign_job, ctx=ctx_a, action="stop_job", force=False)
    assert job_blocked is not None
    assert job_blocked["target_id"] == "job-b-1"

    # With force=True -> returns None (allowed)
    allowed = check_cooperative_action(
        target=foreign_node,
        ctx=ctx_a,
        action="shutdown_node",
        active_jobs=[foreign_job],
        force=True,
    )
    assert allowed is None
    assert check_cooperative_action(target=foreign_job, ctx=ctx_a, action="stop_job", force=True) is None
