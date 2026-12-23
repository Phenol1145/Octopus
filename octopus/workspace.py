"""Cooperative multi-agent workspace isolation, Colab session protection, and host-neutral MCP config generation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shlex
from typing import Any

from octopus.colab import is_colab_cli_node
from octopus.models import ComputeNode

VALID_WORKSPACE_MODES = ("public", "private")


def _validate_mode(mode: str | None) -> str:
    cleaned = (mode if mode is not None else "").strip().lower()
    if cleaned not in VALID_WORKSPACE_MODES:
        raise ValueError(
            f"Invalid workspace_mode {mode!r}; expected one of {VALID_WORKSPACE_MODES}"
        )
    return cleaned


@dataclass
class WorkspaceContext:
    """Per-session agent identity and cooperative public/private workspace scoping."""

    agent_id: str = "default"
    workspace_mode: str = "public"  # "public" | "private"
    workspace_id: str = "public"
    include_public: bool = False
    include_foreign: bool = False

    def __post_init__(self) -> None:
        self.normalize()

    def normalize(self) -> WorkspaceContext:
        """Validate `workspace_mode` and normalize `agent_id` and `workspace_id` defaults."""
        raw_agent = (self.agent_id or "").strip()
        mode = _validate_mode(self.workspace_mode)
        raw_ws = (self.workspace_id or "").strip()

        if mode == "public":
            resolved_ws = raw_ws if raw_ws else "public"
        else:
            if raw_ws in ("", "public"):
                resolved_ws = raw_agent or "private"
            else:
                resolved_ws = raw_ws

        self.agent_id = raw_agent or "default"
        self.workspace_mode = mode
        self.workspace_id = resolved_ws
        self.include_public = bool(self.include_public)
        self.include_foreign = bool(self.include_foreign)
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> WorkspaceContext:
        if not data:
            return cls()
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)

    @classmethod
    def from_env_and_args(
        cls,
        agent_id: str | None = None,
        workspace_mode: str | None = None,
        workspace_id: str | None = None,
    ) -> WorkspaceContext:
        """Build a `WorkspaceContext` from explicit CLI/server args with `OCTOPUS_*` env fallbacks."""
        eff_agent = (
            agent_id
            if agent_id is not None
            else (os.environ.get("OCTOPUS_AGENT_ID", "").strip() or "default")
        )
        if workspace_mode is not None:
            eff_mode = workspace_mode
        else:
            eff_mode = os.environ.get("OCTOPUS_WORKSPACE_MODE", "").strip() or "public"

        if workspace_id is not None:
            eff_ws = workspace_id
        else:
            eff_ws = os.environ.get("OCTOPUS_WORKSPACE_ID", "").strip()

        return cls(
            agent_id=eff_agent,
            workspace_mode=eff_mode,
            workspace_id=eff_ws,
        )

    def update(
        self,
        *,
        agent_id: str | None = None,
        workspace_mode: str | None = None,
        workspace_id: str | None = None,
        include_public: bool | None = None,
        include_foreign: bool | None = None,
    ) -> dict[str, Any]:
        """Atomically update workspace settings in-place and return `self.to_dict()`."""
        prev_agent = self.agent_id
        prev_mode = self.workspace_mode
        prev_ws = self.workspace_id

        next_mode = _validate_mode(workspace_mode) if workspace_mode is not None else prev_mode
        raw_next_agent = (agent_id or "").strip() if agent_id is not None else prev_agent

        if workspace_id is not None:
            next_ws = workspace_id.strip()
        elif workspace_mode is not None and next_mode == "public" and prev_mode != "public":
            next_ws = "public"
        elif next_mode == "private" and (
            prev_ws in ("", "public") or (agent_id is not None and prev_ws == prev_agent)
        ):
            next_ws = raw_next_agent or "private"
        else:
            next_ws = prev_ws

        self.agent_id = raw_next_agent or "default"
        self.workspace_mode = next_mode
        self.workspace_id = next_ws
        if include_public is not None:
            self.include_public = bool(include_public)
        if include_foreign is not None:
            self.include_foreign = bool(include_foreign)
        self.normalize()
        return self.to_dict()


def stamp_ownership(
    resource: Any,
    ctx: WorkspaceContext,
    visibility_override: str | None = None,
) -> Any:
    """Stamp `owner_agent`, `workspace_id`, and `visibility` onto a resource object."""
    vis = (
        _validate_mode(visibility_override)
        if visibility_override
        else ("private" if ctx.workspace_mode == "private" else "public")
    )
    if isinstance(resource, dict):
        resource["owner_agent"] = ctx.agent_id
        resource["workspace_id"] = ctx.workspace_id
        resource["visibility"] = vis
    else:
        resource.owner_agent = ctx.agent_id
        resource.workspace_id = ctx.workspace_id
        resource.visibility = vis
    return resource


def is_owned_by_context(resource: Any, ctx: WorkspaceContext) -> bool:
    """Return True if `resource` is owned by `ctx.agent_id` (and matching `workspace_id` in private mode)."""
    if not ctx.agent_id:
        return False
    if isinstance(resource, dict):
        owner = (resource.get("owner_agent") or "").strip()
        ws_id = (resource.get("workspace_id") or "public").strip() or "public"
    else:
        owner = (getattr(resource, "owner_agent", "") or "").strip()
        ws_id = (getattr(resource, "workspace_id", "public") or "public").strip() or "public"

    if owner != ctx.agent_id:
        return False
    if ctx.workspace_mode == "private":
        return ws_id == ctx.workspace_id
    return True


def filter_visible_resources(
    items: list[Any],
    ctx: WorkspaceContext,
    include_public: bool | None = None,
    include_foreign: bool | None = None,
) -> list[Any]:
    """Filter resources visible to `ctx` according to `public`/`private` scoping and opt-in flags."""
    eff_public = ctx.include_public if include_public is None else bool(include_public)
    eff_foreign = ctx.include_foreign if include_foreign is None else bool(include_foreign)

    if eff_foreign:
        return list(items)

    def _visibility(item: Any) -> str:
        if isinstance(item, dict):
            return (item.get("visibility") or "public").strip() or "public"
        return (getattr(item, "visibility", "public") or "public").strip() or "public"

    if ctx.workspace_mode == "public":
        return [
            x
            for x in items
            if _visibility(x) == "public" or is_owned_by_context(x, ctx)
        ]

    return [
        x
        for x in items
        if is_owned_by_context(x, ctx) or (eff_public and _visibility(x) == "public")
    ]


def _is_colab_target(target: Any) -> bool:
    if target is None:
        return False
    if isinstance(target, ComputeNode):
        return is_colab_cli_node(target)
    auth_type = getattr(target, "auth_type", "") or ""
    host = getattr(target, "host", "") or ""
    return auth_type == "colab_cli" or str(host).lower().startswith("colab://")


def _resolve_target_id(target: Any, explicit_id: str = "") -> str:
    if explicit_id:
        return explicit_id
    if target is None:
        return ""
    for attr in ("session_id", "job_id", "node_id", "profile_id"):
        val = target.get(attr, "") if isinstance(target, dict) else getattr(target, attr, "")
        if val:
            return str(val)
    return ""


def _is_running_job(job: Any) -> bool:
    if isinstance(job, dict):
        raw_state = job.get("state") if job.get("state") is not None else job.get("status", "")
    else:
        raw_state = getattr(job, "state", None)
        if raw_state is None:
            raw_state = getattr(job, "status", "")
    return str(raw_state or "").strip().lower() == "running"


def check_cooperative_action(
    target: Any,
    ctx: WorkspaceContext,
    action: str,
    target_id: str = "",
    active_jobs: list[Any] | None = None,
    force: bool = False,
) -> dict[str, Any] | None:
    """Evaluate non-mandatory cooperative isolation guardrails before mutating/destructive actions."""
    if force:
        return None

    foreign_running_jobs: list[Any] = []
    for job in active_jobs or []:
        job_owner = (
            (job.get("owner_agent") or "").strip()
            if isinstance(job, dict)
            else (getattr(job, "owner_agent", "") or "").strip()
        )
        if _is_running_job(job) and job_owner and job_owner != ctx.agent_id:
            foreign_running_jobs.append(job)

    if isinstance(target, dict):
        target_owner = (target.get("owner_agent") or "").strip()
        target_ws = (target.get("workspace_id") or "public").strip() or "public"
        target_vis = (target.get("visibility") or "public").strip() or "public"
    else:
        target_owner = (getattr(target, "owner_agent", "") or "").strip()
        target_ws = (getattr(target, "workspace_id", "public") or "public").strip() or "public"
        target_vis = (getattr(target, "visibility", "public") or "public").strip() or "public"

    owned = is_owned_by_context(target, ctx) if target is not None else False
    foreign_private = target is not None and target_vis == "private" and not owned
    foreign_claimed = bool(target_owner and target_owner != ctx.agent_id)
    foreign_colab = (
        target is not None
        and _is_colab_target(target)
        and ctx.workspace_mode == "private"
        and not owned
    )

    if not (foreign_running_jobs or foreign_private or foreign_claimed or foreign_colab):
        return None

    resolved_id = _resolve_target_id(target, target_id)
    effective_owner = target_owner or "external"
    foreign_job_ids = [
        str(j.get("job_id", "") if isinstance(j, dict) else getattr(j, "job_id", ""))
        for j in foreign_running_jobs
    ]

    reasons: list[str] = []
    if foreign_running_jobs:
        owners = sorted(
            {
                (j.get("owner_agent") if isinstance(j, dict) else getattr(j, "owner_agent", "")) or "external"
                for j in foreign_running_jobs
            }
        )
        reasons.append(
            f"active foreign running job(s) {foreign_job_ids} owned by {', '.join(owners)}"
        )
    if foreign_private:
        reasons.append(
            f"target is scoped private to agent '{effective_owner}' (workspace '{target_ws}')"
        )
    elif foreign_claimed:
        reasons.append(f"target is claimed by agent '{target_owner}'")
    if foreign_colab and not (foreign_private or foreign_claimed):
        reasons.append("unclaimed/external Colab session is protected while in private workspace mode")

    return {
        "status": "advisory_conflict",
        "advisory_conflict": True,
        "action": action,
        "target_id": resolved_id,
        "owner_agent": effective_owner,
        "workspace_id": target_ws,
        "visibility": target_vis,
        "active_foreign_jobs": foreign_job_ids,
        "message": (
            f"Cooperative guardrail paused '{action}' on '{resolved_id}': " + "; ".join(reasons) + "."
        ),
        "hint": "Pass force=True after explicit user confirmation to override cooperative isolation.",
    }


def should_skip_foreign_idle_shutdown(node: ComputeNode, ctx: WorkspaceContext) -> bool:
    """Return True if idle auto-shutdown must skip `node` to avoid killing another agent's or external GPU."""
    node_owner = (getattr(node, "owner_agent", "") or "").strip()
    if node_owner and node_owner != ctx.agent_id:
        return True
    if ctx.workspace_mode == "private" and not is_owned_by_context(node, ctx):
        return True
    node_vis = (getattr(node, "visibility", "public") or "public").strip() or "public"
    if node_vis == "private" and not is_owned_by_context(node, ctx):
        return True
    return False


