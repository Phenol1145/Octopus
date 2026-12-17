"""TDD test suite for detached remote job execution (octopus/jobs.py) and Slurm orchestration (octopus/slurm.py)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import signal
import sys
import textwrap
import time
from typing import Any

import pytest

import octopus.jobs as jobs
from octopus.jobs import JobManager, build_detached_launch_script
from octopus.models import (
    CommandResult,
    ComputeNode,
    LifecyclePolicy,
    RemoteJob,
    SlurmJobSpec,
    SlurmJobStatus,
)
from octopus.slurm import (
    SlurmClient,
    parse_sacct_output,
    parse_sbatch_submit,
    parse_sinfo_output,
    parse_squeue_output,
    render_sbatch_script,
)


# ---------------------------------------------------------------------------
# Test Helpers: Isolated Local Bash Runner & Deterministic Headless tmux Shim
# ---------------------------------------------------------------------------


def _make_isolated_bin(base_dir: Path, *, include_fake_tmux: bool) -> str:
    """Create a deterministic PATH directory with standard POSIX tools and optional headless tmux."""
    bin_dir = base_dir / ("bin_with_tmux" if include_fake_tmux else "bin_no_tmux")
    bin_dir.mkdir(parents=True, exist_ok=True)

    for sys_dir in (Path("/bin"), Path("/usr/bin")):
        if not sys_dir.is_dir():
            continue
        for entry in sys_dir.iterdir():
            if entry.name == "tmux":
                continue
            dest = bin_dir / entry.name
            if not dest.exists():
                try:
                    dest.symlink_to(entry)
                except OSError:
                    pass

    if include_fake_tmux:
        tmux_script = bin_dir / "tmux"
        tmux_script.write_text(
            f"#!{sys.executable}\n"
            + textwrap.dedent(
                """
                import os
                import signal
                import subprocess
                import sys
                from pathlib import Path

                args = sys.argv[1:]
                if not args:
                    sys.exit(1)

                state_dir = Path(os.environ["HOME"]) / ".fake_tmux"
                state_dir.mkdir(parents=True, exist_ok=True)

                sub = args[0]
                if sub == "new-session":
                    sess = args[args.index("-s") + 1]
                    cmd = args[-1]
                    proc = subprocess.Popen(
                        ["/bin/bash", "-c", cmd],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        env=os.environ.copy(),
                    )
                    (state_dir / f"{sess}.pid").write_text(str(proc.pid))
                    sys.exit(0)

                if sub == "list-panes":
                    sess = args[args.index("-t") + 1]
                    pf = state_dir / f"{sess}.pid"
                    if not pf.exists():
                        sys.exit(1)
                    print(pf.read_text().strip())
                    sys.exit(0)

                if sub == "has-session":
                    sess = args[args.index("-t") + 1]
                    pf = state_dir / f"{sess}.pid"
                    if not pf.exists():
                        sys.exit(1)
                    pid = int(pf.read_text().strip())
                    try:
                        os.kill(pid, 0)
                    except OSError:
                        pf.unlink(missing_ok=True)
                        sys.exit(1)
                    sys.exit(0)

                if sub == "kill-session":
                    sess = args[args.index("-t") + 1]
                    pf = state_dir / f"{sess}.pid"
                    if not pf.exists():
                        sys.exit(1)
                    pid = int(pf.read_text().strip())
                    for sig in (signal.SIGTERM, signal.SIGKILL):
                        try:
                            os.killpg(pid, sig)
                        except OSError:
                            try:
                                os.kill(pid, sig)
                            except OSError:
                                pass
                    pf.unlink(missing_ok=True)
                    sys.exit(0)

                sys.exit(1)
                """
            ),
            encoding="utf-8",
        )
        tmux_script.chmod(0o755)

    return str(bin_dir)


class LocalBashRunner:
    """Executes remote shell commands locally inside an isolated $HOME directory."""

    def __init__(self, remote_home: Path, path_env: str) -> None:
        self.remote_home = remote_home
        self.remote_home.mkdir(parents=True, exist_ok=True)
        self.path_env = path_env
        self.commands: list[tuple[str, str]] = []

    async def run(
        self,
        node: ComputeNode,
        command: str,
        stdin_data: str | None = None,
    ) -> CommandResult:
        self.commands.append((node.node_id, command))
        t0 = time.monotonic()
        env = os.environ.copy()
        env["HOME"] = str(self.remote_home)
        env["PATH"] = self.path_env
        proc = await asyncio.create_subprocess_exec(
            "/bin/bash",
            "-c",
            command,
            stdin=asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        in_bytes = stdin_data.encode("utf-8") if stdin_data is not None else None
        out_b, err_b = await proc.communicate(input=in_bytes)
        return CommandResult(
            node_id=node.node_id,
            command=command,
            exit_code=int(proc.returncode or 0),
            stdout=out_b.decode("utf-8", errors="replace"),
            stderr=err_b.decode("utf-8", errors="replace"),
            duration_sec=time.monotonic() - t0,
        )


async def _wait_until(predicate, timeout: float = 3.0, interval: float = 0.05) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = predicate()
        if asyncio.iscoroutine(res):
            res = await res
        if res:
            return
        await asyncio.sleep(interval)
    raise AssertionError("Timed out waiting for condition")


# ---------------------------------------------------------------------------
# 1. Detached Launch Script Generation & End-to-End Execution Tests
# ---------------------------------------------------------------------------


def test_build_detached_launch_script_contents_and_flags():
    script = build_detached_launch_script(
        job_id="job-alpha",
        command="python train.py --epochs 5",
        workdir="~/projects/llm",
        gpu_indices=[0, 2],
        env_vars={"WANDB_MODE": "offline", "GREETING": "hi 'octopus' $1"},
        auto_shutdown=True,
        shutdown_cmd="sudo -n shutdown -h now || shutdown -h now",
    )
    assert ".octopus/jobs/job-alpha" in script
    assert "run.sh" in script
    assert "$HOME/projects/llm" in script
    assert "CUDA_VISIBLE_DEVICES" in script
    assert "0,2" in script
    assert "WANDB_MODE" in script
    assert "oct_job-alpha" in script
    assert "tmux new-session" in script
    assert "nohup bash" in script
    assert "BACKEND=tmux" in script
    assert "BACKEND=nohup" in script
    assert "sudo -n shutdown -h now || shutdown -h now" in script

    script_no_gpu_no_shutdown = build_detached_launch_script(
        job_id="job-cpu",
        command="echo cpu-only",
        workdir="/tmp/work",
        gpu_indices=None,
        env_vars=None,
        auto_shutdown=False,
    )
    assert "CUDA_VISIBLE_DEVICES" not in script_no_gpu_no_shutdown
    assert "shutdown -h now" not in script_no_gpu_no_shutdown


def test_job_manager_nohup_fallback_cuda_env_and_auto_shutdown(tmp_path: Path):
    async def _scenario():
        remote_home = tmp_path / "remote_home"
        data_dir = tmp_path / "state"
        path_no_tmux = _make_isolated_bin(tmp_path, include_fake_tmux=False)
        runner = LocalBashRunner(remote_home, path_no_tmux)

        shutdown_marker = remote_home / "did_shutdown.flag"
        node = ComputeNode(
            node_id="autodl-4090-1",
            host="127.0.0.1",
            workdir="~/default_ws",
            lifecycle=LifecyclePolicy(shutdown_command=f'printf "off" > "{shutdown_marker}"'),
        )
        mgr = JobManager(data_dir)

        job = await mgr.launch_job(
            node=node,
            runner=runner,
            command='printf "CVD=%s|TAG=%s|PWD=%s\\n" "$CUDA_VISIBLE_DEVICES" "$EXP_TAG" "$PWD"',
            name="ablation-nohup",
            workdir="~/exp_dir",
            gpu_indices=[1, 3],
            env_vars={"EXP_TAG": "lr=3e-4 $raw"},
            project="octopus",
            experiment="exp-01",
            auto_shutdown=True,
        )
        assert job.backend == "nohup"
        assert job.tmux_session is None
        assert isinstance(job.pid, int) and job.pid > 0
        assert job.gpu_indices == [1, 3]
        assert job.project == "octopus"
        assert job.experiment == "exp-01"
        assert job.auto_shutdown is True

        async def _completed() -> bool:
            refreshed = await mgr.refresh_job(job.job_id, node, runner)
            return refreshed.status == "succeeded"

        await _wait_until(_completed)
        final_job = mgr.get_job(job.job_id)
        assert final_job.status == "succeeded"
        assert final_job.exit_code == 0
        assert final_job.finished_at is not None and final_job.finished_at > 0

        logs = await mgr.tail_logs(job.job_id, node, runner, lines=20)
        assert f"CVD=1,3|TAG=lr=3e-4 $raw|PWD={remote_home}/exp_dir" in logs

        # Auto-shutdown hook must execute right after recording exit_code
        await _wait_until(lambda: shutdown_marker.exists())
        assert shutdown_marker.read_text(encoding="utf-8") == "off"

    asyncio.run(_scenario())


@pytest.mark.parametrize("use_tmux", [False, True])
def test_auto_shutdown_only_after_last_detached_job_finishes(tmp_path: Path, use_tmux: bool):
    async def _scenario():
        home = tmp_path / "home"
        runner = LocalBashRunner(home, _make_isolated_bin(tmp_path, include_fake_tmux=use_tmux))
        node = ComputeNode(
            node_id="test", host="test.invalid",
            lifecycle=LifecyclePolicy(shutdown_command='echo called >> "$HOME/hooks"'),
        )
        mgr = JobManager(tmp_path / "state")
        release = home / "release"
        try:
            slow, fast = await mgr.launch_parallel_jobs([
                {"node": node, "auto_shutdown": True,
                 "command": 'for i in {1..200}; do test -e "$HOME/release" && exit 0; sleep 0.05; done; exit 1'},
                {"node": node, "auto_shutdown": True, "command": "true"},
            ], runner)
            root = home / ".octopus/jobs"
            await _wait_until(lambda: (root / fast.job_id / "exit_code").exists())
            assert not (root / slow.job_id / "exit_code").exists()
            assert not (home / "hooks").exists()
        finally:
            release.touch()
        await _wait_until(lambda: (home / "hooks").exists())
        assert (root / slow.job_id / "exit_code").read_text().strip() == "0"
        assert (home / "hooks").read_text().splitlines() == ["called"]

    asyncio.run(_scenario())


def test_auto_shutdown_skips_failure_and_pending_batch_peer(tmp_path: Path):
    async def _scenario():
        home = tmp_path / "home"
        runner = LocalBashRunner(home, _make_isolated_bin(tmp_path, include_fake_tmux=True))
        node = ComputeNode(
            node_id="test", host="test.invalid",
            lifecycle=LifecyclePolicy(shutdown_command='echo called >> "$HOME/hooks"'),
        )
        mgr = JobManager(tmp_path / "state")
        failed = await mgr.launch_job(node, runner, "exit 23", auto_shutdown=True)
        root = home / ".octopus/jobs"
        await _wait_until(lambda: (root / failed.job_id / "exit_code").exists())
        assert (root / failed.job_id / "exit_code").read_text().strip() == "23"
        assert not (home / "hooks").exists()
        # Only one launch can be submitted at a time; the first may finish
        # even before the second launch has been sent over SSH.
        first, last = await mgr.launch_parallel_jobs([
            {"node": node, "auto_shutdown": True, "command": "true"},
            {"node": node, "auto_shutdown": True, "command": 'test ! -e "$HOME/hooks"'},
        ], runner, max_concurrency=1)
        await _wait_until(lambda: (root / last.job_id / "exit_code").exists())
        assert (root / first.job_id / "exit_code").read_text().strip() == "0"
        assert (root / last.job_id / "exit_code").read_text().strip() == "0"
        await _wait_until(lambda: (home / "hooks").exists())
        assert (home / "hooks").read_text().splitlines() == ["called"]

    asyncio.run(_scenario())


def test_idle_shutdown_refuses_uncertain_remote_state_and_propagates_hook_status(tmp_path: Path):
    async def _scenario():
        home = tmp_path / "home"
        runner = LocalBashRunner(home, _make_isolated_bin(tmp_path, include_fake_tmux=False))
        node = ComputeNode(node_id="test", host="test.invalid")
        script = jobs.build_idle_shutdown_script('echo called >> "$HOME/hooks"')
        assert (await runner.run(node, script)).exit_code == 0
        job = home / ".octopus/jobs/job-existing"
        job.mkdir(parents=True)
        for state in (None, "", "broken", "0\n1", "256"):
            if state is not None:
                (job / "exit_code").write_text(state)
            assert (await runner.run(node, script)).exit_code != 0
        assert (home / "hooks").read_text().splitlines() == ["called"]
        (job / "exit_code").write_text("17\n")
        assert (await runner.run(node, jobs.build_idle_shutdown_script("exit 42"))).exit_code == 42
        assert (await runner.run(node, script)).exit_code == 0
        assert (home / "hooks").read_text().splitlines() == ["called", "called"]

    asyncio.run(_scenario())


def test_launch_refused_while_shutdown_hook_is_running(tmp_path: Path):
    async def _scenario():
        home = tmp_path / "home"
        runner = LocalBashRunner(home, _make_isolated_bin(tmp_path, include_fake_tmux=False))
        node = ComputeNode(node_id="test", host="test.invalid")
        mgr = JobManager(tmp_path / "state")
        script = jobs.build_idle_shutdown_script(
            'touch "$HOME/started"; for i in {1..200}; do test -e "$HOME/release" && exit 0; sleep 0.05; done; exit 1'
        )
        task = asyncio.create_task(runner.run(node, script))
        try:
            await _wait_until(lambda: (home / "started").exists())
            with pytest.raises(RuntimeError):
                await mgr.launch_job(node, runner, 'touch "$HOME/unsafe"')
        finally:
            (home / "release").touch()
            assert (await task).exit_code == 0
        assert not (home / "unsafe").exists()
        assert (await runner.run(node, jobs.build_idle_shutdown_script("true"))).exit_code == 0

    asyncio.run(_scenario())


def test_job_manager_tmux_backend_running_refresh_and_stop(tmp_path: Path):
    async def _scenario():
        remote_home = tmp_path / "remote_home_tmux"
        data_dir = tmp_path / "state_tmux"
        path_with_tmux = _make_isolated_bin(tmp_path, include_fake_tmux=True)
        runner = LocalBashRunner(remote_home, path_with_tmux)

        node = ComputeNode(node_id="runpod-h100", host="127.0.0.1", workdir="~/train_ws")
        mgr = JobManager(data_dir)

        job = await mgr.launch_job(
            node=node,
            runner=runner,
            command='echo "EPOCH_1_READY"; sleep 30',
            name="long-train",
            gpu_indices=[0],
        )
        assert job.backend == "tmux"
        assert job.tmux_session == f"oct_{job.job_id}"
        assert isinstance(job.pid, int) and job.pid > 0

        await _wait_until(
            lambda: (remote_home / ".octopus" / "jobs" / job.job_id / "stdout.log").exists()
            and "EPOCH_1_READY"
            in (remote_home / ".octopus" / "jobs" / job.job_id / "stdout.log").read_text(encoding="utf-8")
        )

        # Single-command refresh check while still running
        cmds_before = len(runner.commands)
        running_job = await mgr.refresh_job(job.job_id, node, runner)
        assert len(runner.commands) - cmds_before == 1
        assert running_job.status == "running"
        assert running_job.exit_code is None

        logs = await mgr.tail_logs(job.job_id, node, runner, lines=10)
        assert "EPOCH_1_READY" in logs

        stopped = await mgr.stop_job(job.job_id, node, runner)
        assert stopped.status == "stopped"
        assert stopped.finished_at is not None

        # Subsequent refresh keeps status as "stopped"
        refreshed_after_stop = await mgr.refresh_job(job.job_id, node, runner)
        assert refreshed_after_stop.status == "stopped"

    asyncio.run(_scenario())


def test_job_manager_failed_exit_code_and_unexpected_death_stopped(tmp_path: Path):
    async def _scenario():
        remote_home = tmp_path / "remote_home_fail"
        data_dir = tmp_path / "state_fail"
        path_no_tmux = _make_isolated_bin(tmp_path, include_fake_tmux=False)
        runner = LocalBashRunner(remote_home, path_no_tmux)
        node = ComputeNode(node_id="vast-3090", host="127.0.0.1")
        mgr = JobManager(data_dir)

        # Case A: Non-zero exit code (even with explicit `exit 17` inside command) -> "failed"
        fail_job = await mgr.launch_job(
            node=node,
            runner=runner,
            command='echo "OOM_ERROR"; exit 17',
            name="failing-run",
        )

        async def _failed_done() -> bool:
            r = await mgr.refresh_job(fail_job.job_id, node, runner)
            return r.status == "failed"

        await _wait_until(_failed_done)
        updated_fail = mgr.get_job(fail_job.job_id)
        assert updated_fail.status == "failed"
        assert updated_fail.exit_code == 17
        assert updated_fail.finished_at is not None
        assert "OOM_ERROR" in await mgr.tail_logs(fail_job.job_id, node, runner)

        # Case B: Process killed externally (SIGKILL) so no exit_code file exists -> "stopped"
        vanish_job = await mgr.launch_job(
            node=node,
            runner=runner,
            command="exec sleep 5",
            name="oom-killed-externally",
        )
        assert vanish_job.pid is not None
        try:
            os.kill(vanish_job.pid, signal.SIGKILL)
        except OSError:
            pass

        async def _vanish_detected() -> bool:
            r = await mgr.refresh_job(vanish_job.job_id, node, runner)
            return r.status == "stopped"

        await _wait_until(_vanish_detected)
        updated_vanish = mgr.get_job(vanish_job.job_id)
        assert updated_vanish.status == "stopped"
        assert updated_vanish.exit_code is None
        assert updated_vanish.finished_at is not None

    asyncio.run(_scenario())


def test_job_manager_parallel_fan_out_persistence_and_filtering(tmp_path: Path):
    async def _scenario():
        data_dir = tmp_path / "parallel_state"
        mgr = JobManager(data_dir)

        active = 0
        peak_active = 0
        counter = 0

        async def fake_runner(node: ComputeNode, command: str) -> CommandResult:
            nonlocal active, peak_active, counter
            active += 1
            peak_active = max(peak_active, active)
            await asyncio.sleep(0.03)
            counter += 1
            pid = 4000 + counter
            active -= 1
            return CommandResult(
                node_id=node.node_id,
                command=command,
                exit_code=0,
                stdout=f"BACKEND=tmux\nPID={pid}\n",
                stderr="",
                duration_sec=0.03,
            )

        nodes = [ComputeNode(node_id=f"node-{i}", host=f"10.0.0.{i}") for i in range(3)]
        targets = [
            {
                "node": nodes[i % 3],
                "command": f"python sweep.py --seed {i}",
                "name": f"sweep-{i}",
                "gpu_indices": [i % 2],
                "project": "scaling",
                "experiment": f"seed-{i}",
            }
            for i in range(6)
        ]

        jobs = await mgr.launch_parallel_jobs(targets, runner=fake_runner, max_concurrency=2)
        assert len(jobs) == 6
        assert peak_active <= 2
        assert [j.name for j in jobs] == [f"sweep-{i}" for i in range(6)]
        assert [j.node_id for j in jobs] == [f"node-{i % 3}" for i in range(6)]

        # Verify JSON persistence on disk and reload in a fresh JobManager
        jobs_json = data_dir / "jobs.json"
        assert jobs_json.exists()
        raw = json.loads(jobs_json.read_text(encoding="utf-8"))
        assert raw

        reloaded = JobManager(data_dir)
        assert len(reloaded.list_jobs()) == 6
        assert len(reloaded.list_jobs(node_id="node-0")) == 2
        assert len(reloaded.list_jobs(status="running")) == 6
        assert len(reloaded.list_jobs(status="succeeded")) == 0
        fetched = reloaded.get_job(jobs[3].job_id)
        assert fetched.name == "sweep-3"

        with pytest.raises(KeyError):
            reloaded.get_job("nonexistent-job-id")

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 2. Slurm #SBATCH Script Rendering & Output Parsers Tests
# ---------------------------------------------------------------------------


def test_render_sbatch_script_gpu_variants_and_directives():
    full_spec = SlurmJobSpec(
        job_name="nhdl-7b-train",
        command="srun python train.py --config configs/7b.yaml",
        partition="gpu-a100",
        gpus=4,
        gpu_type="a100",
        nodes=2,
        ntasks_per_node=4,
        cpus_per_task=16,
        mem="256G",
        time_limit="48:00:00",
        workdir="~/nhdl/runs",
        output_log="logs/slurm-%j.out",
        account="lab_ai",
        qos="high",
        setup_commands=["module load cuda/12.4", "source ~/.venv/bin/activate"],
        extra_sbatch_directives=["--exclusive", "#SBATCH --constraint=nvlink"],
    )
    rendered = render_sbatch_script(full_spec)
    lines = rendered.splitlines()
    assert lines[0] == "#!/bin/bash"
    assert "#SBATCH --job-name=nhdl-7b-train" in lines
    assert "#SBATCH --partition=gpu-a100" in lines
    assert "#SBATCH --nodes=2" in lines
    assert "#SBATCH --ntasks-per-node=4" in lines
    assert "#SBATCH --cpus-per-task=16" in lines
    assert "#SBATCH --mem=256G" in lines
    assert "#SBATCH --time=48:00:00" in lines
    assert "#SBATCH --gres=gpu:a100:4" in lines
    assert "#SBATCH --output=logs/slurm-%j.out" in lines
    assert "#SBATCH --account=lab_ai" in lines
    assert "#SBATCH --qos=high" in lines
    assert "#SBATCH --exclusive" in lines
    assert "#SBATCH --constraint=nvlink" in lines
    assert "$HOME/nhdl/runs" in rendered
    assert "module load cuda/12.4" in rendered
    assert "source ~/.venv/bin/activate" in rendered
    assert rendered.strip().endswith("srun python train.py --config configs/7b.yaml")

    # All #SBATCH lines must precede executable commands
    last_sbatch_idx = max(i for i, ln in enumerate(lines) if ln.startswith("#SBATCH"))
    cd_idx = next(i for i, ln in enumerate(lines) if ln.startswith("cd "))
    assert last_sbatch_idx < cd_idx

    # Generic GPU count without gpu_type
    generic_gpu = render_sbatch_script(
        SlurmJobSpec(job_name="eval", command="python eval.py", gpus=2, gpu_type="")
    )
    assert "#SBATCH --gres=gpu:2" in generic_gpu.splitlines()
    assert "--partition=" not in generic_gpu
    assert "--account=" not in generic_gpu
    assert "--qos=" not in generic_gpu

    # CPU-only job omits --gres completely
    cpu_only = render_sbatch_script(
        SlurmJobSpec(job_name="preprocess", command="python tokenize_data.py", gpus=0)
    )
    assert "--gres" not in cpu_only


def test_parse_sinfo_sbatch_squeue_and_sacct_outputs():
    # 1. sinfo
    sinfo_raw = textwrap.dedent(
        """
        gpu-a100*|up|3-00:00:00|4|mix|gpu:a100:8
        gpu-h100|up|2-00:00:00|2|alloc|gpu:h100:8(S:0-1)
        cpu|up|infinite|16|idle|(null)
        """
    ).strip()
    partitions = parse_sinfo_output(sinfo_raw)
    assert len(partitions) == 3
    assert partitions[0] == {
        "partition": "gpu-a100",
        "avail": "up",
        "timelimit": "3-00:00:00",
        "nodes": 4,
        "state": "mix",
        "gres": "gpu:a100:8",
        "is_default": True,
    }
    assert partitions[1]["partition"] == "gpu-h100"
    assert partitions[1]["is_default"] is False
    assert partitions[2]["partition"] == "cpu"
    assert partitions[2]["nodes"] == 16

    # 2. sbatch submit
    assert parse_sbatch_submit("Submitted batch job 982341\n") == "982341"
    assert parse_sbatch_submit("sbatch: Warning: QOS adjusted\nSubmitted batch job 104200 on cluster hpc\n") == "104200"
    assert parse_sbatch_submit("982341;cluster_east\n") == "982341"
    with pytest.raises(ValueError):
        parse_sbatch_submit("sbatch: error: Batch job submission failed: Invalid account")

    # 3. squeue
    squeue_raw = textwrap.dedent(
        """
        982341|nhdl-7b-train|gpu-a100|RUNNING|03:41:12|2|gpu[04-05]
        982342|nhdl-ablation|gpu-h100|PENDING|0:00|1|(Resources)
        """
    ).strip()
    q_items = parse_squeue_output(squeue_raw)
    assert q_items == [
        SlurmJobStatus(
            slurm_id="982341",
            name="nhdl-7b-train",
            partition="gpu-a100",
            state="RUNNING",
            elapsed="03:41:12",
            nodes=2,
            nodelist="gpu[04-05]",
            reason="",
        ),
        SlurmJobStatus(
            slurm_id="982342",
            name="nhdl-ablation",
            partition="gpu-h100",
            state="PENDING",
            elapsed="0:00",
            nodes=1,
            nodelist="",
            reason="Resources",
        ),
    ]

    # 4. sacct
    sacct_raw = textwrap.dedent(
        """
        982341|nhdl-7b-train|gpu-a100|COMPLETED|05:12:00|billing=32,cpu=32,gres/gpu=4,gres/gpu:a100=4,mem=256G,node=1|0:0
        982341.batch|batch||COMPLETED|05:12:00|cpu=32,gres/gpu=4,mem=256G,node=1|0:0
        982341.extern|extern||COMPLETED|05:12:00|billing=32,cpu=32,gres/gpu=4,mem=256G,node=1|0:0
        982342|cpu-prep|cpu|CANCELLED by 1005|00:02:11|cpu=8,mem=32G,node=1|0:15
        982399.batch|batch|gpu-h100|FAILED|00:01:05|cpu=16,gres/gpu=2,mem=64G,node=1|1:0
        """
    ).strip()
    acct_rows = parse_sacct_output(sacct_raw)
    assert len(acct_rows) == 3
    by_id = {row["job_id"]: row for row in acct_rows}
    assert by_id["982341"]["allocated_gpus"] == 4
    assert by_id["982341"]["state"] == "COMPLETED"
    assert by_id["982341"]["exit_code"] == "0:0"
    assert by_id["982342"]["allocated_gpus"] == 0
    assert by_id["982342"]["state"].startswith("CANCELLED")
    # Fallback when main row 982399 is absent
    assert by_id["982399"]["allocated_gpus"] == 2
    assert by_id["982399"]["state"] == "FAILED"


def test_slurm_client_remote_operations_and_stdin_upload(tmp_path: Path):
    async def _scenario():
        remote_home = tmp_path / "slurm_login_home"
        bin_dir = Path(_make_isolated_bin(tmp_path, include_fake_tmux=False))

        # Install fake sinfo, sbatch, squeue, scancel, sacct binaries in bin_dir
        def _write_fake_cli(name: str, body: str) -> None:
            p = bin_dir / name
            p.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body), encoding="utf-8")
            p.chmod(0o755)

        _write_fake_cli(
            "sinfo",
            """
            print("gpu-a100*|up|2-00:00:00|8|mix|gpu:a100:8")
            """,
        )
        _write_fake_cli(
            "sbatch",
            """
            import sys
            from pathlib import Path
            sbatch_file = Path(sys.argv[-1])
            assert sbatch_file.exists(), f"Missing sbatch file: {sbatch_file}"
            text = sbatch_file.read_text(encoding="utf-8")
            assert text.startswith("#!/bin/bash"), "Invalid sbatch header"
            assert "#SBATCH --job-name=llama-sft" in text
            print("Submitted batch job 771234")
            """,
        )
        _write_fake_cli(
            "squeue",
            """
            import sys
            args = sys.argv[1:]
            user = args[args.index("-u") + 1] if "-u" in args else "all"
            print(f"771234|llama-sft-{user}|gpu-a100|RUNNING|00:10:00|1|gpu01")
            """,
        )
        _write_fake_cli(
            "scancel",
            """
            import sys
            print(f"cancelled:{sys.argv[-1]}")
            """,
        )
        _write_fake_cli(
            "sacct",
            """
            import sys
            args = sys.argv[1:]
            job_arg = args[args.index("-j") + 1] if "-j" in args else "771234"
            for jid in job_arg.split(","):
                print(f"{jid}|llama-sft|gpu-a100|COMPLETED|00:45:00|cpu=16,gres/gpu=2,mem=64G|0:0")
                print(f"{jid}.batch|batch||COMPLETED|00:45:00|cpu=16,gres/gpu=2,mem=64G|0:0")
            """,
        )

        runner = LocalBashRunner(remote_home, str(bin_dir))
        login_node = ComputeNode(node_id="uni-slurm", host="slurm.univ.edu", role="slurm_login")
        client = SlurmClient()

        parts = await client.partitions(login_node, runner)
        assert len(parts) == 1
        assert parts[0]["partition"] == "gpu-a100"
        assert parts[0]["is_default"] is True

        spec = SlurmJobSpec(
            job_name="llama-sft",
            command="srun python sft.py",
            partition="gpu-a100",
            gpus=2,
            gpu_type="a100",
        )
        sub_res = await client.submit(login_node, runner, spec)
        assert sub_res["slurm_id"] == "771234"
        assert sub_res["script_path"].startswith("~/.octopus/slurm/llama-sft_")
        assert sub_res["script_path"].endswith(".sbatch")
        assert sub_res["spec"] == spec.to_dict()

        saved_files = list((remote_home / ".octopus" / "slurm").glob("llama-sft_*.sbatch"))
        assert len(saved_files) == 1
        assert "#SBATCH --gres=gpu:a100:2" in saved_files[0].read_text(encoding="utf-8")

        q = await client.queue(login_node, runner, user="researcher")
        assert len(q) == 1
        assert q[0].slurm_id == "771234"
        assert q[0].name == "llama-sft-researcher"

        cancel_res = await client.cancel(login_node, runner, "771234")
        assert cancel_res.exit_code == 0
        assert "cancelled:771234" in cancel_res.stdout

        acct = await client.accounting(login_node, runner, slurm_ids=["771234", "771235"])
        assert [r["job_id"] for r in acct] == ["771234", "771235"]
        assert all(r["allocated_gpus"] == 2 for r in acct)

        # Also verify SlurmClient.submit works with a 2-arg callable runner (no stdin_data kwarg)
        async def two_arg_runner(n: ComputeNode, cmd: str) -> CommandResult:
            return await runner.run(n, cmd)

        sub_res_2 = await client.submit(login_node, two_arg_runner, spec)
        assert sub_res_2["slurm_id"] == "771234"

    asyncio.run(_scenario())


def test_input_validation_and_error_handling():
    with pytest.raises(ValueError):
        build_detached_launch_script(job_id="../bad", command="echo 1", workdir="~/ws")

    with pytest.raises(ValueError):
        build_detached_launch_script(
            job_id="ok-id",
            command="echo 1",
            workdir="~/ws",
            env_vars={"BAD-KEY": "1"},
        )

    with pytest.raises(ValueError):
        render_sbatch_script(SlurmJobSpec(job_name="bad\n#SBATCH --exclusive", command="echo 1"))

