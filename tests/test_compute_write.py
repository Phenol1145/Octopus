"""Exercise the ChatGPT write boundary using temporary records and in-memory SSH doubles."""
import asyncio
import json
import shlex
from types import SimpleNamespace

import pytest
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from octopus.compute_write import register_compute_writes
from octopus.jobs import JobManager
from octopus.models import CommandResult, ComputeNode, RemoteJob
from octopus.monitor_snapshot import MonitorSnapshot


class Runner:
    def __init__(self):
        self.events = []
        self.writes = []
        self.fail = False
        self.stopped = False
        self.status_unavailable = False
        self.cards = ("0, GPU-private-0, NVIDIA A100, 0, 0, 81920\n"
                      "2, GPU-private-2, NVIDIA A100, 0, 0, 81920\n")

    async def run(self, node, command, timeout):
        if command.startswith("nvidia-smi "):
            self.events.append(("probe", node.node_id))
            output = self.cards
        elif "BACKEND=" in command or "kill-session" in command:
            launch = "BACKEND=" in command
            self.events.append(("launch" if launch else "stop", node.node_id))
            self.writes.append((node.node_id, command))
            if self.fail:
                return CommandResult(node.node_id, command, 255, "", "private-SSH-failure", 0)
            self.stopped = not launch
            output = "BACKEND=tmux\nPID=4321\n" if launch else ""
        elif "ALIVE=" in command:
            self.events.append(("status", node.node_id))
            if self.status_unavailable:
                return CommandResult(node.node_id, command, 255, "", "private-unreachable", 0)
            output = "EXIT_CODE=\nALIVE=" + ("0" if self.stopped else "1")
        else:
            raise AssertionError("Unexpected SSH operation")
        return CommandResult(node.node_id, command, 0, output, "private-stderr", 0)


