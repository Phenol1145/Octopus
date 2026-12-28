"""Slurm #SBATCH script rendering, sinfo/sbatch/squeue/sacct parsers, and remote SlurmClient."""

from __future__ import annotations

import inspect
import re
import shlex
import time
from typing import Any

from octopus.models import CommandResult, ComputeNode, SlurmJobSpec, SlurmJobStatus

_SIMPLE_REL_PATH_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
_SBATCH_STD_RE = re.compile(r"Submitted batch job\s+(\d+)", re.IGNORECASE)
_SBATCH_PARSABLE_RE = re.compile(r"^\s*(\d+)(?:;[A-Za-z0-9_.-]+)?\s*$", re.MULTILINE)
_TRES_GPU_TOTAL_RE = re.compile(r"(?:^|,)gres/gpu=(\d+)")
_TRES_GPU_TYPED_RE = re.compile(r"(?:^|,)gres/gpu:[^=,]+=(\d+)")


def _check_no_newline(label: str, val: str) -> str:
    if "\n" in val or "\r" in val:
        raise ValueError(f"Newline not allowed in Slurm {label}: {val!r}")
    return val


def _expand_workdir_expr(workdir: str) -> str:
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


def _unique_heredoc_delimiter(content: str, base: str = "__OCTOPUS_SBATCH_EOF__") -> str:
    delim = base
    idx = 1
    while delim in content:
        delim = f"{base}_{idx}__"
        idx += 1
    return delim


def _resolve_runner_fn(runner: Any) -> Any:
    inst_dict = getattr(runner, "__dict__", {}) or {}
    cls = type(runner)
    has_run = "run" in inst_dict or hasattr(cls, "run")
    has_run_async = "run_async" in inst_dict or hasattr(cls, "run_async")

    if has_run and inspect.iscoroutinefunction(getattr(runner, "run")):
        return runner.run
    if has_run_async:
        return runner.run_async
    if has_run:
        return runner.run
    if callable(runner):
        return runner
    raise TypeError(f"Unsupported runner {runner!r}: expected .run(node, command) or callable")


def _detect_stdin_kwarg(fn: Any) -> str | None:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    for candidate in ("stdin_data", "stdin", "input_data", "input"):
        param = sig.parameters.get(candidate)
        if param is not None and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return candidate
    return None


async def _invoke_runner(
    runner: Any,
    node: ComputeNode,
    command: str,
    *,
    stdin_data: str | None = None,
) -> CommandResult:
    fn = _resolve_runner_fn(runner)
    kwargs: dict[str, Any] = {}
    if stdin_data is not None:
        stdin_kw = _detect_stdin_kwarg(fn)
        if stdin_kw is not None:
            kwargs[stdin_kw] = stdin_data
    res = fn(node, command, **kwargs)
    if inspect.isawaitable(res):
        res = await res
    return res


def render_sbatch_script(spec: SlurmJobSpec) -> str:
    """Render a clean #!/bin/bash #SBATCH job submission script from a SlurmJobSpec."""
    lines: list[str] = [
        "#!/bin/bash",
        f"#SBATCH --job-name={_check_no_newline('job_name', spec.job_name)}",
    ]

    if spec.partition:
        lines.append(f"#SBATCH --partition={_check_no_newline('partition', spec.partition)}")

    lines.append(f"#SBATCH --nodes={int(spec.nodes)}")
    lines.append(f"#SBATCH --ntasks-per-node={int(spec.ntasks_per_node)}")
    lines.append(f"#SBATCH --cpus-per-task={int(spec.cpus_per_task)}")

    if spec.mem:
        lines.append(f"#SBATCH --mem={_check_no_newline('mem', spec.mem)}")
    if spec.time_limit:
        lines.append(f"#SBATCH --time={_check_no_newline('time_limit', spec.time_limit)}")

    if spec.gpus > 0:
        if spec.gpu_type:
            gtype = _check_no_newline("gpu_type", spec.gpu_type)
            lines.append(f"#SBATCH --gres=gpu:{gtype}:{int(spec.gpus)}")
        else:
            lines.append(f"#SBATCH --gres=gpu:{int(spec.gpus)}")

    if spec.output_log:
        lines.append(f"#SBATCH --output={_check_no_newline('output_log', spec.output_log)}")
    if spec.account:
        lines.append(f"#SBATCH --account={_check_no_newline('account', spec.account)}")
    if spec.qos:
        lines.append(f"#SBATCH --qos={_check_no_newline('qos', spec.qos)}")

    for raw_dir in spec.extra_sbatch_directives:
        cleaned = _check_no_newline("extra_sbatch_directive", raw_dir.strip())
        if not cleaned:
            continue
        if cleaned.startswith("#SBATCH"):
            lines.append(cleaned)
        else:
            lines.append(f"#SBATCH {cleaned}")

    workdir_expr = _expand_workdir_expr(spec.workdir)
    lines.append("")
    lines.append(f"mkdir -p {workdir_expr}")
    lines.append(f"cd {workdir_expr}")

    if spec.setup_commands:
        lines.append("")
        for setup_cmd in spec.setup_commands:
            if setup_cmd.strip():
                lines.append(setup_cmd)

    lines.append("")
    lines.append(spec.command)
    return "\n".join(lines) + "\n"


