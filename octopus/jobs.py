"""Detached remote job execution (tmux + nohup fallback), status polling, log tailing, and lifecycle management."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import threading
import time
from typing import Any
import uuid

from octopus.filelock import interprocess_lock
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


def build_detached_launch_script(
    job_id: str,
    command: str,
    workdir: str,
    gpu_indices: list[int] | None = None,
    env_vars: dict[str, str] | None = None,
    auto_shutdown: bool = False,
    shutdown_cmd: str = "sudo -n shutdown -h now || shutdown -h now",
) -> str:
    """Build a self-recording detached remote launch script with tmux -> nohup fallback."""
    jid = _validate_job_id(job_id)
    workdir_expr = _expand_workdir_expr(workdir)

    run_lines: list[str] = [
        "#!/usr/bin/env bash",
        f'JOB_DIR="$HOME/.octopus/jobs/{jid}"',
        'mkdir -p "$JOB_DIR"',
        'printf \'%s\\n\' "$$" > "$JOB_DIR/pid"',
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
            "(",
            f"  mkdir -p {workdir_expr} && cd {workdir_expr} || exit 1",
            command,
            ")",
            "ec=$?",
            'date +%s > "$JOB_DIR/finished_at.tmp" && mv -f "$JOB_DIR/finished_at.tmp" "$JOB_DIR/finished_at"',
            'printf \'%s\\n\' "$ec" > "$JOB_DIR/exit_code.tmp" && mv -f "$JOB_DIR/exit_code.tmp" "$JOB_DIR/exit_code"',
        ]
    )

    if auto_shutdown:
        run_lines.append(shutdown_cmd)

    run_lines.append('exit "$ec"')
    run_sh_body = "\n".join(run_lines) + "\n"
    delim = _unique_heredoc_delimiter(run_sh_body)

    remote_dir = f"~/.octopus/jobs/{jid}"
    tmux_session = f"oct_{jid}"

    outer_lines = [
        f"mkdir -p {remote_dir}",
        f"rm -f {remote_dir}/exit_code {remote_dir}/finished_at",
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
    """Manages detached remote jobs across SSH nodes with cross-process-safe JSON persistence."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_path = self.data_dir / "jobs.json"
        self.lock_path = self.data_dir / ".jobs.lock"
        self._lock = threading.RLock()
        self._jobs: dict[str, RemoteJob] = {}
        self._load()

    def _load(self) -> None:
        with self._lock, interprocess_lock(self.lock_path):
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

    def _save(self) -> None:
        with self._lock, interprocess_lock(self.lock_path):
            self.data_dir.mkdir(parents=True, exist_ok=True)
            serialized = json.dumps(
                {"jobs": [j.to_dict() for j in self._jobs.values()]},
                indent=2,
                ensure_ascii=False,
            )
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    dir=str(self.data_dir),
                    prefix=".jobs.",
                    suffix=".tmp",
                    encoding="utf-8",
                    delete=False,
                ) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    tmp_file.write(serialized + "\n")
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                os.replace(tmp_path, self.jobs_path)
            except Exception:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)
                raise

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
        owner_agent: str = "",
        workspace_id: str = "public",
        visibility: str = "public",
    ) -> RemoteJob:
        job_id = f"job-{uuid.uuid4().hex[:8]}"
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
            owner_agent=owner_agent,
            workspace_id=workspace_id,
            visibility=visibility,
        )
        with self._lock, interprocess_lock(self.lock_path):
            self._load()
            self._jobs[job.job_id] = job
            self._save()
        return job

    def upsert_job(self, job: RemoteJob) -> RemoteJob:
        """Persist updated job metadata (such as cooperative ownership/visibility) to `jobs.json`."""
        with self._lock, interprocess_lock(self.lock_path):
            self._load()
            self._jobs[job.job_id] = job
            self._save()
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

        async def _launch_one(item: dict[str, Any]) -> RemoteJob:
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
                    owner_agent=str(item.get("owner_agent") or ""),
                    workspace_id=str(item.get("workspace_id") or "public"),
                    visibility=str(item.get("visibility") or "public"),
                )

        return list(await asyncio.gather(*(_launch_one(t) for t in targets)))

    async def refresh_job(
        self,
        job_id: str,
        node: ComputeNode,
        runner: Any,
    ) -> RemoteJob:
        job = self.get_job(job_id)
        jid = _validate_job_id(job.job_id)
        fallback_pid = str(job.pid) if job.pid is not None else ""
        tmux_sess = job.tmux_session or f"oct_{jid}"

        probe_cmd = "\n".join(
            [
                f'_dir="$HOME/.octopus/jobs/{jid}"',
                '_ec=""',
                'if [ -f "$_dir/exit_code" ]; then _ec=$(cat "$_dir/exit_code" 2>/dev/null | tr -d \'[:space:]\'); fi',
                '_fin=""',
                'if [ -f "$_dir/finished_at" ]; then _fin=$(cat "$_dir/finished_at" 2>/dev/null | tr -d \'[:space:]\'); fi',
                "_alive=0",
                f'if command -v tmux >/dev/null 2>&1 && tmux has-session -t "{tmux_sess}" 2>/dev/null; then _alive=1; fi',
                '_pid=""',
                'if [ -f "$_dir/pid" ]; then _pid=$(cat "$_dir/pid" 2>/dev/null | tr -d \'[:space:]\'); fi',
                f'if [ -z "$_pid" ]; then _pid="{fallback_pid}"; fi',
                'if [ "$_alive" -eq 0 ] && [ -n "$_pid" ] && kill -0 "$_pid" 2>/dev/null; then _alive=1; fi',
                'echo "EXIT_CODE=$_ec"',
                'echo "FINISHED_AT=$_fin"',
                'echo "ALIVE=$_alive"',
            ]
        )

        res = await _invoke_runner(runner, node, probe_cmd)
        kv = _parse_kv_lines(res.stdout)

        if res.exit_code != 0 and "ALIVE" not in kv and "EXIT_CODE" not in kv:
            with self._lock, interprocess_lock(self.lock_path):
                self._load()
                stored = self._jobs.get(job.job_id, job)
                if stored.status not in {"succeeded", "failed", "stopped"}:
                    stored.status = "unknown"
                    self._jobs[stored.job_id] = stored
                    self._save()
                return stored

        raw_ec = kv.get("EXIT_CODE", "")
        raw_fin = kv.get("FINISHED_AT", "")
        raw_alive = kv.get("ALIVE", "0")

        parsed_fin: float | None = None
        if raw_fin:
            try:
                parsed_fin = float(raw_fin)
            except ValueError:
                parsed_fin = None

        parsed_ec: int | None = None
        if raw_ec and (raw_ec.isdigit() or (raw_ec.startswith("-") and raw_ec[1:].isdigit())):
            parsed_ec = int(raw_ec)

        with self._lock, interprocess_lock(self.lock_path):
            self._load()
            stored = self._jobs.get(job.job_id, job)
            if stored.status == "stopped":
                if stored.finished_at is None:
                    stored.finished_at = parsed_fin or time.time()
            elif parsed_ec is not None:
                stored.exit_code = parsed_ec
                stored.status = "succeeded" if parsed_ec == 0 else "failed"
                stored.finished_at = parsed_fin or stored.finished_at or time.time()
            elif raw_alive == "1":
                stored.status = "running"
            else:
                stored.status = "stopped"
                stored.finished_at = parsed_fin or stored.finished_at or time.time()
            self._jobs[stored.job_id] = stored
            self._save()
            return stored

    async def tail_logs(
        self,
        job_id: str,
        node: ComputeNode,
        runner: Any,
        lines: int = 80,
    ) -> str:
        job = self.get_job(job_id)
        jid = _validate_job_id(job.job_id)
        n = max(1, int(lines))
        cmd = f'tail -n {n} "$HOME/.octopus/jobs/{jid}/stdout.log" 2>/dev/null || true'
        res = await _invoke_runner(runner, node, cmd)
        return res.stdout

    async def stop_job(
        self,
        job_id: str,
        node: ComputeNode,
        runner: Any,
    ) -> RemoteJob:
        job = self.get_job(job_id)
        jid = _validate_job_id(job.job_id)
        tmux_sess = job.tmux_session or f"oct_{jid}"
        fallback_pid = str(job.pid) if job.pid is not None else ""

        stop_cmd = "\n".join(
            [
                f'_dir="$HOME/.octopus/jobs/{jid}"',
                "if command -v tmux >/dev/null 2>&1; then",
                f'  tmux kill-session -t "{tmux_sess}" 2>/dev/null || true',
                "fi",
                '_pid=""',
                'if [ -f "$_dir/pid" ]; then _pid=$(cat "$_dir/pid" 2>/dev/null | tr -d \'[:space:]\'); fi',
                f'if [ -z "$_pid" ]; then _pid="{fallback_pid}"; fi',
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
        await _invoke_runner(runner, node, stop_cmd)

        with self._lock, interprocess_lock(self.lock_path):
            self._load()
            stored = self._jobs.get(job.job_id, job)
            stored.status = "stopped"
            stored.finished_at = time.time()
            self._jobs[stored.job_id] = stored
            self._save()
            return stored

    def list_jobs(
        self,
        node_id: str | None = None,
        status: str | None = None,
    ) -> list[RemoteJob]:
        with self._lock, interprocess_lock(self.lock_path):
            self._load()
            jobs = list(self._jobs.values())
        if node_id is not None:
            jobs = [j for j in jobs if j.node_id == node_id]
        if status is not None:
            jobs = [j for j in jobs if j.status == status]
        return jobs

    def get_job(self, job_id: str) -> RemoteJob:
        with self._lock, interprocess_lock(self.lock_path):
            self._load()
            if job_id not in self._jobs:
                raise KeyError(f"Unknown job_id: {job_id}")
            return self._jobs[job_id]
