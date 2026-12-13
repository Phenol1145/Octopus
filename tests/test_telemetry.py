"""TDD test suite for octopus.telemetry."""

from __future__ import annotations

import asyncio
import subprocess
from typing import Any

import pytest

from octopus.models import (
    CommandResult,
    ComputeNode,
    GpuProcess,
    GpuTelemetry,
    LifecyclePolicy,
    NodeTelemetry,
)
from octopus.telemetry import (
    build_probe_command,
    evaluate_idle_lifecycle,
    parse_probe_output,
    pick_idle_gpus,
    probe_fleet,
    probe_node,
)


class FakeRunner:
    """Async SSH runner stub recording calls and concurrency."""

    def __init__(
        self,
        responses: dict[str, CommandResult],
        delays: dict[str, float] | None = None,
    ) -> None:
        self.responses = responses
        self.delays = delays or {}
        self.calls: list[tuple[str, str, float]] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def run(self, node: ComputeNode, command: str, timeout: float = 15.0) -> CommandResult:
        self.calls.append((node.node_id, command, timeout))
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            delay = self.delays.get(node.node_id, 0.0)
            if delay > 0:
                await asyncio.sleep(delay)
            return self.responses[node.node_id]
        finally:
            self.in_flight -= 1


def test_build_probe_command_contains_all_required_sections() -> None:
    cmd = build_probe_command()
    for marker in (
        "===HOSTNAME===",
        "===CPU_CORES===",
        "===LOADAVG===",
        "===MEM===",
        "===DISK===",
        "===NVIDIA_GPU===",
        "===NVIDIA_PROCS===",
    ):
        assert marker in cmd

    assert "hostname" in cmd
    assert "nproc || getconf _NPROCESSORS_ONLN || echo 1" in cmd
    assert "cat /proc/loadavg 2>/dev/null || uptime" in cmd
    assert "free -m" in cmd
    assert "df -Pm ." in cmd
    assert "--query-gpu=index,name,uuid,memory.used,memory.total,utilization.gpu,utilization.memory,temperature.gpu,power.draw,power.limit" in cmd
    assert "--query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory" in cmd