def parse_sinfo_output(stdout: str) -> list[dict[str, Any]]:
    """Parse `sinfo --noheader -o "%P|%a|%l|%D|%T|%G"` output."""
    results: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        raw = line.strip()
        if not raw:
            continue
        parts = raw.split("|")
        if len(parts) < 6:
            continue
        raw_part = parts[0].strip()
        is_default = raw_part.endswith("*")
        partition = raw_part[:-1] if is_default else raw_part
        avail = parts[1].strip()
        timelimit = parts[2].strip()
        nodes_str = parts[3].strip()
        nodes = int(nodes_str) if nodes_str.isdigit() else 0
        state = parts[4].strip()
        gres = parts[5].strip()
        results.append(
            {
                "partition": partition,
                "avail": avail,
                "timelimit": timelimit,
                "nodes": nodes,
                "state": state,
                "gres": gres,
                "is_default": is_default,
            }
        )
    return results


def parse_sbatch_submit(stdout: str) -> str:
    """Extract Slurm job ID from standard or --parsable sbatch output."""
    match = _SBATCH_STD_RE.search(stdout)
    if match:
        return match.group(1)
    match_parsable = _SBATCH_PARSABLE_RE.search(stdout)
    if match_parsable:
        return match_parsable.group(1)
    raise ValueError(f"Unable to parse Slurm job ID from sbatch output: {stdout!r}")


def parse_squeue_output(stdout: str) -> list[SlurmJobStatus]:
    """Parse `squeue --noheader -o "%i|%j|%P|%T|%M|%D|%R"` output into SlurmJobStatus objects."""
    jobs: list[SlurmJobStatus] = []
    for line in stdout.splitlines():
        raw = line.strip()
        if not raw:
            continue
        parts = raw.split("|")
        if len(parts) < 7:
            continue
        slurm_id = parts[0].strip()
        name = parts[1].strip()
        partition = parts[2].strip()
        state = parts[3].strip()
        elapsed = parts[4].strip()
        nodes_raw = parts[5].strip()
        nodes = int(nodes_raw) if nodes_raw.isdigit() else 1

        if len(parts) >= 8:
            nodelist = parts[6].strip()
            reason = parts[7].strip().strip("()")
        else:
            nodelist_or_reason = parts[6].strip()
            if nodelist_or_reason.startswith("(") and nodelist_or_reason.endswith(")"):
                nodelist = ""
                reason = nodelist_or_reason[1:-1].strip()
            else:
                nodelist = nodelist_or_reason
                reason = ""

        jobs.append(
            SlurmJobStatus(
                slurm_id=slurm_id,
                name=name,
                partition=partition,
                state=state,
                elapsed=elapsed,
                nodes=nodes,
                nodelist=nodelist,
                reason=reason,
            )
        )
    return jobs


def _extract_allocated_gpus(alloc_tres: str) -> int:
    if not alloc_tres:
        return 0
    total_match = _TRES_GPU_TOTAL_RE.search(alloc_tres)
    if total_match:
        return int(total_match.group(1))
    typed_matches = _TRES_GPU_TYPED_RE.findall(alloc_tres)
    if typed_matches:
        return sum(int(x) for x in typed_matches)
    return 0


def parse_sacct_output(stdout: str) -> list[dict[str, Any]]:
    """Parse `sacct -P --noheader -o JobID,JobName,Partition,State,Elapsed,AllocTRES,ExitCode`."""
    main_rows: list[dict[str, Any]] = []
    seen_main_ids: set[str] = set()
    substep_fallbacks: dict[str, tuple[int, dict[str, Any]]] = {}

    for line in stdout.splitlines():
        raw = line.strip()
        if not raw:
            continue
        parts = raw.split("|")
        if len(parts) < 7:
            continue
        raw_job_id = parts[0].strip()
        job_name = parts[1].strip()
        partition = parts[2].strip()
        raw_state = parts[3].strip()
        state = raw_state.split()[0] if raw_state else ""
        elapsed = parts[4].strip()
        alloc_tres = parts[5].strip()
        exit_code = parts[6].strip()
        allocated_gpus = _extract_allocated_gpus(alloc_tres)

        ret_part = exit_code.partition(":")[0].strip()
        return_code = int(ret_part) if ret_part.isdigit() else 0

        if "." in raw_job_id:
            base_id, _, step_name = raw_job_id.partition(".")
            priority = 0 if step_name == "batch" else 1
            candidate = {
                "job_id": base_id,
                "job_name": job_name,
                "partition": partition,
                "state": state,
                "elapsed": elapsed,
                "alloc_tres": alloc_tres,
                "exit_code": exit_code,
                "return_code": return_code,
                "allocated_gpus": allocated_gpus,
                "is_substep_fallback": True,
            }
            existing = substep_fallbacks.get(base_id)
            if existing is None or priority < existing[0]:
                substep_fallbacks[base_id] = (priority, candidate)
        else:
            seen_main_ids.add(raw_job_id)
            main_rows.append(
                {
                    "job_id": raw_job_id,
                    "job_name": job_name,
                    "partition": partition,
                    "state": state,
                    "elapsed": elapsed,
                    "alloc_tres": alloc_tres,
                    "exit_code": exit_code,
                    "return_code": return_code,
                    "allocated_gpus": allocated_gpus,
                }
            )

    for base_id, (_, fallback_row) in substep_fallbacks.items():
        if base_id not in seen_main_ids:
            main_rows.append(fallback_row)

    return main_rows


