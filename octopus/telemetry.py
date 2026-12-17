"""Remote host & GPU telemetry probing, idle GPU selection, and idle-burn lifecycle evaluation."""

from __future__ import annotations

import asyncio
import math
import re
import time
from typing import Any

from octopus.models import ComputeNode, GpuProcess, GpuTelemetry, NodeTelemetry

_KNOWN_SECTIONS: frozenset[str] = frozenset(
    {
        "HOSTNAME",
        "CPU_CORES",
        "LOADAVG",
        "MEM",
        "DISK",
        "NVIDIA_GPU",
        "NVIDIA_PROCS",
    }
)

_NA_TOKENS: frozenset[str] = frozenset(
    {
        "",
        "n/a",
        "not supported",
        "none",
        "null",
        "-",
        "nan",
        "inf",
        "-inf",
        "unknown",
        "unknown error",
        "insufficient permissions",
    }
)

_UPTIME_LOAD_RE = re.compile(
    r"(?:load averages?|平均负载)\s*[:：]\s*([0-9]+(?:[.,][0-9]+)?)",
    re.IGNORECASE,
)
_PCT_TOKEN_RE = re.compile(r"^\d+%$")


def build_probe_command() -> str:
    """Return a single-shot POSIX shell command gathering host and NVIDIA GPU telemetry."""
    return "\n".join(
        [
            "LC_ALL=C; export LC_ALL",
            'echo "===HOSTNAME==="',
            "(hostname || uname -n || echo unknown) 2>/dev/null",
            'echo "===CPU_CORES==="',
            "(nproc || getconf _NPROCESSORS_ONLN || echo 1) 2>/dev/null",
            'echo "===LOADAVG==="',
            "(cat /proc/loadavg 2>/dev/null || uptime) 2>/dev/null || true",
            'echo "===MEM==="',
            "free -m 2>/dev/null || true",
            'echo "===DISK==="',
            "df -Pm . 2>/dev/null | tail -n 1 || true",
            'echo "===NVIDIA_GPU==="',
            (
                "if command -v nvidia-smi >/dev/null 2>&1; then "
                "nvidia-smi --query-gpu=index,name,uuid,memory.used,memory.total,"
                "utilization.gpu,utilization.memory,temperature.gpu,power.draw,power.limit "
                "--format=csv,noheader,nounits 2>/dev/null || echo QUERY_FAILED; fi"
            ),
            'echo "===NVIDIA_PROCS==="',
            (
                "if command -v nvidia-smi >/dev/null 2>&1; then "
                "nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory "
                "--format=csv,noheader,nounits 2>/dev/null || echo QUERY_FAILED; fi"
            ),
        ]
    )


def _parse_float(token: str) -> float:
    """Convert numeric tokens safely, mapping [N/A], [Not Supported], N/A, or empty strings to 0.0."""
    cleaned = token.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1].strip()
    if cleaned.lower() in _NA_TOKENS:
        return 0.0
    try:
        val = float(cleaned)
    except ValueError:
        return 0.0
    return val if math.isfinite(val) else 0.0