def test_build_probe_command_executes_cleanly_in_local_posix_sh() -> None:
    proc = subprocess.run(
        ["/bin/sh", "-c", build_probe_command()],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    telemetry = parse_probe_output("local-dev", proc.stdout, latency_ms=3.5)
    assert telemetry.reachable is True
    assert telemetry.node_id == "local-dev"
    assert telemetry.hostname != ""
    assert telemetry.cpu_cores >= 1
    assert telemetry.disk_free_gib > 0.0


def test_parse_probe_output_multi_gpu_and_processes() -> None:
    raw = """MOTD: Welcome to AutoDL GPU container
===HOSTNAME===
autodl-container-8899aa
===CPU_CORES===
64
===LOADAVG===
2.50 1.80 1.20 3/1024 55112
===MEM===
              total        used        free      shared  buff/cache   available
Mem:         257584       42100      150200         312       65284      213800
Swap:          8191           0        8191
===DISK===
/dev/nvme0n1p1 1048576 235520 813056 23% /root/autodl-tmp
===NVIDIA_GPU===
0, NVIDIA A100-SXM4-80GB, GPU-aaaa-0000, 41200, 81920, 88, 64, 67, 345.50, 400.00
1, NVIDIA A100-SXM4-80GB, GPU-bbbb-1111, 512, 81920, 0, 0, 32, 58.25, 400.00
2, NVIDIA A100-SXM4-80GB, GPU-cccc-2222, 12288, 81920, 15, 10, 44, 140.00, 400.00
===NVIDIA_PROCS===
GPU-aaaa-0000, 41001, python3, 40960
GPU-cccc-2222, 41055, /opt/conda/bin/python, 12000
1, 41099, custom_cuda_kernel, 256
"""
    tel = parse_probe_output("node-a100", raw, latency_ms=42.75)

    assert tel.node_id == "node-a100"
    assert tel.reachable is True
    assert tel.latency_ms == pytest.approx(42.75)
    assert tel.hostname == "autodl-container-8899aa"
    assert tel.cpu_cores == 64
    assert tel.load_avg_1m == pytest.approx(2.50)
    assert tel.ram_total_mib == pytest.approx(257584.0)
    assert tel.ram_used_mib == pytest.approx(42100.0)
    assert tel.disk_free_gib == pytest.approx(813056.0 / 1024.0)

    assert len(tel.gpus) == 3
    g0, g1, g2 = tel.gpus
    assert g0.index == 0
    assert g0.name == "NVIDIA A100-SXM4-80GB"
    assert g0.uuid == "GPU-aaaa-0000"
    assert g0.memory_used_mib == pytest.approx(41200.0)
    assert g0.memory_total_mib == pytest.approx(81920.0)
    assert g0.memory_free_mib == pytest.approx(40720.0)
    assert g0.utilization_gpu_pct == pytest.approx(88.0)
    assert g0.utilization_mem_pct == pytest.approx(64.0)
    assert g0.temperature_c == pytest.approx(67.0)
    assert g0.power_draw_w == pytest.approx(345.50)
    assert g0.power_limit_w == pytest.approx(400.00)

    assert g1.index == 1
    assert g1.memory_free_mib == pytest.approx(81408.0)
    assert g2.index == 2

    assert len(tel.processes) == 3
    assert tel.processes[0] == GpuProcess(
        gpu_index=0, pid=41001, process_name="python3", used_memory_mib=40960.0
    )
    assert tel.processes[1] == GpuProcess(
        gpu_index=2, pid=41055, process_name="/opt/conda/bin/python", used_memory_mib=12000.0
    )
    assert tel.processes[2] == GpuProcess(
        gpu_index=1, pid=41099, process_name="custom_cuda_kernel", used_memory_mib=256.0
    )


def test_parse_probe_output_handles_na_and_not_supported_tokens() -> None:
    raw = """===HOSTNAME===
vast-rtx4090
===CPU_CORES===
16
===LOADAVG===
0.05 0.10 0.08 1/200 1024
===MEM===
              total        used        free
Mem:          64000        8000       56000
===DISK===
overlay 204800 51200 153600 25% /
===NVIDIA_GPU===
0, NVIDIA GeForce RTX 4090, GPU-vgpu-0, [N/A], 24564, [Not Supported], N/A, [N/A], [Not Supported], 
===NVIDIA_PROCS===
GPU-vgpu-0, 7788, python -c import torch, os, [N/A]
"""
    tel = parse_probe_output("vast-1", raw)
    assert len(tel.gpus) == 1
    gpu = tel.gpus[0]
    assert gpu.index == 0
    assert gpu.memory_used_mib == 0.0
    assert gpu.memory_total_mib == pytest.approx(24564.0)
    assert gpu.utilization_gpu_pct == 0.0
    assert gpu.utilization_mem_pct == 0.0
    assert gpu.temperature_c == 0.0
    assert gpu.power_draw_w == 0.0
    assert gpu.power_limit_w == 0.0
    assert tel.disk_free_gib == pytest.approx(150.0)

    assert len(tel.processes) == 1
    assert tel.processes[0].gpu_index == 0
    assert tel.processes[0].pid == 7788
    assert tel.processes[0].process_name == "python -c import torch, os"
    assert tel.processes[0].used_memory_mib == 0.0


def test_parse_probe_output_cpu_only_slurm_login_node_with_uptime_fallback() -> None:
    raw = """===HOSTNAME===
slurm-login01.hpc.edu
===CPU_CORES===
32
===LOADAVG===
 11:15:27 up 42 days,  4:10, 18 users,  load average: 0.14, 0.22, 0.19
===MEM===
              total        used        free      shared  buff/cache   available
Mem:         128000       16500       90000         120       21500      110000
===DISK===
nfs-home:/export/users 5242880 4194304 1048576 80% /home/researcher
===NVIDIA_GPU===
===NVIDIA_PROCS===
"""
    tel = parse_probe_output("slurm-login", raw, latency_ms=18.2)
    assert tel.reachable is True
    assert tel.hostname == "slurm-login01.hpc.edu"
    assert tel.cpu_cores == 32
    assert tel.load_avg_1m == pytest.approx(0.14)
    assert tel.ram_total_mib == pytest.approx(128000.0)
    assert tel.ram_used_mib == pytest.approx(16500.0)
    assert tel.disk_free_gib == pytest.approx(1024.0)
    assert tel.gpus == []
    assert tel.processes == []
    assert tel.error is None


def test_probe_node_unreachable_and_timeout_handling() -> None:
    node = ComputeNode(node_id="dead-node", host="10.0.0.99")

    runner_err = FakeRunner(
        {
            "dead-node": CommandResult(
                node_id="dead-node",
                command="probe",
                exit_code=255,
                stdout="",
                stderr="ssh: connect to host 10.0.0.99 port 22: Connection refused\n",
                duration_sec=1.25,
                timed_out=False,
            )
        }
    )
    tel_err = asyncio.run(probe_node(node, runner_err, timeout=10.0))
    assert tel_err.reachable is False
    assert tel_err.node_id == "dead-node"
    assert tel_err.latency_ms == pytest.approx(1250.0)
    assert tel_err.error == "ssh: connect to host 10.0.0.99 port 22: Connection refused"
    assert runner_err.calls[0][2] == 10.0

    runner_empty_stderr = FakeRunner(
        {
            "dead-node": CommandResult(
                node_id="dead-node",
                command="probe",
                exit_code=255,
                stdout="",
                stderr="   ",
                duration_sec=0.5,
                timed_out=False,
            )
        }
    )
    tel_empty = asyncio.run(probe_node(node, runner_empty_stderr))
    assert tel_empty.reachable is False
    assert tel_empty.error == "exit 255"

    runner_timeout = FakeRunner(
        {
            "dead-node": CommandResult(
                node_id="dead-node",
                command="probe",
                exit_code=124,
                stdout="===HOSTNAME===\npartial\n",
                stderr="Command timed out after 15.0s",
                duration_sec=15.0,
                timed_out=True,
            )
        }
    )
    tel_timeout = asyncio.run(probe_node(node, runner_timeout))
    assert tel_timeout.reachable is False
    assert tel_timeout.latency_ms == pytest.approx(15000.0)
    assert "timed out" in (tel_timeout.error or "")


def test_probe_fleet_parallel_concurrency_and_order_preservation() -> None:
    nodes = [ComputeNode(node_id=f"n{i}", host=f"10.0.0.{i}") for i in range(5)]
    sample_stdout = """===HOSTNAME===
host
===CPU_CORES===
8
===LOADAVG===
0.10 0.10 0.10 1/100 1
===MEM===
Mem: 16000 4000 12000
===DISK===
/dev/sda1 102400 51200 51200 50% /
===NVIDIA_GPU===
===NVIDIA_PROCS===
"""
    responses: dict[str, CommandResult] = {}
    for i, n in enumerate(nodes):
        if i == 2:
            responses[n.node_id] = CommandResult(
                node_id=n.node_id,
                command="probe",
                exit_code=255,
                stdout="",
                stderr="No route to host",
                duration_sec=0.04,
            )
        else:
            responses[n.node_id] = CommandResult(
                node_id=n.node_id,
                command="probe",
                exit_code=0,
                stdout=sample_stdout.replace("host", f"host-{i}"),
                stderr="",
                duration_sec=0.05,
            )

    # Reverse delays so early nodes finish slower than later nodes; output order must still match input.
    delays = {"n0": 0.06, "n1": 0.05, "n2": 0.01, "n3": 0.03, "n4": 0.02}
    runner = FakeRunner(responses=responses, delays=delays)

    results = asyncio.run(probe_fleet(nodes, runner, timeout=12.0, max_concurrency=2))

    assert [r.node_id for r in results] == ["n0", "n1", "n2", "n3", "n4"]
    assert results[0].reachable is True and results[0].hostname == "host-0"
    assert results[2].reachable is False and results[2].error == "No route to host"
    assert results[4].reachable is True and results[4].hostname == "host-4"
    assert runner.max_in_flight == 2


def test_pick_idle_gpus_filters_and_sorts_deterministically() -> None:
    telemetry = NodeTelemetry(
        node_id="multi-gpu",
        reachable=True,
        gpus=[
            # Busy GPU (exceeds max_util_pct=10)
            GpuTelemetry(index=0, name="A100", memory_used_mib=1000, memory_total_mib=81920, utilization_gpu_pct=45.0),
            # Low free memory (< 16384 MiB)
            GpuTelemetry(index=1, name="A100", memory_used_mib=70000, memory_total_mib=81920, utilization_gpu_pct=0.0),
            # Eligible: util 4%, free 70000
            GpuTelemetry(index=2, name="A100", memory_used_mib=11920, memory_total_mib=81920, utilization_gpu_pct=4.0),
            # Eligible: util 0%, free 60000
            GpuTelemetry(index=3, name="A100", memory_used_mib=21920, memory_total_mib=81920, utilization_gpu_pct=0.0),
            # Eligible: util 0%, free 80000 (index 5)
            GpuTelemetry(index=5, name="A100", memory_used_mib=1920, memory_total_mib=81920, utilization_gpu_pct=0.0),
            # Eligible: util 0%, free 80000 (index 4 - wins tie-break on index ASC)
            GpuTelemetry(index=4, name="A100", memory_used_mib=1920, memory_total_mib=81920, utilization_gpu_pct=0.0),
        ],
    )

    picked_all = pick_idle_gpus(telemetry, count=10, min_free_mib=16384.0, max_util_pct=10.0)
    assert picked_all == [4, 5, 3, 2]

    picked_two = pick_idle_gpus(telemetry, count=2, min_free_mib=16384.0, max_util_pct=10.0)
    assert picked_two == [4, 5]

    assert pick_idle_gpus(telemetry, count=0) == []

    unreachable = NodeTelemetry(node_id="down", reachable=False, gpus=telemetry.gpus)
    assert pick_idle_gpus(unreachable, count=2) == []


def test_evaluate_idle_lifecycle_gpu_transitions_alert_and_shutdown() -> None:
    node = ComputeNode(
        node_id="gpu-1",
        host="10.0.0.10",
        lifecycle=LifecyclePolicy(
            idle_gpu_util_threshold=5.0,
            idle_timeout_minutes=15,
            auto_shutdown_on_idle=True,
            shutdown_command="sudo -n shutdown -h now",
            local_release_hook="autodl-release gpu-1",
        ),
    )
    idle_tel = NodeTelemetry(
        node_id="gpu-1",
        reachable=True,
        gpus=[
            GpuTelemetry(index=0, name="RTX 4090", memory_used_mib=120.0, memory_total_mib=24564.0, utilization_gpu_pct=2.0),
            GpuTelemetry(index=1, name="RTX 4090", memory_used_mib=80.0, memory_total_mib=24564.0, utilization_gpu_pct=0.0),
        ],
        processes=[],
    )

    # 1. Newly idle
    r1 = evaluate_idle_lifecycle(node, idle_tel, idle_since_ts=None, now_ts=1000.0)
    assert r1["node_id"] == "gpu-1"
    assert r1["is_idle"] is True
    assert r1["idle_since"] == pytest.approx(1000.0)
    assert r1["idle_minutes"] == pytest.approx(0.0)
    assert r1["alert"] is False
    assert r1["should_shutdown"] is False
    assert r1["shutdown_command"] is None
    assert r1["local_release_hook"] is None

    # 2. Still idle after 10 minutes (< 15m timeout)
    r2 = evaluate_idle_lifecycle(node, idle_tel, idle_since_ts=r1["idle_since"], now_ts=1600.0)
    assert r2["is_idle"] is True
    assert r2["idle_since"] == pytest.approx(1000.0)
    assert r2["idle_minutes"] == pytest.approx(10.0)
    assert r2["alert"] is False
    assert r2["should_shutdown"] is False

    # 3. Idle for 15 minutes (>= 15m timeout) with auto_shutdown_on_idle=True
    r3 = evaluate_idle_lifecycle(node, idle_tel, idle_since_ts=r2["idle_since"], now_ts=1900.0)
    assert r3["is_idle"] is True
    assert r3["idle_since"] == pytest.approx(1000.0)
    assert r3["idle_minutes"] == pytest.approx(15.0)
    assert r3["alert"] is True
    assert r3["should_shutdown"] is True
    assert r3["shutdown_command"] == "sudo -n shutdown -h now"
    assert r3["local_release_hook"] == "autodl-release gpu-1"

    # 4. Alert without auto_shutdown_on_idle
    alert_only_node = ComputeNode(
        node_id="gpu-1",
        host="10.0.0.10",
        lifecycle=LifecyclePolicy(
            idle_gpu_util_threshold=5.0,
            idle_timeout_minutes=15,
            auto_shutdown_on_idle=False,
        ),
    )
    r4 = evaluate_idle_lifecycle(alert_only_node, idle_tel, idle_since_ts=1000.0, now_ts=2000.0)
    assert r4["alert"] is True
    assert r4["should_shutdown"] is False
    assert r4["shutdown_command"] is None

    # 5. Active compute process marks node busy even at 0% GPU utilization
    busy_proc_tel = NodeTelemetry(
        node_id="gpu-1",
        reachable=True,
        gpus=idle_tel.gpus,
        processes=[GpuProcess(gpu_index=0, pid=1234, process_name="python3", used_memory_mib=200.0)],
    )
    r5 = evaluate_idle_lifecycle(node, busy_proc_tel, idle_since_ts=1000.0, now_ts=2000.0)
    assert r5["is_idle"] is False
    assert r5["idle_since"] is None
    assert r5["idle_minutes"] == 0.0
    assert r5["alert"] is False
    assert r5["should_shutdown"] is False

    # 6. Empty processes list but heavy VRAM usage fails gpu.is_idle()
    vram_held_tel = NodeTelemetry(
        node_id="gpu-1",
        reachable=True,
        gpus=[
            GpuTelemetry(index=0, name="RTX 4090", memory_used_mib=18000.0, memory_total_mib=24564.0, utilization_gpu_pct=0.0),
        ],
        processes=[],
    )
    r6 = evaluate_idle_lifecycle(node, vram_held_tel, idle_since_ts=1000.0, now_ts=2000.0)
    assert r6["is_idle"] is False
    assert r6["idle_since"] is None


def test_evaluate_idle_lifecycle_cpu_only_and_unreachable_nodes() -> None:
    cpu_node = ComputeNode(
        node_id="cpu-login",
        host="10.0.0.20",
        role="slurm_login",
        lifecycle=LifecyclePolicy(idle_timeout_minutes=10, auto_shutdown_on_idle=False),
    )

    cpu_idle_tel = NodeTelemetry(node_id="cpu-login", reachable=True, gpus=[], load_avg_1m=0.08)
    res_idle = evaluate_idle_lifecycle(cpu_node, cpu_idle_tel, idle_since_ts=100.0, now_ts=760.0)
    assert res_idle["is_idle"] is True
    assert res_idle["idle_since"] == pytest.approx(100.0)
    assert res_idle["idle_minutes"] == pytest.approx(11.0)
    assert res_idle["alert"] is True
    assert res_idle["should_shutdown"] is False

    cpu_busy_tel = NodeTelemetry(node_id="cpu-login", reachable=True, gpus=[], load_avg_1m=0.25)
    res_busy = evaluate_idle_lifecycle(cpu_node, cpu_busy_tel, idle_since_ts=100.0, now_ts=760.0)
    assert res_busy["is_idle"] is False
    assert res_busy["idle_since"] is None
    assert res_busy["idle_minutes"] == 0.0
    assert res_busy["alert"] is False

    down_tel = NodeTelemetry(node_id="cpu-login", reachable=False, error="Connection timed out")
    res_down = evaluate_idle_lifecycle(cpu_node, down_tel, idle_since_ts=100.0, now_ts=760.0)
    assert res_down["is_idle"] is False
    assert res_down["idle_since"] is None
    assert res_down["idle_minutes"] == 0.0
    assert res_down["alert"] is False
    assert res_down["should_shutdown"] is False
    assert "unreachable" in res_down["reason"].lower()


def test_parse_probe_output_ignores_driver_failure_noise_and_probe_happy_path() -> None:
    noisy_stdout = """===HOSTNAME===
broken-driver-node
===CPU_CORES===
12
===LOADAVG===
11:00  up 1 day, 2 users, load averages: 0.05 0.04 0.01
===MEM===
Mem: 32768 4096 28672
===DISK===
/dev/sda1 204800 102400 102400 50% /
===NVIDIA_GPU===
NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver.
===NVIDIA_PROCS===
No running processes found
"""
    node = ComputeNode(node_id="broken-drv", host="10.0.0.55")
    runner = FakeRunner(
        {
            "broken-drv": CommandResult(
                node_id="broken-drv",
                command="probe",
                exit_code=0,
                stdout=noisy_stdout,
                stderr="",
                duration_sec=0.123456,
                timed_out=False,
            )
        }
    )
    tel = asyncio.run(probe_node(node, runner))
    assert tel.reachable is True
    assert tel.latency_ms == pytest.approx(123.46)
    assert tel.hostname == "broken-driver-node"
    assert tel.gpus == []
    assert tel.processes == []
    assert asyncio.run(probe_fleet([], runner)) == []


def test_evaluate_idle_lifecycle_multi_gpu_one_gpu_over_util_threshold() -> None:
    node = ComputeNode(
        node_id="multi-1",
        host="10.0.0.77",
        lifecycle=LifecyclePolicy(idle_gpu_util_threshold=5.0, idle_timeout_minutes=15),
    )
    partial_busy_tel = NodeTelemetry(
        node_id="multi-1",
        reachable=True,
        gpus=[
            GpuTelemetry(index=0, name="A100", memory_used_mib=10.0, memory_total_mib=81920.0, utilization_gpu_pct=0.0),
            GpuTelemetry(index=1, name="A100", memory_used_mib=10.0, memory_total_mib=81920.0, utilization_gpu_pct=12.0),
        ],
        processes=[],
    )
    res = evaluate_idle_lifecycle(node, partial_busy_tel, idle_since_ts=500.0, now_ts=1500.0)
    assert res["is_idle"] is False
    assert res["idle_since"] is None
    assert res["idle_minutes"] == 0.0
    assert res["alert"] is False

