"""Offline end-to-end checks of CLI dispatch, local persistence and MCP interop."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from octopus import cli, compshare
from octopus.cost import CostLedger
from octopus.models import CommandResult
from octopus.registry import NodeRegistry
from octopus.server import create_octopus_server


class FakeRunner:
    """Two GPUs, one occupied, and a Slurm login endpoint. Never execute commands."""

    def __init__(self):
        self.calls = []

    async def run(self, node, command, timeout=60, env=None, stdin_data=None):
        self.calls.append((node.node_id, command, stdin_data))
        if "===NVIDIA_GPU===" in command:
            text = (
                "===HOSTNAME===\nworker\n===NVIDIA_GPU===\n"
                "0, A100, GPU-a, 0, 81920, 0, 0, 38, 25, 350\n"
                "1, A100, GPU-b, 0, 81920, 0, 0, 38, 25, 350\n"
                "===NVIDIA_PROCS===\nGPU-b, 401, python, 1\n"
            )
        elif "BACKEND=" in command:
            text = "BACKEND=nohup\nPID=12345\n"
        elif "ALIVE=" in command:
            text = "ALIVE=0\nEXIT_CODE=0\nFINISHED_AT=1700000000\n"
        elif "tail -n " in command:
            text = "epoch=1\n"
        elif "sbatch " in command:
            text = "Submitted batch job 456\n"
        elif "squeue " in command:
            text = "456|training|gpu|RUNNING|00:17|1|worker\n"
        elif "sinfo " in command:
            text = "gpu*|up|1:00:00|1|idle|gpu:a100:2\n"
        elif "scancel " in command:
            text = ""
        else:
            pytest.fail(f"Unexpected runner call on {node.node_id}")
        return CommandResult(node.node_id, command, 0, text, "", 0.001)


@pytest.fixture
def runner(monkeypatch, tmp_path):
    monkeypatch.setenv("OCTOPUS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OCTOPUS_WORKSPACE_MODE", "public")
    monkeypatch.setenv("OCTOPUS_AGENT_ID", "test")
    monkeypatch.setattr(compshare, "_run", AsyncMock(side_effect=AssertionError("Live CLI prohibited")))
    return FakeRunner()


def run(runner, *args):
    return asyncio.run(cli.run(list(args), runner=runner))


def test_heterogeneous_registry_and_fleet_selection(runner, tmp_path):
    for name, provider, target in (
        ("lab", "ssh", "lab-alias"),
        ("login", "slurm", "cluster"),
        ("notebook", "colab", "demo"),
        ("cloud", "compshare", "uhost-123"),
    ):
        assert run(runner, "node", "add", name, provider, target)["node_id"] == name
    nodes = {n["node_id"]: n for n in run(runner, "node", "list")["nodes"]}
    assert set(nodes) == {"login", "lab", "notebook", "cloud"}
    assert nodes["login"]["role"] == "slurm_login"
    assert nodes["notebook"]["currency"] == "CU"
    assert nodes["cloud"]["billing_mode"] == "per_instance"
    registry = NodeRegistry(tmp_path)
    assert registry.get_node("lab").ssh_config_alias == "lab-alias"
    assert registry.get_node("cloud").auth_type == "compshare_cli"
    assert registry.get_node("notebook").auth_type == "colab_cli"
    assert not runner.calls
    results = run(runner, "gpu", "--all")["nodes"]
    assert {r["node_id"] for r in results} == {"lab", "notebook", "cloud"}
    assert all(r["reachable"] and len(r["gpus"]) == 2 for r in results)


def test_job_confirmation_gpu_probe_and_billing(runner, tmp_path):
    run(runner, "node", "add", "cloud", "compshare", "cpod-123", "--hourly-rate", "2.50")
    job = ("job", "submit", "cloud", "--gpus")
    command = ("--", "python", "train.py", "--name", "two words")
    assert run(runner, *job, "0", *command)["dry_run"]
    assert not runner.calls
    assert not run(runner, "job", "list")["jobs"]
    with pytest.raises(cli.UsageError):
        run(runner, *job, "1", "--yes", *command)
    assert not CostLedger(tmp_path).list_sessions()
    assert all("BACKEND=" not in c for _, c, _ in runner.calls)
    launched = run(runner, *job, "0", "--yes", *command)
    assert launched["status"] == "running" and launched["gpu_indices"] == [0]
    calls = [cmd for _, cmd, _ in runner.calls]
    assert "===NVIDIA_GPU===" in calls[-2]
    assert "python train.py --name 'two words'" in calls[-1]
    assert 'CUDA_VISIBLE_DEVICES="0"' in calls[-1]
    jid = launched["job_id"]
    assert run(runner, "job", "list")["jobs"][0]["job_id"] == jid
    with pytest.raises(cli.UsageError):
        run(runner, "compshare", "stop", "cloud", "--yes")
    assert "epoch=1" in run(runner, "job", "logs", jid)["logs"]
    assert run(runner, "job", "status", jid)["status"] == "succeeded"
    # Exiting a process does not stop the rented instance.
    assert run(runner, "cost")["currencies"]["CNY"]["per_hour"] == 2.5
    assert len(CostLedger(tmp_path).list_sessions(active_only=True)) == 1


def test_slurm_preview_submit_queue_and_cancel(runner):
    run(runner, "node", "add", "login", "slurm", "cluster")
    base = ("slurm", "submit", "login", "--partition", "gpu", "--gpus", "2")
    command = ("--", "python", "run.py", "--batch", "4")
    assert run(runner, *base, *command)["dry_run"]
    assert not runner.calls
    result = run(runner, *base, "--yes", *command)
    assert str(result["slurm_id"]) == "456"
    script = runner.calls[-1][2]
    assert "#SBATCH --partition=gpu" in script and "#SBATCH --gres=gpu:2" in script
    assert "python run.py --batch 4" in script
    assert run(runner, "slurm", "partitions", "login")["partitions"][0]["partition"] == "gpu"
    jobs = run(runner, "slurm", "queue", "login")["jobs"]
    assert jobs[0]["slurm_id"] == "456" and jobs[0]["state"] == "RUNNING"
    assert run(runner, "slurm", "cancel", "login", "456")["dry_run"]
    assert "squeue " in runner.calls[-1][1]
    assert run(runner, "slurm", "cancel", "login", "456", "--yes")["cancellation_requested"]
    assert runner.calls[-1][1] == "scancel 456"


def test_compshare_quote_create_and_verified_stop(runner, tmp_path, monkeypatch):
    spec = (
        "--region",
        "cn-sh2",
        "--zone",
        "cn-sh2-02",
        "--gpu",
        "4090",
        "--image",
        "image-test",
        "--count",
        "2",
        "--cpu",
        "32",
        "--memory-gib",
        "128",
    )
    terms = ("cn-sh2", "cn-sh2-02", "4090", "image-test", 2, 32, 128, 100)
    quoted = dict(price_cny=4.25, currency="CNY", gpu_count=2, charge_type="Postpay", dry_run=True)
    quote = AsyncMock(return_value=quoted)
    create = AsyncMock(return_value=dict(quoted, instance_id="uhost-demo", dry_run=False))
    stop = AsyncMock(return_value=dict(instance_id="uhost-demo", state="Stopping"))
    monkeypatch.setattr(compshare, "quote", quote)
    monkeypatch.setattr(compshare, "create", create)
    monkeypatch.setattr(compshare, "stop", stop)
    assert run(runner, "compshare", "quote", *spec)["price_cny"] == 4.25
    quote.assert_awaited_once_with(*terms)
    purchase = ("compshare", "create", *spec, "--node", "box", "--max-price", "5")
    preview = run(runner, *purchase)
    assert preview["dry_run"] and preview["within_limit"]
    create.assert_not_awaited()
    assert not run(runner, "node", "list")["nodes"]
    assert run(runner, *purchase, "--yes")["instance_id"] == "uhost-demo"
    create.assert_awaited_once_with(*terms, 5.0)
    assert NodeRegistry(tmp_path).get_node("box").host == "uhost-demo"
    # The quoted rate is already for both cards.
    assert run(runner, "cost")["currencies"]["CNY"]["per_hour"] == 4.25
    shutdown = ("compshare", "stop", "box")
    assert run(runner, *shutdown)["dry_run"]
    stop.assert_not_awaited()
    with pytest.raises(cli.UsageError):
        run(runner, *shutdown, "--yes")
    assert len(CostLedger(tmp_path).list_sessions(active_only=True)) == 1
    stop.return_value = dict(instance_id="uhost-other", state="Stopped")
    with pytest.raises(cli.UsageError):
        run(runner, *shutdown, "--yes")
    assert len(CostLedger(tmp_path).list_sessions(active_only=True)) == 1
    stop.return_value = dict(instance_id="uhost-demo", state="Stopped")
    assert run(runner, *shutdown, "--yes")["state"] == "Stopped"
    stop.assert_awaited_with("uhost-demo")
    assert run(runner, "cost")["currencies"]["CNY"]["per_hour"] == 0.0
    assert not CostLedger(tmp_path).list_sessions(active_only=True)
    assert not runner.calls


def test_cli_json_local_status(runner, monkeypatch, capsys):
    status = dict(installed=True, configured=False, credential_source="unconfigured", version="0.5.12")
    monkeypatch.setattr(compshare, "status", AsyncMock(return_value=status))
    assert cli.main(["--json", "compshare", "status"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "data": status}


def test_mcp_tools_and_generic_shutdown_guard(runner, tmp_path, monkeypatch):
    status = AsyncMock(return_value=dict(installed=True, configured=False))
    monkeypatch.setattr(compshare, "status", status)

    async def scenario():
        server, ctx = create_octopus_server(
            data_dir=tmp_path, env_path=tmp_path / ".env", runner=runner, start_bridge=False
        )
        tools = {t.name for t in await server.list_tools()}
        expected = {"status", "instances", "zones", "images", "capacity", "quote"}
        assert {"octopus_compshare_" + action for action in expected} <= tools
        await server.call_tool("octopus_compshare_status", {})
        status.assert_awaited_once_with()
        await server.call_tool(
            "octopus_add_node", dict(node_id="cloud", provider="compshare", host="cpod-123", hourly_rate=2.5)
        )
        node = ctx.registry.get_node("cloud")
        assert node.auth_type == "compshare_cli"
        ctx.ledger.start_session(node)
        with pytest.raises(ToolError, match="compshare stop"):
            await server.call_tool("octopus_shutdown_node", dict(node_id="cloud", force=True))
        assert len(ctx.ledger.list_sessions(active_only=True)) == 1
        assert not runner.calls

    asyncio.run(scenario())
    assert run(runner, "node", "list")["nodes"][0]["node_id"] == "cloud"
