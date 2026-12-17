"""Detached remote job execution (tmux + nohup fallback), status polling, log tailing, and lifecycle management."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import fcntl
import inspect
import json
import os
from pathlib import Path
import re
import shlex
import threading
import time
from typing import Any
import uuid

from octopus.models import CommandResult, ComputeNode, RemoteJob

_SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SAFE_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SIMPLE_REL_PATH_RE = re.compile(r"^[A-Za-z0-9_./-]+$")


def _validate_job_id(job_id: str) -> str:
    cleaned = job_id.strip()
    if not cleaned or cleaned in {".", ".."} or not _SAFE_JOB_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid job_id: {job_id!r}")
    return cleaned


def _expand_workdir_expr(workdir: str) -> str:
    """Return a shell-safe expression for workdir that expands leading ~/ via $HOME/."""
    raw = (workdir or "~/workspace").strip() or "~/workspace"
    if raw == "~":
        return '"$HOME"'
    if raw.startswith("~/"):
        rest = raw[2:]
        if not rest:
            return '"$HOME"'
        if _SIMPLE_REL_PATH_RE.fullmatch(rest):
            return f'"$HOME/{rest}"'
        return '"$HOME/"' + shlex.quote(rest)
    return shlex.quote(raw)


def _unique_heredoc_delimiter(content: str, base: str = "__OCTOPUS_RUN_EOF__") -> str:
    delim = base
    idx = 1
    while delim in content:
        delim = f"{base}_{idx}__"
        idx += 1
    return delim


async def _invoke_runner(
    runner: Any,
    node: ComputeNode,
    command: str,
) -> CommandResult:
    """Invoke an SSHTransport-like runner object or async/sync callable cleanly."""
    inst_dict = getattr(runner, "__dict__", {}) or {}
    cls = type(runner)
    has_run = "run" in inst_dict or hasattr(cls, "run")
    has_run_async = "run_async" in inst_dict or hasattr(cls, "run_async")

    if has_run and inspect.iscoroutinefunction(getattr(runner, "run")):
        fn = runner.run
    elif has_run_async:
        fn = runner.run_async
    elif has_run:
        fn = runner.run
    elif callable(runner):
        fn = runner
    else:
        raise TypeError(f"Unsupported runner {runner!r}: expected .run(node, command) or callable")

    res = fn(node, command)
    if inspect.isawaitable(res):
        res = await res
    return res


# Serialize successful auto-shutdown completions *before* publishing exit_code.
# Otherwise two jobs finishing together could each see the other as finished.
# mkdir works on minimal images without flock. An interrupted guard fails closed.
_SHUTDOWN_GUARD = r"""
_oct_jobs="$HOME/.octopus/jobs"
_oct_lock="$HOME/.octopus/.shutdown-lock"
_oct_claim() {
    mkdir "$_oct_lock" 2>/dev/null || return 1
    trap 'rmdir "$_oct_lock/active" 2>/dev/null; rmdir "$_oct_lock"' EXIT
}
_oct_all_finished() {
    local dir status
    [[ -r "$_oct_jobs" && -x "$_oct_jobs" ]] || return 1
    shopt -s nullglob dotglob
    for dir in "$_oct_jobs"/*; do
        [[ -f "$dir/exit_code" ]] || return 1
        status=$(<"$dir/exit_code") || return 1
        [[ "$status" =~ ^(0|[1-9][0-9]?[0-9]?)$ ]] && (( status <= 255 )) || return 1
    done
}
_oct_can_shutdown() {
    # Close admission only after an idle scan, then catch any racing launch.
    _oct_all_finished && mkdir "$_oct_lock/active" && _oct_all_finished
}
"""


def build_idle_shutdown_script(shutdown_cmd: str) -> str:
    """Refuse idle shutdown if any Octopus job in this remote HOME is unaccounted for."""
    if not shutdown_cmd.strip():
        raise ValueError("A shutdown command is required")
    script = _SHUTDOWN_GUARD + """
mkdir -p "$_oct_jobs" && _oct_claim && _oct_can_shutdown || {
    echo 'Octopus cannot confirm all jobs have finished or shutdown is already in progress' >&2
    exit 1
}
""" + shutdown_cmd
    return "bash -c " + shlex.quote(script)


def build_detached_launch_script(
    job_id: str,
    command: str,
    workdir: str,
    gpu_indices: list[int] | None = None,
    env_vars: dict[str, str] | None = None,
    auto_shutdown: bool = False,
    shutdown_cmd: str = "sudo -n shutdown -h now || shutdown -h now",
    batch_job_ids: list[str] | None = None,
) -> str:
    """Build a self-recording detached remote launch script with tmux -> nohup fallback."""
    jid = _validate_job_id(job_id)
    workdir_expr = _expand_workdir_expr(workdir)

    run_lines: list[str] = [
        "#!/usr/bin/env bash",
        f'JOB_DIR="$HOME/.octopus/jobs/{jid}"',
        'mkdir -p "$JOB_DIR"',
        'printf \'%s\\n\' "$$" > "$JOB_DIR/pid"',
        "(",  # Keep job-specific environment overrides out of the shutdown guard.
    ]

    if gpu_indices is not None and len(gpu_indices) > 0:
        gpu_csv = ",".join(str(int(g)) for g in gpu_indices)
        run_lines.append(f'export CUDA_VISIBLE_DEVICES="{gpu_csv}"')

    if env_vars:
        for key, val in env_vars.items():
            if not _SAFE_ENV_KEY_RE.fullmatch(key):
                raise ValueError(f"Invalid environment variable name: {key!r}")
            run_lines.append(f"export {key}={shlex.quote(str(val))}")

    run_lines.extend(
        [
            f"  mkdir -p {workdir_expr} && cd {workdir_expr} || exit 1",
            command,
            ")",
            "ec=$?",
            'date +%s > "$JOB_DIR/finished_at.tmp" && mv -f "$JOB_DIR/finished_at.tmp" "$JOB_DIR/finished_at"',
        ]
    )

    if auto_shutdown:
        run_lines.extend([
            _SHUTDOWN_GUARD,
            "claimed=no",
            'if [ "$ec" -eq 0 ]; then',
            '  for attempt in {1..20}; do',
            '    if _oct_claim; then claimed=yes; break; fi',
            '    sleep 0.05',
            '  done',
            'fi',
        ])

    run_lines.append(
        'printf \'%s\\n\' "$ec" > "$JOB_DIR/exit_code.tmp" && mv -f "$JOB_DIR/exit_code.tmp" "$JOB_DIR/exit_code" || exit "$ec"'
    )

    if auto_shutdown:
        # A very short job can finish before the next SSH submission starts.
        for peer in batch_job_ids or ():
            run_lines.append(f'[[ -d "$_oct_jobs/{_validate_job_id(peer)}" ]] || exit "$ec"')
        run_lines.extend([
            'if [[ $claimed == yes ]] && _oct_can_shutdown; then',
            "(",
            shutdown_cmd,
            ")",
            "else",
            "  echo 'Octopus skipped automatic shutdown: job failed, jobs pending or state uncertain' >&2",
            "fi",
        ])

    run_lines.append('exit "$ec"')
    run_sh_body = "\n".join(run_lines) + "\n"
    delim = _unique_heredoc_delimiter(run_sh_body)

    remote_dir = f"~/.octopus/jobs/{jid}"
    tmux_session = f"oct_{jid}"

    outer_lines = [
        # Register before testing the shutdown gate so a concurrent scan can see us.
        f"mkdir -p ~/.octopus/jobs && mkdir {remote_dir} || exit 1",
        'if [ -d "$HOME/.octopus/.shutdown-lock/active" ]; then',
        f"  rmdir {remote_dir}",
        "  echo 'Octopus shutdown in progress' >&2",
        "  exit 1",
        "fi",
        f"cat <<'{delim}' > {remote_dir}/run.sh",
        run_sh_body.rstrip("\n"),
        delim,
        f"chmod +x {remote_dir}/run.sh",
        (
            f'if command -v tmux >/dev/null 2>&1 && '
            f'tmux new-session -d -s "{tmux_session}" '
            f'"bash {remote_dir}/run.sh > {remote_dir}/stdout.log 2>&1" 2>/dev/null; then'
        ),
        f'  _oct_pid=$(tmux list-panes -t "{tmux_session}" -F "#{{pane_pid}}" 2>/dev/null | head -n 1 | tr -d \'[:space:]\')',
        f'  if [ -z "$_oct_pid" ] && [ -f {remote_dir}/pid ]; then',
        f'    _oct_pid=$(cat {remote_dir}/pid 2>/dev/null | tr -d \'[:space:]\')',
        "  fi",
        '  if [ -n "$_oct_pid" ]; then',
        f'    printf \'%s\\n\' "$_oct_pid" > {remote_dir}/pid',
        "  fi",
        '  echo "BACKEND=tmux"',
        '  echo "PID=$_oct_pid"',
        "else",
        f"  nohup bash {remote_dir}/run.sh > {remote_dir}/stdout.log 2>&1 < /dev/null &",
        "  _oct_pid=$!",
        f'  echo "$_oct_pid" > {remote_dir}/pid',
        '  echo "BACKEND=nohup"',
        '  echo "PID=$_oct_pid"',
        "fi",
    ]
    return "\n".join(outer_lines) + "\n"


def _parse_kv_lines(stdout: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for line in stdout.splitlines():
        stripped = line.strip()
        if "=" in stripped:
            k, _, v = stripped.partition("=")
            parsed[k.strip()] = v.strip()
    return parsed


class JobManager:
    """Manages detached remote jobs across SSH nodes with JSON persistence."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_path = self.data_dir / "jobs.json"
        self._lock = threading.RLock()
        self._jobs: dict[str, RemoteJob] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.jobs_path.exists():
                return
            raw_text = self.jobs_path.read_text(encoding="utf-8").strip()
            if not raw_text:
                return
            payload = json.loads(raw_text)
            items = payload.get("jobs", []) if isinstance(payload, dict) else payload
            self._jobs = {}
            for item in items:
                job = RemoteJob.from_dict(item)
                self._jobs[job.job_id] = job

    def _save(self, changed: RemoteJob) -> None:
        # The desktop app and the original plugin can have independent job
        # managers. Merge the one changed job under an inter-process lock.
        with self._lock, (self.data_dir / ".jobs.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            latest = JobManager(self.data_dir)._jobs
            prior = latest.get(changed.job_id)
            if prior and prior.status not in ("running", "unknown"):
                self._jobs[changed.job_id] = prior
                return
            latest[changed.job_id] = changed
            serialized = json.dumps(
                {"jobs": [j.to_dict() for j in latest.values()]},
                indent=2,
                ensure_ascii=False,
            )
            tmp_path = self.jobs_path.with_suffix(".json.tmp")
            tmp_path.write_text(serialized, encoding="utf-8")
            os.replace(tmp_path, self.jobs_path)

    async def launch_job(
        self,
        node: ComputeNode,
        runner: Any,
        command: str,
        name: str = "",
        workdir: str | None = None,
        gpu_indices: list[int] | None = None,
        env_vars: dict[str, str] | None = None,
        project: str = "default",
        experiment: str = "",
        auto_shutdown: bool = False,
        *,
        job_id: str | None = None,
        batch_job_ids: list[str] | None = None,
    ) -> RemoteJob:
        job_id = job_id or f"job-{uuid.uuid4().hex[:8]}"
        effective_workdir = workdir if workdir is not None else node.workdir
        shutdown_cmd = node.lifecycle.shutdown_command or "sudo -n shutdown -h now || shutdown -h now"

        launch_script = build_detached_launch_script(
            job_id=job_id,
            command=command,
            workdir=effective_workdir,
            gpu_indices=gpu_indices,
            env_vars=env_vars,
            auto_shutdown=auto_shutdown,
            shutdown_cmd=shutdown_cmd,
            batch_job_ids=batch_job_ids,
        )

        res = await _invoke_runner(runner, node, launch_script)
        if res.exit_code != 0:
            raise RuntimeError(
                f"Failed to launch job {job_id} on {node.node_id} (exit {res.exit_code}): {res.stderr or res.stdout}"
            )

        kv = _parse_kv_lines(res.stdout)
        backend = kv.get("BACKEND", "nohup")
        pid_raw = kv.get("PID", "")
        pid = int(pid_raw) if pid_raw.isdigit() else None
        tmux_session = f"oct_{job_id}" if backend == "tmux" else None

        job = RemoteJob(
            job_id=job_id,
            node_id=node.node_id,
            name=name or job_id,
            command=command,
            workdir=effective_workdir,
            backend=backend,
            gpu_indices=list(gpu_indices) if gpu_indices else [],
            status="running",
            pid=pid,
            tmux_session=tmux_session,
            remote_dir=f"~/.octopus/jobs/{job_id}",
            exit_code=None,
            project=project,
            experiment=experiment,
            started_at=time.time(),
            finished_at=None,
            auto_shutdown=auto_shutdown,
        )
        with self._lock:
            self._jobs[job.job_id] = job
            self._save(job)
        return job

    async def launch_parallel_jobs(
        self,
        targets: list[dict[str, Any]],
        runner: Any,
        max_concurrency: int = 8,
    ) -> list[RemoteJob]:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        sem = asyncio.Semaphore(max_concurrency)
        job_ids = [f"job-{uuid.uuid4().hex[:8]}" for _ in targets]
        by_node: dict[str, list[str]] = {}
        for item, job_id in zip(targets, job_ids):
            by_node.setdefault(item["node"].node_id, []).append(job_id)

        async def _launch_one(item: dict[str, Any], job_id: str) -> RemoteJob:
            async with sem:
                return await self.launch_job(
                    node=item["node"],
                    runner=runner,
                    command=item["command"],
                    name=item.get("name", ""),
                    workdir=item.get("workdir"),
                    gpu_indices=item.get("gpu_indices"),
                    env_vars=item.get("env_vars"),
                    project=item.get("project", "default"),
                    experiment=item.get("experiment", ""),
                    auto_shutdown=bool(item.get("auto_shutdown", False)),
                    job_id=job_id,
                    batch_job_ids=by_node[item["node"].node_id],
                )

        return list(await asyncio.gather(*(_launch_one(t, jid) for t, jid in zip(targets, job_ids))))

    async def refresh_job(
        self,
        job_id: str,
        node: ComputeNode,
        runner: Any,
        *,
        persist: bool = True,
    ) -> RemoteJob:
        """Probe status. Read-only observers receive a copy and never publish transitions."""
        job = self.get_job(job_id)
        if not persist:
            job = replace(job)
        jid = _validate_job_id(job.job_id)
        fallback_pid = str(job.pid) if type(job.pid) is int and job.pid > 0 else ""
        tmux_sess = shlex.quote(job.tmux_session or f"oct_{jid}")

        probe_cmd = "\n".join(
            [
                f'_dir="$HOME/.octopus/jobs/{jid}"',
                '[ -d "$_dir" ] && [ -x "$_dir" ] || exit 1',
                "_alive=0",
                f'if command -v tmux >/dev/null 2>&1 && tmux has-session -t {tmux_sess} 2>/dev/null; then _alive=1; fi',
                '_pid=""',
                'if [ -f "$_dir/pid" ]; then _pid=$(cat "$_dir/pid" 2>/dev/null | tr -d \'[:space:]\'); fi',
                f'if [ -z "$_pid" ]; then _pid="{fallback_pid}"; fi',
                'if [ "$_alive" -eq 0 ] && [ -n "$_pid" ] && kill -0 "$_pid" 2>/dev/null; then _alive=1; fi',
                # Read terminal markers after checking liveness to catch a job that just exited.
                '_ec=""',
                'if [ -f "$_dir/exit_code" ]; then _ec=$(cat "$_dir/exit_code" 2>/dev/null | tr -d \'[:space:]\'); fi',
                '_fin=""',
                'if [ -f "$_dir/finished_at" ]; then _fin=$(cat "$_dir/finished_at" 2>/dev/null | tr -d \'[:space:]\'); fi',
                'if [ "$_alive" -eq 0 ] && [ -z "$_pid" ] && [ -z "$_ec" ]; then exit 1; fi',
                'echo "EXIT_CODE=$_ec"',
                'echo "FINISHED_AT=$_fin"',
                'echo "ALIVE=$_alive"',
            ]
        )

        res = await _invoke_runner(runner, node, probe_cmd)
        kv = _parse_kv_lines(res.stdout)

        raw_ec = kv.get("EXIT_CODE", "")
        raw_fin = kv.get("FINISHED_AT", "")
        raw_alive = kv.get("ALIVE")

        parsed_fin: float | None = None
        if raw_fin:
            try:
                parsed_fin = float(raw_fin)
            except ValueError:
                parsed_fin = None

        parsed_ec: int | None = None
        if re.fullmatch(r"[0-9]{1,3}", raw_ec) and int(raw_ec) <= 255:
            parsed_ec = int(raw_ec)

        with self._lock:
            # A delayed poll must not overwrite a stop or another confirmed terminal result.
            if job.status not in ("running", "unknown"):
                return job
            previous = job.status
            if (res.exit_code != 0 or res.timed_out or raw_alive not in ("0", "1")
                    or "EXIT_CODE" not in kv or (raw_ec and parsed_ec is None)):
                job.status = "unknown"
            elif parsed_ec is not None:
                job.exit_code = parsed_ec
                job.status = "succeeded" if parsed_ec == 0 else "failed"
                job.finished_at = parsed_fin or job.finished_at or time.time()
            elif raw_alive == "1":
                job.status = "running"
            else:
                job.status = "stopped"
                job.finished_at = parsed_fin or job.finished_at or time.time()
            if persist and job.status != previous:
                self._save(job)
        return job

    async def tail_logs(
        self,
        job_id: str,
        node: ComputeNode,
        runner: Any,
        lines: int = 80,
        *,
        max_bytes: int | None = None,
    ) -> str:
        job = self.get_job(job_id)
        jid = _validate_job_id(job.job_id)
        n = max(1, int(lines))
        # Progress bars can write megabytes of carriage returns without a newline.
        # For recurring reads bound the SSH transfer before filtering by line.
        limit = f"-n {n}" if max_bytes is None else f"-c {max(1, int(max_bytes))}"
        cmd = f'tail {limit} "$HOME/.octopus/jobs/{jid}/stdout.log" 2>/dev/null'
        res = await _invoke_runner(runner, node, cmd)
        if res.exit_code != 0 or res.timed_out:
            raise RuntimeError("Job log unavailable")
        if max_bytes is not None:
            text = res.stdout
            trailing = text.endswith("\n")
            return "\n".join(text.removesuffix("\n").split("\n")[-n:]) + ("\n" if trailing else "")
        return res.stdout

    async def stop_job(
        self,
        job_id: str,
        node: ComputeNode,
        runner: Any,
        *,
        verify_process: bool = False,
    ) -> RemoteJob:
        job = self.get_job(job_id)
        if job.status not in ("running", "unknown"):
            return job
        jid = _validate_job_id(job.job_id)
        tmux_sess = shlex.quote(job.tmux_session or f"oct_{jid}")
        fallback_pid = str(job.pid) if type(job.pid) is int and job.pid > 1 else ""
        checks = []
        if verify_process:
            # A previously recorded PID can have been recycled after a restart.
            # Prefer missing a stop over terminating an unrelated process.
            tmux_sess = shlex.quote(f"=oct_{jid}")
            checks = [
                '[ -n "$_pid" ] || exit 1',
                f"ps -p \"$_pid\" -o command= | grep -Fq '/.octopus/jobs/{jid}/run.sh' || exit 1",
            ]

        stop_cmd = "\n".join(
            [
                f'_dir="$HOME/.octopus/jobs/{jid}"',
                '[ -d "$_dir" ] || exit 1',
                '[ ! -f "$_dir/exit_code" ] || exit 0',
                '_pid=""',
                'if [ -f "$_dir/pid" ]; then _pid=$(cat "$_dir/pid" 2>/dev/null | tr -d \'[:space:]\'); fi',
                f'if [ -z "$_pid" ]; then _pid="{fallback_pid}"; fi',
                'case "$_pid" in 0*|1|*[!0-9]*) exit 1;; esac',
                *checks,
                "if command -v tmux >/dev/null 2>&1; then",
                f'  tmux kill-session -t {tmux_sess} 2>/dev/null || true',
                "fi",
                'if [ -n "$_pid" ]; then',
                '  pkill -TERM -P "$_pid" 2>/dev/null || true',
                '  kill -TERM -"$_pid" 2>/dev/null || true',
                '  kill -TERM "$_pid" 2>/dev/null || true',
                "  sleep 0.1",
                '  if kill -0 "$_pid" 2>/dev/null; then',
                '    pkill -KILL -P "$_pid" 2>/dev/null || true',
                '    kill -KILL -"$_pid" 2>/dev/null || true',
                '    kill -KILL "$_pid" 2>/dev/null || true',
                "  fi",
                "fi",
            ]
        )
        result = await _invoke_runner(runner, node, stop_cmd)
        if result.exit_code != 0 or result.timed_out:
            raise RuntimeError("终止请求未确认，请检查节点连接。")
        # A successful SSH exit does not imply that the job actually stopped.
        updated = await self.refresh_job(job_id, node, runner)
        if updated.status in ("running", "unknown"):
            raise RuntimeError("尚未确认任务已停止，将继续监控。")
        return updated

    def list_jobs(
        self,
        node_id: str | None = None,
        status: str | None = None,
    ) -> list[RemoteJob]:
        with self._lock:
            jobs = list(self._jobs.values())
        if node_id is not None:
            jobs = [j for j in jobs if j.node_id == node_id]
        if status is not None:
            jobs = [j for j in jobs if j.status == status]
        return jobs

    def get_job(self, job_id: str) -> RemoteJob:
        with self._lock:
            if job_id not in self._jobs:
                raise KeyError(f"Unknown job_id: {job_id}")
            return self._jobs[job_id]
