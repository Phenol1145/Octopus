"""The ChatGPT monitor returns derived measurements only, with no control plane."""

import asyncio
import json

import pytest

from octopus.jobs import JobManager
from octopus.models import CommandResult, ComputeNode, CostPolicy, RemoteJob
from octopus.monitor_snapshot import MonitorSnapshot, demo_snapshot
from octopus.ssh_parser import build_ssh_argv


class Runner:
    def __init__(self):
        self.calls = []
        self.pending = self.peak = 0

    async def run(self, node, command, timeout):
        assert 0 < timeout <= 5
        assert "ClearAllForwardings=yes" in node.extra_ssh_opts
        assert "PermitLocalCommand=no" in node.extra_ssh_opts
        assert "private-option" not in node.extra_ssh_opts
        self.calls.append((node.node_id, command))
        self.pending += 1
        self.peak = max(self.pending, self.peak)
        try:
            await asyncio.sleep(0.001)
            if node.node_id == "private-offline":
                raise OSError("private-error")
            if command.startswith("nvidia-smi --query-gpu="):
                out = "0, GPU-private, private-device-name, 82, 25600, 81920"
            elif command.startswith("tail -c 65536 "):
                out = "private-log\nstep=77/100 loss=0.54"
            else:
                assert "ALIVE=" in command
                out = "ALIVE=0\nEXIT_CODE=0" if "private-ended" in command else "ALIVE=1\nEXIT_CODE="
            return CommandResult(node.node_id, command, 0, out, "private-stderr", 0)
        finally:
            self.pending -= 1


def job(jid, nid="private-node", status="running"):
    return RemoteJob(jid, nid, "private-name", "private-command", gpu_indices=[0],
                     status=status, started_at=60, auto_shutdown=True)


def write_files(directory, jobs):
    nodes = [ComputeNode(nid, "private-host", password_env_var="private-secret", extra_ssh_opts=["private-option"],
                         cost_policy=CostPolicy(hourly_rate=1.5))
             for nid in {j.node_id for j in jobs} if nid != "private-missing"]
    (directory / "nodes.json").write_text(json.dumps([n.to_dict() for n in nodes]))
    (directory / "jobs.json").write_text(json.dumps([j.to_dict() for j in jobs]))


def test_live_monitor_redacts_host_job_logs_and_gpu_identifiers(tmp_path):
    runner = Runner()
    jobs = [job("private-job-a"), job("private-job-b"), job("private-done", "private-old", "succeeded")]
    write_files(tmp_path, jobs)
    monitor = MonitorSnapshot(tmp_path, runner=runner)
    view = asyncio.run(monitor.read())
    assert view["demo"] is False
    assert "private" not in json.dumps(view, allow_nan=False)
    a, b = view["jobs"]
    assert set(a) == {"job_id", "node_id", "name", "started_at", "status", "gpu_indices"}
    assert a["name"] != b["name"] and a["node_id"] == b["node_id"]
    assert set(view["metrics"]) == {a["job_id"], b["job_id"]}
    sample = view["metrics"][a["job_id"]]
    assert sample["gpus"][0]["utilization_gpu_pct"] == 82
    assert sample["training"]["loss"] == 0.54
    assert sample["training"]["progress_pct"] == 77
    assert len(runner.calls) == 5
    assert all(nid == "private-node" for nid, _ in runner.calls)
    write_files(tmp_path, [jobs[1]])
    latest = asyncio.run(monitor.read())
    assert latest["jobs"] == [b]
    assert latest["metrics"][b["job_id"]]["cost"]["scope"] == "estimate"


def test_live_probe_is_bounded_and_does_not_persist_terminal_results(tmp_path):
    runner = Runner()
    jobs = [job("private-ended"), job("private-off", "private-offline"), job("private-gone", "private-missing")]
    jobs += [job(f"private-{i}") for i in range(8)]
    write_files(tmp_path, jobs)
    before = {file.name: file.read_bytes() for file in tmp_path.iterdir()}
    view = asyncio.run(MonitorSnapshot(tmp_path, runner=runner).read())
    assert 1 < runner.peak <= 8
    assert len(view["jobs"]) == len(jobs) - 1
    unknown = {j["job_id"] for j in view["jobs"] if j["status"] == "unknown"}
    assert len(unknown) == 2
    assert set(view["unavailable_job_ids"]) == unknown
    assert "private" not in json.dumps(view)
    assert {file.name: file.read_bytes() for file in tmp_path.iterdir()} == before