def generate_mcp_client_configs(
    plugin_root: str | Path,
    data_dir: str | Path = "~/.octopus",
    agent_id: str = "my-agent",
    workspace_mode: str = "public",
    workspace_id: str = "",
) -> dict[str, str]:
    """Generate ready-to-copy MCP configuration snippets for Codex, Claude Code, Cursor, Antigravity & CLI/Web."""
    ctx = WorkspaceContext(
        agent_id=agent_id,
        workspace_mode=workspace_mode,
        workspace_id=workspace_id,
    )
    root_str = str(Path(plugin_root))
    launcher = f"{root_str.rstrip('/')}/bin/octopus-mcp"
    data_dir_str = str(data_dir)
    env_map = {
        "OCTOPUS_AGENT_ID": ctx.agent_id,
        "OCTOPUS_WORKSPACE_MODE": ctx.workspace_mode,
        "OCTOPUS_WORKSPACE_ID": ctx.workspace_id,
    }

    codex_toml = (
        "[mcp_servers.octopus]\n"
        f"command = {json.dumps(launcher)}\n"
        f"args = [{json.dumps('--data-dir')}, {json.dumps(data_dir_str)}]\n\n"
        "[mcp_servers.octopus.env]\n"
        f"OCTOPUS_AGENT_ID = {json.dumps(ctx.agent_id)}\n"
        f"OCTOPUS_WORKSPACE_MODE = {json.dumps(ctx.workspace_mode)}\n"
        f"OCTOPUS_WORKSPACE_ID = {json.dumps(ctx.workspace_id)}\n"
    )

    claude_code_cmd = (
        "claude mcp add --transport stdio octopus "
        f"-e OCTOPUS_AGENT_ID={shlex.quote(ctx.agent_id)} "
        f"-e OCTOPUS_WORKSPACE_MODE={shlex.quote(ctx.workspace_mode)} "
        f"-e OCTOPUS_WORKSPACE_ID={shlex.quote(ctx.workspace_id)} "
        f"-- {shlex.quote(launcher)} --data-dir {shlex.quote(data_dir_str)}"
    )

    cursor_json = json.dumps(
        {
            "mcpServers": {
                "octopus": {
                    "command": launcher,
                    "args": ["--data-dir", data_dir_str],
                    "env": env_map,
                }
            }
        },
        indent=2,
    )

    antigravity_json = json.dumps(
        {
            "mcpServers": {
                "octopus": {
                    "command": "/bin/bash",
                    "args": [launcher, "--data-dir", data_dir_str],
                    "env": env_map,
                }
            }
        },
        indent=2,
    )

    cli_web_cmd = (
        f"OCTOPUS_AGENT_ID={shlex.quote(ctx.agent_id)} "
        f"OCTOPUS_WORKSPACE_MODE={shlex.quote(ctx.workspace_mode)} "
        f"OCTOPUS_WORKSPACE_ID={shlex.quote(ctx.workspace_id)} "
        f"{shlex.quote(launcher)} --data-dir {shlex.quote(data_dir_str)}"
    )

    return {
        "codex": codex_toml,
        "claude_code": claude_code_cmd,
        "cursor": cursor_json,
        "antigravity": antigravity_json,
        "cli_web": cli_web_cmd,
    }