def _split_sections(stdout: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("===") and stripped.endswith("==="):
            candidate = stripped[3:-3].strip()
            if candidate in _KNOWN_SECTIONS:
                current = candidate
                sections.setdefault(current, [])
                continue
        if current is not None:
            sections[current].append(line)
    return sections


def _parse_hostname(lines: list[str]) -> str:
    for line in lines:
        s = line.strip()
        if s:
            return s
    return ""


def _parse_cpu_cores(lines: list[str]) -> int:
    for line in lines:
        s = line.strip()
        if not s:
            continue
        try:
            cores = int(s.split()[0])
            return max(0, cores)
        except ValueError:
            continue
    return 0


def _parse_loadavg_1m(lines: list[str]) -> float:
    for line in lines:
        s = line.strip()
        if not s:
            continue
        match = _UPTIME_LOAD_RE.search(s)
        if match:
            return _parse_float(match.group(1).replace(",", "."))
        first = s.split()[0].rstrip(",")
        try:
            val = float(first)
            if math.isfinite(val):
                return val
        except ValueError:
            continue
    return 0.0


def _parse_mem_mib(lines: list[str]) -> tuple[float, float]:
    """Return (ram_used_mib, ram_total_mib) from `free -m` output."""
    for line in lines:
        normalized = line.replace("：", ":").strip()
        if not normalized:
            continue
        lower = normalized.lower()
        if lower.startswith("mem:") or normalized.startswith("内存:"):
            after_colon = normalized.split(":", 1)[1]
            parts = after_colon.split()
            if len(parts) >= 2:
                total_mib = _parse_float(parts[0])
                used_mib = _parse_float(parts[1])
                return used_mib, total_mib
    return 0.0, 0.0


def _parse_disk_free_gib(lines: list[str]) -> float:
    """Parse available MiB column from `df -Pm .` and convert to GiB (`avail_mib / 1024.0`)."""
    for line in reversed(lines):
        parts = line.split()
        if len(parts) < 4:
            continue
        for idx, tok in enumerate(parts):
            if idx >= 3 and _PCT_TOKEN_RE.match(tok):
                try:
                    avail_mib = float(parts[idx - 1])
                    if math.isfinite(avail_mib) and avail_mib >= 0.0:
                        return avail_mib / 1024.0
                except ValueError:
                    break
        try:
            avail_mib = float(parts[3])
            if math.isfinite(avail_mib) and avail_mib >= 0.0:
                return avail_mib / 1024.0
        except ValueError:
            continue
    return 0.0


def _parse_gpus(lines: list[str]) -> tuple[list[GpuTelemetry], dict[str, int], dict[str, int]]:
    gpus: list[GpuTelemetry] = []
    uuid_to_index: dict[str, int] = {}
    uuid_to_index_lower: dict[str, int] = {}

    for line in lines:
        s = line.strip()
        if not s:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            gpu_idx = int(parts[0])
        except ValueError:
            continue
        if len(parts) < 10:
            parts.extend([""] * (10 - len(parts)))

        gpu = GpuTelemetry(
            index=gpu_idx,
            name=parts[1],
            uuid=parts[2],
            memory_used_mib=_parse_float(parts[3]),
            memory_total_mib=_parse_float(parts[4]),
            utilization_gpu_pct=_parse_float(parts[5]),
            utilization_mem_pct=_parse_float(parts[6]),
            temperature_c=_parse_float(parts[7]),
            power_draw_w=_parse_float(parts[8]),
            power_limit_w=_parse_float(parts[9]),
        )
        gpus.append(gpu)
        if gpu.uuid:
            uuid_to_index[gpu.uuid] = gpu.index
            uuid_to_index_lower[gpu.uuid.lower()] = gpu.index

    return gpus, uuid_to_index, uuid_to_index_lower


def _parse_processes(
    lines: list[str],
    uuid_to_index: dict[str, int],
    uuid_to_index_lower: dict[str, int],
) -> list[GpuProcess]:
    processes: list[GpuProcess] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        gpu_ref = parts[0]
        try:
            pid = int(parts[1])
        except ValueError:
            continue

        if len(parts) == 3:
            process_name = parts[2]
            used_mem_mib = 0.0
        else:
            process_name = ", ".join(parts[2:-1]).strip()
            used_mem_mib = _parse_float(parts[-1])

        if gpu_ref in uuid_to_index:
            gpu_index = uuid_to_index[gpu_ref]
        elif gpu_ref.lower() in uuid_to_index_lower:
            gpu_index = uuid_to_index_lower[gpu_ref.lower()]
        else:
            try:
                gpu_index = int(gpu_ref)
            except ValueError:
                gpu_index = -1

        processes.append(
            GpuProcess(
                gpu_index=gpu_index,
                pid=pid,
                process_name=process_name,
                used_memory_mib=used_mem_mib,
            )
        )
    return processes


def _valid_gpu_sample(sections: dict[str, list[str]], gpus: list[GpuTelemetry], processes: list[GpuProcess]) -> bool:
    """A failed query or N/A metric must never look like an idle GPU."""
    rows = [line for line in sections.get("NVIDIA_GPU", []) if line.strip()]
    if not gpus or len(rows) != len(gpus) or "NVIDIA_PROCS" not in sections:
        return False
    if len(processes) != sum(bool(line.strip()) for line in sections["NVIDIA_PROCS"]):
        return False
    for row, gpu in zip(rows, gpus):
        try:
            used, total, utilization = map(float, row.split(",")[3:6])
        except ValueError:
            return False
        if not gpu.uuid or not (0 <= used <= total and 0 < total < math.inf and 0 <= utilization <= 100):
            return False
    return True


def parse_probe_output(node_id: str, stdout: str, latency_ms: float = 0.0) -> NodeTelemetry:
    """Parse single-shot SSH probe stdout into a structured NodeTelemetry object."""
    sections = _split_sections(stdout)
    hostname = _parse_hostname(sections.get("HOSTNAME", []))
    cpu_cores = _parse_cpu_cores(sections.get("CPU_CORES", []))
    load_avg_1m = _parse_loadavg_1m(sections.get("LOADAVG", []))
    ram_used_mib, ram_total_mib = _parse_mem_mib(sections.get("MEM", []))
    disk_free_gib = _parse_disk_free_gib(sections.get("DISK", []))
    gpus, uuid_to_index, uuid_to_index_lower = _parse_gpus(sections.get("NVIDIA_GPU", []))
    processes = _parse_processes(
        sections.get("NVIDIA_PROCS", []),
        uuid_to_index=uuid_to_index,
        uuid_to_index_lower=uuid_to_index_lower,
    )

    return NodeTelemetry(
        node_id=node_id,
        reachable=True,
        latency_ms=latency_ms,
        gpus=gpus,
        processes=processes,
        gpu_sample_valid=_valid_gpu_sample(sections, gpus, processes),
        cpu_cores=cpu_cores,
        load_avg_1m=load_avg_1m,
        ram_used_mib=ram_used_mib,
        ram_total_mib=ram_total_mib,
        disk_free_gib=disk_free_gib,
        hostname=hostname,
        error=None,
    )


async def probe_node(node: ComputeNode, runner: Any, timeout: float = 15.0) -> NodeTelemetry:
    """Execute a single-shot telemetry probe on one remote ComputeNode."""
    started = time.monotonic()
    try:
        res = await runner.run(node, build_probe_command(), timeout=timeout)
    except Exception as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        return NodeTelemetry(
            node_id=node.node_id,
            reachable=False,
            latency_ms=elapsed_ms,
            error=str(exc).strip() or exc.__class__.__name__,
        )

    if res.exit_code != 0 or res.timed_out:
        err = res.stderr.strip()
        if not err:
            err = "timed out" if (res.timed_out and res.exit_code == 0) else f"exit {res.exit_code}"
        return NodeTelemetry(
            node_id=node.node_id,
            reachable=False,
            latency_ms=res.duration_sec * 1000.0,
            error=err,
        )

    return parse_probe_output(
        node.node_id,
        res.stdout,
        latency_ms=round(res.duration_sec * 1000.0, 2),
    )


async def probe_fleet(
    nodes: list[ComputeNode],
    runner: Any,
    timeout: float = 15.0,
    max_concurrency: int = 8,
) -> list[NodeTelemetry]:
    """Probe multiple ComputeNodes concurrently with bounded semaphore fan-out, preserving order."""
    if not nodes:
        return []
    sem = asyncio.Semaphore(max(1, int(max_concurrency)))

    async def _probe_one(node: ComputeNode) -> NodeTelemetry:
        async with sem:
            return await probe_node(node, runner, timeout=timeout)

    return list(await asyncio.gather(*(_probe_one(n) for n in nodes)))


def pick_idle_gpus(
    telemetry: NodeTelemetry,
    count: int = 1,
    min_free_mib: float = 4096.0,
    max_util_pct: float = 10.0,
) -> list[int]:
    """Select up to `count` least-utilized, highest-free-VRAM GPU indices on a node."""
    if not telemetry.reachable or count <= 0 or not telemetry.gpus:
        return []

    eligible = [
        gpu
        for gpu in telemetry.gpus
        if gpu.memory_free_mib >= min_free_mib and gpu.utilization_gpu_pct <= max_util_pct
    ]
    eligible.sort(key=lambda g: (g.utilization_gpu_pct, -g.memory_free_mib, g.index))
    return [g.index for g in eligible[:count]]


def evaluate_idle_lifecycle(
    node: ComputeNode,
    telemetry: NodeTelemetry,
    idle_since_ts: float | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Evaluate idle-burn status, alert threshold, and auto-shutdown triggers for a node."""
    now = time.time() if now_ts is None else float(now_ts)
    policy = node.lifecycle

    if not telemetry.reachable:
        return {
            "node_id": node.node_id,
            "is_idle": False,
            "idle_since": None,
            "idle_minutes": 0.0,
            "alert": False,
            "should_shutdown": False,
            "shutdown_command": None,
            "local_release_hook": None,
            "reason": f"node unreachable: {telemetry.error or 'unknown error'}",
        }

    if telemetry.gpus:
        threshold = policy.idle_gpu_util_threshold
        if telemetry.processes:
            is_idle = False
            reason = f"active GPU compute processes ({len(telemetry.processes)})"
        else:
            over_util = [g for g in telemetry.gpus if g.utilization_gpu_pct > threshold]
            if over_util:
                max_util = max(g.utilization_gpu_pct for g in over_util)
                is_idle = False
                reason = f"GPU utilization {max_util:.1f}% exceeds threshold {threshold:.1f}%"
            elif not all(g.is_idle(util_threshold=threshold) for g in telemetry.gpus):
                max_mem = max(g.memory_used_mib for g in telemetry.gpus)
                is_idle = False
                reason = f"GPU memory allocated ({max_mem:.0f} MiB > 512 MiB)"
            else:
                is_idle = True
                reason = ""
    else:
        if telemetry.load_avg_1m < 0.2:
            is_idle = True
            reason = ""
        else:
            is_idle = False
            reason = f"CPU load_avg_1m {telemetry.load_avg_1m:.2f} >= 0.20"

    if not is_idle:
        return {
            "node_id": node.node_id,
            "is_idle": False,
            "idle_since": None,
            "idle_minutes": 0.0,
            "alert": False,
            "should_shutdown": False,
            "shutdown_command": None,
            "local_release_hook": None,
            "reason": reason,
        }

    idle_since = now if idle_since_ts is None else float(idle_since_ts)
    idle_minutes = max(0.0, now - idle_since) / 60.0
    alert = idle_minutes >= policy.idle_timeout_minutes
    should_shutdown = bool(alert and policy.auto_shutdown_on_idle)

    if should_shutdown:
        idle_reason = (
            f"idle timeout exceeded ({idle_minutes:.1f}m >= {policy.idle_timeout_minutes}m); "
            "auto-shutdown requested"
        )
    elif alert:
        idle_reason = (
            f"idle timeout exceeded ({idle_minutes:.1f}m >= {policy.idle_timeout_minutes}m); "
            "alert triggered"
        )
    else:
        idle_reason = f"idle for {idle_minutes:.1f}m (< {policy.idle_timeout_minutes}m timeout)"

    return {
        "node_id": node.node_id,
        "is_idle": True,
        "idle_since": idle_since,
        "idle_minutes": idle_minutes,
        "alert": alert,
        "should_shutdown": should_shutdown,
        "shutdown_command": (policy.shutdown_command or None) if should_shutdown else None,
        "local_release_hook": policy.local_release_hook if should_shutdown else None,
        "reason": idle_reason,
    }