def test_nonpersistent_probe_keeps_existing_manager_state(tmp_path):
    write_files(tmp_path, [job("private-ended")])
    manager = JobManager(tmp_path)
    node = ComputeNode("private-node", "private-host")
    async def probe(n, command):
        return CommandResult(n.node_id, command, 0, "ALIVE=0\nEXIT_CODE=0", "", 0)

    observed = asyncio.run(manager.refresh_job("private-ended", node, probe, persist=False))
    assert observed.status == "succeeded"
    assert manager.get_job("private-ended").status == "running"


def test_damaged_ledger_does_not_close_the_monitor_or_fabricate_expenses(tmp_path):
    write_files(tmp_path, [job("private-active")])
    (tmp_path / "cost_ledger.json").write_text("private-invalid")
    view = asyncio.run(MonitorSnapshot(tmp_path, runner=Runner()).read())
    sample, = view["metrics"].values()
    assert sample["cost"] is None
    assert sample["training"]["loss"] == 0.54
    assert "private" not in json.dumps(view)


def test_past_jobs_do_not_need_a_registry_ledger_or_transport(tmp_path, monkeypatch):
    write_files(tmp_path, [job("private-past", status="succeeded")])

    def forbidden(*args, **kwargs):
        pytest.fail("No active job needs additional access")

    for name in ("NodeRegistry", "CostLedger", "SSHTransport"):
        monkeypatch.setattr("octopus.monitor_snapshot." + name, forbidden)
    view = asyncio.run(MonitorSnapshot(tmp_path).read())
    assert not view["jobs"] and not view["metrics"] and not view["demo"]


def test_explicit_directory_must_exist(tmp_path):
    missing = tmp_path / "missing"
    with pytest.raises(ValueError):
        MonitorSnapshot(missing)
    assert not missing.exists()


def test_live_transport_requires_known_host_keys_and_never_updates_them(tmp_path, monkeypatch):
    write_files(tmp_path, [job("private-active")])
    calls = []

    class Offline:
        returncode = 255

        async def communicate(self, input=None):
            return b"", b"Host key verification failed"

    async def fake_ssh(*argv, **kwargs):
        calls.append(argv)
        return Offline()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_ssh)
    view = asyncio.run(MonitorSnapshot(tmp_path).read())
    assert view["jobs"][0]["status"] == "unknown"
    assert len(calls) == 3
    for argv in calls:
        assert "StrictHostKeyChecking=yes" in argv
        assert "StrictHostKeyChecking=accept-new" not in argv
        assert "UpdateHostKeys=no" in argv
        assert "ProxyCommand=none" in argv
        assert "VerifyHostKeyDNS=no" in argv
        assert "private-option" not in argv
    assert not (tmp_path / "ctl").exists()
    assert "StrictHostKeyChecking=accept-new" in build_ssh_argv(ComputeNode("old", "test.invalid"))


def test_demo_uses_only_synthetic_data_and_can_skip_history(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Demo must not load any registry, job file or transport")

    for name in ("JobManager", "NodeRegistry", "CostLedger", "SSHTransport"):
        monkeypatch.setattr("octopus.monitor_snapshot." + name, forbidden)
    view = asyncio.run(demo_snapshot())
    assert view["demo"] is True and view["unavailable_job_ids"] == []
    jid = view["jobs"][0]["job_id"]
    sample = view["metrics"][jid]
    assert len(sample["gpus"]) == 4
    assert sample["gpus"][2]["memory_used_mib"] > 60000
    assert sample["training"]["loss"] > 0 and sample["cost"]["amount"] > 0
    times = [frame["checked_at"] for frame in view["metric_history"]]
    assert len(times) >= 2 and times == sorted(times) and times[-1] < view["checked_at"]
    assert "metric_history" not in asyncio.run(demo_snapshot(include_history=False))


def test_colab_observation_never_invokes_the_configured_auto_create_proxy(tmp_path, monkeypatch):
    from octopus.colab_transport import ColabTransport
    write_files(tmp_path, [job("private-job")])
    path = tmp_path / "nodes.json"
    n, = json.loads(path.read_text())
    n.update(provider="colab", auth_type="ssh_config", ssh_config_alias="known-session")
    path.write_text(json.dumps([n]))
    def forbid(*a, **kw):
        pytest.fail("Colab must never fall back to the ordinary SSH config")
    monkeypatch.setattr("octopus.monitor_snapshot.SSHTransport", forbid)
    async def missing(self, node, command, timeout):
        raise RuntimeError("Session missing")
    monkeypatch.setattr(ColabTransport, "run", missing)
    view = asyncio.run(MonitorSnapshot(tmp_path).read())
    assert view["jobs"][0]["status"] == "unknown" and view["unavailable_job_ids"]