@pytest.fixture
def live(tmp_path, monkeypatch):
    nodes = [
        ComputeNode("private-a", "private-host", user="private-user"),
        ComputeNode("private-b", "private-other", password_env_var="private-secret"),
        ComputeNode("private-cluster", "private-login", role="slurm_login"),
    ]
    jobs = [RemoteJob("job-private-old", "private-a", "private-name", "private-command",
                      started_at=100, pid=4321, tmux_session="oct_job-private-old", gpu_indices=[1])]
    for path, items in (("nodes", nodes), ("jobs", jobs)):
        (tmp_path / f"{path}.json").write_text(json.dumps([item.to_dict() for item in items]))

    runner = Runner()
    source = MonitorSnapshot(tmp_path, runner=runner)
    mcp = FastMCP("writes")
    register_compute_writes(mcp, source)
    target = source._alias("node", "private-b")
    public_job = source._alias("job", "job-private-old")
    setup = SimpleNamespace(
        mcp=mcp, source=source, runner=runner, decision="accept", prompts=[], on_prompt=None,
        launch={"node_id": target, "script": "train.py", "gpu_indices": [0]},
        stop={"job_id": public_job},
    )

    async def elicit(self, message, schema):
        setup.prompts.append(message)
        runner.events.append(("confirm", None))
        if setup.on_prompt:
            setup.on_prompt()
        if setup.decision == "unsupported":
            raise NotImplementedError("private-client-details")
        if setup.decision in ("cancel", "decline"):
            return SimpleNamespace(action=setup.decision, data=None)
        return SimpleNamespace(action="accept", data=SimpleNamespace(confirm=setup.decision == "accept"))

    monkeypatch.setattr(Context, "elicit", elicit)

    def call(action, **overrides):
        args = {**getattr(setup, action), **overrides}
        result = asyncio.run(mcp.call_tool(f"octopus_{action}_job", args))
        assert "private-" not in result.model_dump_json()
        assert "private-" not in " ".join(setup.prompts)
        return result

    setup.call = call
    setup.snapshot = lambda: {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    return setup


def test_compute_writes_are_explicit_and_never_marked_read_only(live):
    tools = {t.name: t for t in asyncio.run(live.mcp.list_tools())}
    launch, stop = tools["octopus_launch_job"], tools["octopus_stop_job"]
    assert set(launch.inputSchema["properties"]) == {"node_id", "script", "gpu_indices", "args"}
    assert set(stop.inputSchema["properties"]) == {"job_id"}
    assert launch.annotations.readOnlyHint is False
    assert stop.annotations.readOnlyHint is False and stop.annotations.destructiveHint is True
    assert launch.meta["ui"]["visibility"] == stop.meta["ui"]["visibility"] == ["model"]


@pytest.mark.parametrize("action", ["launch", "stop"])
@pytest.mark.parametrize("decision", ["decline", "cancel", "unchecked", "unsupported"])
def test_no_write_without_explicit_confirmation(live, action, decision):
    before = live.snapshot()
    live.decision = decision
    assert live.call(action).isError
    assert len(live.prompts) == 1
    assert not live.runner.writes
    assert live.snapshot() == before


@pytest.mark.parametrize("script", ["", "../outside.py", "-c", "train.sh", "train.py\nother.py"])
def test_invalid_scripts_are_rejected_before_confirmation(live, script):
    assert live.call("launch", script=script).isError
    assert not live.prompts and not live.runner.writes


@pytest.mark.parametrize("indices", [[True], ["0"], list(range(65))])
def test_fastmcp_rejects_invalid_gpu_schema(live, indices):
    with pytest.raises(ToolError, match="gpu_indices"):
        live.call("launch", gpu_indices=indices)
    assert not live.prompts and not live.runner.writes


@pytest.mark.parametrize("indices", [[], [-1], [0, 0], [9]])
def test_invalid_or_unavailable_card_selection_cannot_launch(live, indices):
    assert live.call("launch", gpu_indices=indices).isError
    assert not live.runner.writes


def test_failure_to_read_cards_is_never_treated_as_idle(live):
    live.runner.cards = ""
    assert live.call("launch").isError
    assert ("probe", "private-b") in live.runner.events
    assert not live.runner.writes


def test_alias_types_raw_values_and_non_direct_targets_are_not_interchangeable(live):
    for invalid in (live.stop["job_id"], "private-b", live.source._alias("node", "private-cluster")):
        assert live.call("launch", node_id=invalid).isError
    for invalid in (live.launch["node_id"], "job-private-old", live.source._alias("job", "missing")):
        assert live.call("stop", job_id=invalid).isError
    assert not live.prompts and not live.runner.writes


@pytest.mark.parametrize("indices,prefix", [
    ([0], ["python3", "-u"]),
    ([2, 0], ["torchrun", "--nproc_per_node=2"]),
])
def test_confirmed_launch_checks_the_selected_node_and_preserves_arg_boundaries(live, indices, prefix):
    args = ["--label", "run 'a' ; $(echo quoted)"]
    result = live.call("launch", gpu_indices=indices, args=args)
    assert not result.isError
    assert len(live.prompts) == 1 and live.launch["node_id"] in live.prompts[0]
    assert live.runner.events.index(("confirm", None)) < live.runner.events.index(("launch", "private-b"))
    assert live.runner.events.index(("probe", "private-b")) < live.runner.events.index(("launch", "private-b"))
    (target, command), = live.runner.writes
    assert target == "private-b"
    expected = shlex.join([*prefix, "train.py", *args])
    export = next(line for line in command.splitlines() if line.startswith("export CUDA_VISIBLE_DEVICES="))
    assert shlex.split(export) == ["export", "CUDA_VISIBLE_DEVICES=" + ",".join(map(str, indices))]
    assert expected in command and expected in live.prompts[0]
    assert "shutdown -h" not in command
    launched, = JobManager(live.source.directory).list_jobs(node_id=target)
    assert launched.command == expected and launched.gpu_indices == indices and not launched.auto_shutdown
    assert result.structuredContent["job_id"] == live.source._alias("job", launched.job_id)
    assert result.structuredContent["status"] == "running"


def test_confirmed_stop_targets_only_the_jobs_own_node_and_verifies_status(live):
    result = live.call("stop")
    assert not result.isError
    assert len(live.prompts) == 1 and live.stop["job_id"] in live.prompts[0]
    (target, command), = live.runner.writes
    assert target == "private-a" and "job-private-old" in command
    events = live.runner.events
    assert events.index(("confirm", None)) < events.index(("stop", "private-a"))
    assert ("status", "private-a") in events[events.index(("stop", "private-a")) + 1:]
    assert result.structuredContent["job_id"] == live.stop["job_id"]
    assert result.structuredContent["status"] == "stopped"


def test_stop_requires_fresh_confirmation_that_task_is_running(live):
    live.runner.status_unavailable = True
    assert live.call("stop").isError
    assert not live.runner.writes
    live.runner.status_unavailable = False
    live.runner.stopped = True
    assert live.call("stop").structuredContent["status"] == "stopped"
    assert not live.runner.writes


@pytest.mark.parametrize("action", ["launch", "stop"])
def test_remote_failure_does_not_publish_a_transition_or_leak_diagnostics(live, action):
    before = live.snapshot()
    live.runner.fail = True
    assert live.call(action).isError
    assert len(live.runner.writes) == 1
    assert live.snapshot() == before


@pytest.mark.parametrize("action", ["launch", "stop"])
def test_target_changed_during_confirmation_is_not_authorized(live, action):
    def change_target():
        path = live.source.directory / ("nodes.json" if action == "launch" else "jobs.json")
        records = json.loads(path.read_text())
        if action == "launch":
            records[1]["host"] = "private-reassigned"
        else:
            records[0]["node_id"] = "private-b"
        path.write_text(json.dumps(records))

    live.on_prompt = change_target
    assert live.call(action).isError
    assert not live.runner.writes


def test_another_writer_cannot_erase_new_jobs(tmp_path):
    first = JobManager(tmp_path)
    other = JobManager(tmp_path)
    node = ComputeNode("node", "test.invalid")
    a = asyncio.run(first.launch_job(node, lambda n, c: Runner().run(n,c,5), "train A"))
    b = asyncio.run(other.launch_job(node, lambda n, c: Runner().run(n,c,5), "train B"))
    assert {j.job_id for j in JobManager(tmp_path).list_jobs()} == {a.job_id, b.job_id}


def test_stop_requires_remote_job_identity_before_sending_signals(live):
    assert not live.call("stop").isError
    command = live.runner.writes[0][1]
    assert "ps -p" in command and "job-private-old/run.sh" in command
    assert command.index("ps -p") < command.index("kill-session")