class SlurmClient:
    """High-level async Slurm operations executed over an Octopus SSH runner."""

    async def partitions(self, node: ComputeNode, runner: Any) -> list[dict[str, Any]]:
        cmd = 'sinfo --noheader -o "%P|%a|%l|%D|%T|%G"'
        res = await _invoke_runner(runner, node, cmd)
        if res.exit_code != 0:
            raise RuntimeError(
                f"sinfo failed on {node.node_id} (exit {res.exit_code}): {res.stderr or res.stdout}"
            )
        return parse_sinfo_output(res.stdout)

    async def submit(
        self,
        node: ComputeNode,
        runner: Any,
        spec: SlurmJobSpec,
    ) -> dict[str, Any]:
        script_text = render_sbatch_script(spec)
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", spec.job_name).strip("_") or "job"
        ts = int(time.time())
        filename = f"{safe_name}_{ts}.sbatch"
        script_path = f"~/.octopus/slurm/{filename}"
        remote_shell_path = f'"$HOME/.octopus/slurm/{filename}"'

        fn = _resolve_runner_fn(runner)
        stdin_kw = _detect_stdin_kwarg(fn)
        if stdin_kw is not None:
            cmd = (
                'mkdir -p "$HOME/.octopus/slurm" && '
                f"cat > {remote_shell_path} && "
                f"sbatch {remote_shell_path} < /dev/null"
            )
            res = await _invoke_runner(runner, node, cmd, stdin_data=script_text)
        else:
            delim = _unique_heredoc_delimiter(script_text)
            cmd = "\n".join(
                [
                    'mkdir -p "$HOME/.octopus/slurm"',
                    f"cat <<'{delim}' > {remote_shell_path}",
                    script_text.rstrip("\n"),
                    delim,
                    f"sbatch {remote_shell_path}",
                ]
            )
            res = await _invoke_runner(runner, node, cmd)

        if res.exit_code != 0:
            raise RuntimeError(
                f"sbatch failed on {node.node_id} (exit {res.exit_code}): {res.stderr or res.stdout}"
            )

        slurm_id = parse_sbatch_submit(res.stdout)
        return {
            "slurm_id": slurm_id,
            "script_path": script_path,
            "spec": spec.to_dict(),
        }

    async def queue(
        self,
        node: ComputeNode,
        runner: Any,
        user: str | None = None,
    ) -> list[SlurmJobStatus]:
        if user:
            cmd = f'squeue --noheader -u {shlex.quote(user)} -o "%i|%j|%P|%T|%M|%D|%R"'
        else:
            cmd = 'squeue --noheader -o "%i|%j|%P|%T|%M|%D|%R"'
        res = await _invoke_runner(runner, node, cmd)
        if res.exit_code != 0:
            raise RuntimeError(
                f"squeue failed on {node.node_id} (exit {res.exit_code}): {res.stderr or res.stdout}"
            )
        return parse_squeue_output(res.stdout)

    async def cancel(
        self,
        node: ComputeNode,
        runner: Any,
        slurm_id: str,
    ) -> CommandResult:
        cleaned = slurm_id.strip()
        if not cleaned:
            raise ValueError("slurm_id must not be empty")
        cmd = f"scancel {shlex.quote(cleaned)}"
        return await _invoke_runner(runner, node, cmd)

    async def accounting(
        self,
        node: ComputeNode,
        runner: Any,
        slurm_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        base_fmt = "JobID,JobName,Partition,State,Elapsed,AllocTRES,ExitCode"
        if slurm_ids:
            cleaned_ids = [s.strip() for s in slurm_ids if s and s.strip()]
            if cleaned_ids:
                joined = ",".join(cleaned_ids)
                cmd = f"sacct -j {shlex.quote(joined)} -P --noheader -o {base_fmt}"
            else:
                cmd = f"sacct -P --noheader -o {base_fmt}"
        else:
            cmd = f"sacct -P --noheader -o {base_fmt}"
        res = await _invoke_runner(runner, node, cmd)
        if res.exit_code != 0:
            raise RuntimeError(
                f"sacct failed on {node.node_id} (exit {res.exit_code}): {res.stderr or res.stdout}"
            )
        return parse_sacct_output(res.stdout)


SOURCE_NAME = "slurm"
SOURCE_API = 1
