"""ChatGPT compute tools and a read-only dashboard, independent of the full server."""
from __future__ import annotations

import argparse
import asyncio
from importlib.resources import files
from pathlib import Path
import time
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from octopus.monitor_snapshot import MonitorSnapshot, demo_snapshot
from octopus.compute_read import register_compute_reads
from octopus.compute_write import register_compute_writes

APP_URI = "ui://octopus/chatgpt-monitor-v1.html"
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)


def _error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], isError=True)


class MonitorMCP(FastMCP):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        # Reject surplus arguments on the parameterless widget endpoints.
        if arguments and name in ("octopus_dashboard", "octopus_monitor_refresh"):
            return _error("监控工具无需参数。")
        return await super().call_tool(name, arguments)


def create_monitor(data_dir: str | Path | None = None, *, port: int = 8787, manage: bool = False) -> FastMCP:
    if manage and data_dir is None:
        raise ValueError("Management requires an existing data directory")
    source = MonitorSnapshot(data_dir) if data_dir is not None else None
    mcp = MonitorMCP(
        "Octopus Compute",
        instructions=(
            "For live compute, list nodes first and use only the returned aliases. Probe GPUs before "
            "launching jobs. Start or stop only the requested job, after confirmation. Never submit secrets. "
            "Call octopus_dashboard to show per-GPU readings, progress, loss and cost. "
            "Unknown status is not idle. Label synthetic demos. Stopping a job does not release the node."
        ),
        host="127.0.0.1", port=port, stateless_http=True, json_response=True, log_level="WARNING",
    )

    @mcp.resource(
        APP_URI, name="Octopus training monitor", mime_type="text/html;profile=mcp-app",
        meta={"ui": {"prefersBorder": True, "csp": {"connectDomains": [], "resourceDomains": []}}},
    )
    def monitor_html() -> str:
        packaged = files("octopus").joinpath("chatgpt.html")
        if packaged.is_file():
            return packaged.read_text(encoding="utf-8")
        html = Path(__file__).resolve().parent.parent / "ui" / "dist" / "chatgpt.html"
        if not html.is_file():
            raise RuntimeError("Build the Octopus ChatGPT widget with npm run build --prefix ui.")
        return html.read_text(encoding="utf-8")

    # Several open conversations can request updates at once. Coalesce reads
    # without sharing state with the management process.
    lock = asyncio.Lock()
    cached: dict[str, Any] | None = None
    valid_until = 0.0
    if source is not None:
        register_compute_reads(mcp, source)
        if manage:
            register_compute_writes(mcp, source)

    async def sample(*, initial: bool) -> CallToolResult:
        nonlocal valid_until, cached
        try:
            if source is None:
                data = await demo_snapshot(include_history=initial)
            else:
                async with lock:
                    if cached is None or time.monotonic() >= valid_until or source.changed:
                        source.changed = False
                        cached = await source.read()
                        valid_until = time.monotonic() + 5
                    data = cached.copy()
            history = data.pop("metric_history", None)
            label = "Octopus 四卡模拟数据，未连接真实节点" if data["demo"] else "Octopus 只读监控"
            message = f"{label}，共 {len(data['jobs'])} 个运行中或状态待确认的任务。"
            return CallToolResult(
                content=[TextContent(type="text", text=message)],
                structuredContent=data,
                _meta={"metric_history": history} if initial and history else None,
            )
        except Exception:
            # Registry, log and SSH errors may contain pathnames, command lines or credentials.
            return _error("暂时无法读取 Octopus 监控数据。请在本机检查数据目录和节点连接。")

    @mcp.tool(
        title="Octopus 训练监控", annotations=READ_ONLY,
        meta={"ui": {"resourceUri": APP_URI}, "openai/outputTemplate": APP_URI},
    )
    async def octopus_dashboard() -> CallToolResult:
        """Show active Octopus tasks, per-GPU usage and VRAM, progress, latest loss and cost."""
        return await sample(initial=True)

    @mcp.tool(
        title="更新监控指标", annotations=READ_ONLY,
        meta={"ui": {"visibility": ["app"]}, "openai/widgetAccessible": True},
    )
    async def octopus_monitor_refresh() -> CallToolResult:
        """Read the latest metrics for the open Octopus monitor."""
        return await sample(initial=False)

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="Use synthetic data without accessing any node.")
    mode.add_argument("--data-dir", type=Path, help="Existing Octopus data directory for read-only observation.")
    parser.add_argument("--manage", action="store_true", help="Enable confirmed job launch and stop over local stdio.")
    parser.add_argument("--http", action="store_true", help="Serve /mcp on loopback for private tunnel testing.")
    parser.add_argument("--port", default=8787, type=int)
    args = parser.parse_args()
    if args.data_dir:
        args.data_dir = args.data_dir.expanduser()
        if not all((args.data_dir / name).is_file() for name in ("nodes.json", "jobs.json")):
            parser.error("Select an existing Octopus directory containing nodes.json and jobs.json.")
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    if args.manage and (args.demo or args.http):
        parser.error("--manage requires --data-dir and local stdio")
    create_monitor(args.data_dir, port=args.port, manage=args.manage).run(
        transport="streamable-http" if args.http else "stdio")


if __name__ == "__main__":
    main()
