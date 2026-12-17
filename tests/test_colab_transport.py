"""Only the temporary CLI shim is executable here. No account, runtime or SSH is used."""

import asyncio
from dataclasses import replace
import os
import signal

import pytest

from octopus.colab_transport import ColabTransport
from octopus.models import ComputeNode


NODE = ComputeNode(node_id="gpu", provider="colab", host="ignored.invalid", ssh_config_alias="existing-1")


@pytest.fixture
def cli(tmp_path, monkeypatch):
    # The shim emulates the CLI's argv-preserving -- CMD ARGS mode. Its only
    # executable is the test shell used to run fixed local fixtures.
    bin_dir = tmp_path / ".local/bin"
    bin_dir.mkdir(parents=True)
    command = bin_dir / "colab"
    command.write_text("""#!/bin/bash
set -eu
echo call >> "$HOME/calls"
[[ "$1" = ssh && "$2" = -s && "$4" = -- && "$5" = bash && "$6" = -c && $# = 7 ]]
[[ "$(command -v colab)" = "$HOME/.local/bin/colab" ]]
if [[ "$3" = "absent" ]]; then
    echo "session $3: secret=do-not-export"
    echo "token=do-not-export" >&2
    exit 2
fi
[[ "$3" = "existing-1" || "$3" = "existing-2" ]]
echo "connection $3 token=do-not-export" >&2
if [[ -f "$HOME/broken" ]]; then echo do-not-export; exit 0; fi
if [[ -f "$HOME/block" ]]; then
    /bin/sleep 30 &
    echo "$!">"$HOME/child"
    wait
    exit 0
fi
exec /bin/bash -c "$7"
""")
    command.chmod(0o700)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    spawn = asyncio.create_subprocess_exec

    async def only_shim(program, *args, **kwargs):
        assert program == str(command)
        return await spawn(program, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", only_shim)
    return tmp_path


def test_command_mode_and_short_gui_path(cli):
    result = asyncio.run(ColabTransport().run(NODE, """printf '%s' 'abc "quoted" $HOME'"""))
    assert result.exit_code == 0 and result.stdout == 'abc "quoted" $HOME'
    assert not result.stderr and "existing-1" not in str(result)
    assert (cli / "calls").read_text().splitlines() == ["call"]


@pytest.mark.parametrize("alias", [None, "", "   ", "-s", "--rm", "--force", "a\nb", " name", "test\x00"])
def test_missing_or_ambiguous_name_cannot_launch(cli, alias):
    with pytest.raises(ValueError):
        asyncio.run(ColabTransport().run(replace(NODE, ssh_config_alias=alias), "true"))
    assert not (cli / "calls").exists()


@pytest.mark.parametrize("command", ["", "    ", "\x00"])
def test_empty_command_cannot_enter_interactive_mode(cli, command):
    with pytest.raises(ValueError):
        asyncio.run(ColabTransport().run(NODE, command))
    assert not (cli / "calls").exists()


def test_missing_cli_does_not_fall_back_to_ssh(cli, monkeypatch):
    monkeypatch.setattr("octopus.colab_transport.shutil.which", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match="Colab CLI unavailable"):
        asyncio.run(ColabTransport().run(NODE, "true"))
    assert not (cli / "calls").exists()


def test_explicit_missing_session_does_not_fall_back_or_expose_diagnostics(cli):
    result = asyncio.run(ColabTransport().run(replace(NODE, ssh_config_alias="absent"), "true"))
    assert result.exit_code == 2
    assert not result.stdout and "absent" not in str(result) and "do-not-export" not in str(result)
    assert (cli / "calls").read_text().splitlines() == ["call"]


def test_same_session_tick_batches_multiline_payloads_and_isolates_status(cli):
    async def read():
        transport = ColabTransport()
        return await asyncio.gather(
            transport.run(NODE, "printf 'ALIVE=1\\nEXIT_CODE=\\n'"),
            transport.run(NODE, "echo do-not-export; exit 17"),
            transport.run(NODE, """printf 'line 1\\n'; printf '%s' "line 2's tail" """),
            transport.run(replace(NODE, ssh_config_alias="existing-2"), "printf 'other'"),
        )
    results = asyncio.run(read())
    assert [r.exit_code for r in results] == [0, 17, 0, 0]
    assert [r.stdout for r in results] == ["ALIVE=1\nEXIT_CODE=\n", "", "line 1\nline 2's tail", "other"]
    assert "do-not-export" not in str(results)
    assert (cli / "calls").read_text().splitlines() == ["call", "call"]


def test_cancelling_one_read_does_not_interrupt_other_probes(cli):
    async def read():
        transport = ColabTransport()
        first = asyncio.create_task(transport.run(NODE, "/bin/sleep 0.2"))
        second = asyncio.create_task(transport.run(NODE, "printf 'ALIVE=1'"))
        async with asyncio.timeout(2):
            while not (cli / "calls").exists():
                await asyncio.sleep(0.01)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        return await second

    assert asyncio.run(read()).stdout == "ALIVE=1"
    assert (cli / "calls").read_text().splitlines() == ["call"]


def test_unframed_batch_cannot_become_a_log(cli):
    (cli / "broken").touch()

    async def read():
        transport = ColabTransport()
        return await asyncio.gather(transport.run(NODE, "true"), transport.run(NODE, "true"))

    results = asyncio.run(read())
    assert all(r.exit_code != 0 and not r.stdout for r in results)
    assert "do-not-export" not in str(results)


@pytest.mark.parametrize("cancel", [False, True])
def test_timeout_and_cancellation_reap_the_local_process_group(cli, monkeypatch, cancel):
    (cli / "block").touch()
    original = os.killpg
    signals = []

    def track(pgid, sig):
        signals.append((pgid, sig))
        return original(pgid, sig)

    monkeypatch.setattr(os, "killpg", track)

    async def read():
        task = asyncio.create_task(ColabTransport().run(NODE, "true", timeout=10 if cancel else 0.4))
        async with asyncio.timeout(2):
            while not (cli / "child").exists():
                await asyncio.sleep(0.01)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await asyncio.wait_for(task, timeout=2)
            assert result.timed_out and result.exit_code == 124

    asyncio.run(read())
    assert signals and signals[0][1] == signal.SIGKILL
