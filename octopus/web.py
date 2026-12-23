"""Host-neutral standalone Web Console launcher (`python -m octopus.web` / `./bin/octopus-web`).

Enables researchers using Codex/GPT, Claude Code, Cursor, or a bare terminal (without an
MCP App host webview) to launch the interactive Octopus Cloud Compute & Cost Console on
`http://127.0.0.1:<port>/` sharing the exact same locked `--data-dir`.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal
import sys
import threading
from typing import Any
import webbrowser

from octopus.bridge import DEFAULT_BRIDGE_PORT, BridgeServer


def create_web_server(
    data_dir: str | Path = "~/.octopus",
    env_path: str | Path = "~/.env",
    port: int = DEFAULT_BRIDGE_PORT,
    runner: Any = None,
    ui_html_path: str | Path | None = None,
    start_bridge: bool = True,
    agent_id: str | None = None,
    workspace_mode: str | None = None,
    workspace_id: str | None = None,
    lightweight: bool = False,
) -> BridgeServer:
    """Create a standalone Web Console `BridgeServer`, wiring full FastMCP tools when available."""
    resolved_data = Path(data_dir).expanduser()
    resolved_env = Path(env_path).expanduser()

    bridge: BridgeServer
    if lightweight:
        bridge = BridgeServer(
            data_dir=resolved_data,
            env_path=resolved_env,
            port=port,
            ui_html_path=ui_html_path,
        )
        if start_bridge:
            bridge.start_in_thread()
        return bridge

    try:
        from octopus.server import create_octopus_server

        mcp, ctx = create_octopus_server(
            data_dir=resolved_data,
            env_path=resolved_env,
            runner=runner,
            bridge_port=port,
            start_bridge=False,
            agent_id=agent_id,
            workspace_mode=workspace_mode,
            workspace_id=workspace_id,
        )
        bridge = ctx.bridge
        if ui_html_path is not None:
            bridge.ui_html_path = Path(ui_html_path).expanduser()

        bridge.dashboard_provider = ctx.build_dashboard_state

        async def _mcp_action_handler(tool: str, args: dict[str, Any]) -> Any:
            alias_map = {
                "octopus_app_delete_provider": "octopus_app_remove_provider",
            }
            resolved_tool = alias_map.get(tool, tool)
            return await mcp.call_tool(resolved_tool, args)

        bridge.action_handler = _mcp_action_handler
    except ImportError:
        bridge = BridgeServer(
            data_dir=resolved_data,
            env_path=resolved_env,
            port=port,
            ui_html_path=ui_html_path,
        )

    if start_bridge:
        bridge.start_in_thread()
    return bridge


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="octopus-web",
        description="Octopus Standalone Loopback Web Console (127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("OCTOPUS_BRIDGE_PORT", str(DEFAULT_BRIDGE_PORT))),
        help=f"Loopback TCP port (default: {DEFAULT_BRIDGE_PORT}; auto-falls back if in use)",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("OCTOPUS_DATA_DIR", "~/.octopus"),
        help="Shared Octopus state directory (default: ~/.octopus)",
    )
    parser.add_argument(
        "--env-path",
        default="~/.env",
        help="Dotenv secret store path (default: ~/.env)",
    )
    parser.add_argument(
        "--ui-html",
        default=os.environ.get("OCTOPUS_APP_HTML"),
        help="Optional override path to compiled dashboard.html",
    )
    parser.add_argument(
        "--agent-id",
        default=None,
        help="Logical AI agent/client identifier (defaults to OCTOPUS_AGENT_ID or 'default')",
    )
    parser.add_argument(
        "--workspace-mode",
        choices=["public", "private"],
        default=None,
        help="Cooperative workspace visibility mode ('public' or 'private')",
    )
    parser.add_argument(
        "--workspace-id",
        default=None,
        help="Logical workspace scope identifier (defaults to OCTOPUS_WORKSPACE_ID)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Automatically open the authenticated console URL in the default browser",
    )
    parser.add_argument(
        "--print-url",
        action="store_true",
        help="Start/verify server configuration, print the authenticated console URL, and exit",
    )
    args = parser.parse_args(argv)

    bridge = create_web_server(
        data_dir=args.data_dir,
        env_path=args.env_path,
        port=args.port,
        ui_html_path=args.ui_html,
        start_bridge=True,
        agent_id=args.agent_id,
        workspace_mode=args.workspace_mode,
        workspace_id=args.workspace_id,
        lightweight=bool(args.print_url),
    )
    if not bridge.running:
        sys.stderr.write(f"Error: Failed to bind Octopus Web Console on 127.0.0.1 (requested port {args.port}).\n")
        return 1

    auth_url = f"{bridge.url}/?token={bridge.token}"
    try:
        if args.open:
            webbrowser.open(auth_url)

        if args.print_url:
            sys.stdout.write(auth_url + "\n")
            sys.stdout.flush()
            return 0

        fallback_note = (
            f" (port {args.port} was occupied; fell back to {bridge.port})"
            if bridge.port_fallback
            else ""
        )
        sys.stdout.write(
            f"Octopus Web Console listening on {bridge.url}{fallback_note}\n"
            f"Data directory : {bridge.data_dir}\n"
            f"Authenticated  : {auth_url}\n"
            "Press Ctrl+C to stop.\n"
        )
        sys.stdout.flush()

        stop_event = threading.Event()
        prev_int = signal.getsignal(signal.SIGINT)
        prev_term = signal.getsignal(signal.SIGTERM)

        def _handle_signal(_signum: int, _frame: Any) -> None:
            stop_event.set()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        try:
            while not stop_event.wait(timeout=0.5):
                pass
        finally:
            signal.signal(signal.SIGINT, prev_int)
            signal.signal(signal.SIGTERM, prev_term)
        return 0
    finally:
        bridge.stop()


if __name__ == "__main__":
    raise SystemExit(main())
