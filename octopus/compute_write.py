"""Explicitly confirmed operations on already registered Octopus training nodes."""
from __future__ import annotations

import asyncio
import json
import re
import shlex
from typing import Annotated

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, Field, StrictInt

from octopus.compute_read import resolve_job, resolve_node
from octopus.job_metrics import query_cards
from octopus.jobs import JobManager
from octopus.monitor_snapshot import MonitorSnapshot


class Confirmation(BaseModel):
    confirm: bool = Field(description="我已检查目标和本次操作，同意执行。")


async def _confirm(ctx: Context, message: str) -> bool:
    try:
        response = await ctx.elicit(message=message, schema=Confirmation)
        return response.action == "accept" and response.data is not None and response.data.confirm is True
    except Exception:
        return False


def _error(message: str) -> CallToolResult:
    return CallToolResult(isError=True, content=[TextContent(type="text", text=message)])


def _result(source, job) -> CallToolResult:
    data = {"node_id": source._alias("node", job.node_id), "job_id": source._alias("job", job.job_id),
            "status": job.status, "gpu_indices": job.gpu_indices}
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(data))], structuredContent=data)


def register_compute_writes(mcp: FastMCP, source: MonitorSnapshot) -> None:
    writes = asyncio.Lock()
    annotations = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False,
                                  openWorldHint=True)
    meta = {"ui": {"visibility": ["model"]}}

    @mcp.tool(title="在现有 GPU 节点启动训练", annotations=annotations, meta=meta)
    async def octopus_launch_job(
        ctx: Context, node_id: str, script: str,
        gpu_indices: Annotated[list[StrictInt], Field(max_length=64)],
        args: list[str] | None = None,
    ) -> CallToolResult:
        """Start an existing Python training script on a registered node after interactive approval.
        Supply a relative .py path in the configured working directory, explicit GPU indices and
        separate argv strings. Multiple GPUs use torchrun. Never pass secrets or retry blindly."""
        args = args or []
        if (not re.fullmatch(r"[A-Za-z0-9_./-]{1,240}\.py", script)
                or script.startswith(("-", "/")) or ".." in script.split("/")
                or not gpu_indices or len(set(gpu_indices)) != len(gpu_indices) or min(gpu_indices) < 0
                or len(args) > 64 or sum(len(a) for a in args) > 2048
                or any(not a.isprintable() for a in args)):
            return _error("请使用工作目录内的 Python 脚本、独立的参数和不重复的 GPU 编号。")
        launcher = ["python3", "-u"] if len(gpu_indices) == 1 else [
            "torchrun", f"--nproc_per_node={len(gpu_indices)}"]
        command = shlex.join([*launcher, script, *args])
        try:
            node = resolve_node(source, node_id)
            prompt = (f"在 {node_id} 上启动训练，使用 GPU {gpu_indices}。可能产生算力费用。"
                      f"\n执行命令\n{command}\n不会在训练结束时自动关闭实例。")
            if not await _confirm(ctx, prompt):
                return _error("未获本次启动确认，没有提交任务。需要支持 MCP 确认表单的客户端。")
            async with writes:
                if node != resolve_node(source, node_id):
                    return _error("节点配置已变化，请重新查询。")
                cards = await query_cards(node, source.run)
                if any(i not in cards for i in gpu_indices):
                    return _error("无法确认所选 GPU，未提交任务。")
                manager = JobManager(source.directory)
                job = await manager.launch_job(node, source.run, command, gpu_indices=gpu_indices)
                source.changed = True
                return _result(source, job)
        except ValueError:
            return _error("目标或参数无效，请重新查询节点和任务。")
        except Exception:
            return _error("启动结果未确认。请先检查节点任务，避免重复提交。")

    @mcp.tool(title="停止指定训练任务", annotations=annotations, meta=meta)
    async def octopus_stop_job(ctx: Context, job_id: str) -> CallToolResult:
        """Stop one confirmed running Octopus job after interactive approval. The rental stays active."""
        try:
            job = resolve_job(source, job_id)
            node_id = source._alias("node", job.node_id)
            node = resolve_node(source, node_id)
            if job.status not in ("running", "unknown"):
                return _result(source, job)
            prompt = (f"停止 {node_id} 上的任务 {job_id}，GPU {job.gpu_indices}。"
                      "未保存的进度可能丢失，云端实例将继续运行和计费。")
            if not await _confirm(ctx, prompt):
                return _error("未获本次停止确认，没有停止任务。需要支持 MCP 确认表单的客户端。")
            async with writes:
                if node != resolve_node(source, node_id) or job != resolve_job(source, job_id):
                    return _error("目标已变化，请重新查询任务。")
                manager = JobManager(source.directory)
                current = await manager.refresh_job(job.job_id, node, source.run, persist=False)
                if current.status == "unknown":
                    return _error("暂时无法确认任务在运行，没有发送停止指令。")
                if current.status != "running":
                    return _result(source, current)
                stopped = await manager.stop_job(job.job_id, node, source.run, verify_process=True)
                source.changed = True
                return _result(source, stopped)
        except ValueError:
            return _error("无效的任务代号，请重新查询任务。")
        except Exception:
            return _error("停止结果未确认。请检查任务状态。")
