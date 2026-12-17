"""Collect monitor probes through the Colab CLI's existing-session command mode."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import time

from octopus.models import CommandResult, ComputeNode


@dataclass
class _Batch:
    commands: list[str] = field(default_factory=list)
    task: asyncio.Task[list[tuple[int, str, bool]]] | None = None
    waiters: int = 0


async def _execute(session: str, commands: list[str], timeout: float) -> list[tuple[int, str, bool]]:
    # Desktop launchers may omit ~/.local/bin. The CLI's own subprocess also
    # looks up colab by name, so keep the selected installation first in PATH.
    paths = [p for p in os.get_exec_path() if os.path.isabs(p)]
    paths.extend((str(Path.home() / ".local/bin"), "/usr/bin", "/bin"))
    executable = shutil.which("colab", path=os.pathsep.join(paths))
    if not executable:
        raise RuntimeError("Colab CLI unavailable")
    env = dict(os.environ, PATH=os.pathsep.join([os.path.dirname(executable), *paths]))

    script = commands[0]
    if len(commands) > 1:
        # Each probe has its own shell so exit, cwd, etc. cannot affect the
        # next probe. Random delimiters preserve arbitrary multiline logs.
        marker = f"__octopus_{secrets.token_hex(16)}__"
        script = f"printf '{marker}'\n" + "\n".join(
            f"""bash -c {shlex.quote(cmd)}; printf '{marker}%d{marker}' "$?" """
            for cmd in commands
        )

    # With a nonempty CMD the official CLI resolves an existing session only.
    # It shell-quotes multiple CMD arguments itself. Never retry in shell mode.
    try:
        proc = await asyncio.create_subprocess_exec(
            executable, "ssh", "-s", session, "--", "bash", "-c", script,
            env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
        )
    except OSError:
        raise RuntimeError("Colab CLI unavailable") from None
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.CancelledError, TimeoutError) as exc:
        # Killing only the CLI would leave its SSH/bridge children running.
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.communicate()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return [(124, "", True)] * len(commands)

    if proc.returncode:
        return [(proc.returncode, "", False)] * len(commands)
    if len(commands) == 1:
        return [(0, stdout.decode(errors="replace"), False)]

    parts = stdout.split(marker.encode())
    if (len(parts) != len(commands) * 2 + 2 or parts[0] or parts[-1]
            or any(not re.fullmatch(rb"[0-9]{1,3}", code) or int(code) > 255 for code in parts[2:-1:2])):
        return [(1, "", False)] * len(commands)
    return [(int(code), output.decode(errors="replace") if code == b"0" else "", False)
            for output, code in zip(parts[1:-1:2], parts[2:-1:2])]


class ColabTransport:
    """Share a connection among concurrent monitor reads on the same session."""

    def __init__(self):
        self._pending: dict[tuple[str, float], _Batch] = {}

    async def run(self, node: ComputeNode, command: str, timeout: float = 15.0) -> CommandResult:
        session = node.ssh_config_alias
        if (node.provider != "colab" or node.role != "direct" or not isinstance(session, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", session)):
            raise ValueError("An explicit Colab session name is required")
        if not isinstance(command, str) or not command.strip() or "\x00" in command:
            raise ValueError("A nonempty monitor command is required")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Invalid monitor timeout")

        start = time.monotonic()
        key = (session, timeout)
        batch = self._pending.setdefault(key, _Batch())
        index = len(batch.commands)
        batch.commands.append(command)
        batch.waiters += 1
        try:
            await asyncio.sleep(0)  # Collect sibling probes scheduled this tick.
            if batch.task is None:
                del self._pending[key]
                batch.task = asyncio.create_task(_execute(session, batch.commands, timeout))
            results = await asyncio.shield(batch.task)
            code, output, timed_out = results[index]
            # Never return the CLI's diagnostics, arguments or session name.
            return CommandResult(
                node_id=node.node_id, command="colab monitor", exit_code=code, stdout=output,
                stderr="Colab monitor unavailable" if code else "",
                duration_sec=time.monotonic() - start, timed_out=timed_out,
            )
        finally:
            batch.waiters -= 1
            if not batch.waiters:
                if self._pending.get(key) is batch:
                    del self._pending[key]
                if batch.task is not None and not batch.task.done():
                    batch.task.cancel()
                    await asyncio.gather(batch.task, return_exceptions=True)
