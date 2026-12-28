"""Offline tests of the CompShare v1 wire boundary; no network or credentials."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from octopus import compshare as cs

HOST = "cpod-abcd123"
ARGS = ("cn-sh2", "cn-sh2-02", "4090", "compshareImage-test", 1, 16, 64, 100)
run = asyncio.run


@pytest.fixture
def cli(monkeypatch):
    queue = []
    calls = []

    async def spawn(*args, **kw):
        assert args[:2] == ("fake-compshare", "--json")
        assert "--show-sensitive" not in args
        assert kw["stdin"] == kw["stderr"] == asyncio.subprocess.DEVNULL
        assert kw["env"]["COMPSHARE_INSIGHTS_URL"] == ""
        assert not kw.get("shell")
        calls.append(args[2:])
        reply = queue.pop(0)
        if isinstance(reply, Mock):
            return reply
        rc, envelope = (reply if isinstance(reply, tuple) else (0, dict(ok=True, data=reply)))
        raw = json.dumps(dict(schema_version="1", **envelope)).encode()
        return Mock(returncode=rc, communicate=AsyncMock(return_value=(raw, None)))

    monkeypatch.setattr(cs, "_cli", lambda: "fake-compshare")
    monkeypatch.setattr(cs.asyncio, "create_subprocess_exec", spawn)
    return queue, calls


def test_local_status_no_credential_disclosure(cli):
    q, calls = cli
    for source, expected in (("profile", True), ("environment", True), ("incomplete", False),
                             ("unconfigured", False)):
        q.extend([{"version": "0.5.12"}, dict(credential_source=source, private_key="never-share")])
        status = run(cs.status())
        assert status == dict(installed=True, configured=expected, credential_source=source,
                              version="0.5.12")
    assert set(calls) == {("version",), ("config", "list")}


def test_lists_and_exact_inventory(cli):
    q, calls = cli
    q.extend([
        dict(items=[dict(UHostId=HOST, State="Running", GPU=1, GpuType="4090", Name="secret",
                         Password="secret", Region=ARGS[0], Zone=ARGS[1])]),
        dict(items=[dict(Region=ARGS[0], Zone=ARGS[1])]),
        dict(items=[dict(CompShareImageId=ARGS[3], Status="Available", Name="PyTorch", Token="secret")]),
        dict(Inventory={"4090": [dict(Gpu=2, Cpu=32, Mem=128, ResourceEnough=False),
                                  dict(Gpu=1, Cpu=16, Mem=64, ResourceEnough=True)],
                        "3090": [dict(Gpu=2, ResourceEnough=True)]}),
    ])
    result = run(cs.instances())
    assert result[0]["instance_id"] == HOST and result[0]["gpu_count"] == 1
    assert "secret" not in json.dumps(result)
    assert run(cs.zones()) == [{"region": ARGS[0], "zone": ARGS[1]}]
    assert run(cs.images(*ARGS[:2])) == [dict(image_id=ARGS[3], name="PyTorch", state="Available")]
    available = run(cs.capacity(*ARGS[:4]))
    assert len(available) == 1 and available[0]["memory_gib"] == 64
    assert "--available" in calls[-1] and "--image" in calls[-1]


def plan():
    return dict(dry_run=True, selection=dict(Region=ARGS[0], Zone=ARGS[1], GpuType=ARGS[2],
                CompShareImageId=ARGS[3], GPU=1, CPU=16, Memory=65536, ChargeType="Postpay", MaxCount=1),
                capacity=dict(Gpu=1, Cpu=16, Mem=64, ResourceEnough=True),
                price=dict(PriceDetails=[dict(ChargeType="Postpay", Instance=1.8, Disks=.1,
                                              SystemDisks=0., CompShareImage=.1)]))


def test_preview_and_guarded_create(cli):
    q, calls = cli
    q.extend([plan(), plan(), dict(instance=dict(UHostIds=[HOST], Password="private"), price=plan()["price"])])
    assert run(cs.quote(*ARGS))["price_cny"] == 2
    created = run(cs.create(*ARGS, max_price=2))
    assert created["instance_id"] == HOST and created["dry_run"] is False
    assert "private" not in json.dumps(created)
    preview, second, buy = calls
    assert preview == second and "--dry-run" in preview and "--yes" not in preview
    assert "--no-wait" in buy and "--yes" in buy
    for flag, expected in (("--charge", "Postpay"), ("--max-count", "1"), ("--max-price", "2"),
                           ("--count", "1"), ("--memory", "64GiB")):
        assert buy[buy.index(flag)+1] == expected


def test_budget_and_ambiguous_write(cli):
    q, calls = cli
    q.append(plan())
    with pytest.raises(cs.CompShareError):
        run(cs.create(*ARGS, max_price=1.99))
    assert len(calls) == 1 and "--dry-run" in calls[0]
    q.extend([plan(), (1, dict(ok=False, error=dict(message="secret")))])
    with pytest.raises(cs.CompShareError, match="unconfirmed") as err:
        run(cs.create(*ARGS, max_price=2))
    assert "secret" not in str(err.value)
    assert len([a for a in calls if "--yes" in a]) == 1


@pytest.mark.parametrize("invalid", ["NaN", None, True, -1, float("inf"), 0, 1.111])
def test_unsafe_maximum(cli, invalid):
    with pytest.raises(cs.CompShareError):
        run(cs.create(*ARGS, max_price=invalid))
    assert not cli[1]


def test_cannot_purchase_missing_or_inconsistent_preview(cli):
    q, calls = cli
    for key, wrong in (("price", {}), ("capacity", {}), ("selection", {}), ("dry_run", False)):
        q.append({**plan(), key: wrong})
        with pytest.raises(cs.CompShareError):
            run(cs.create(*ARGS, max_price=10))
    assert all("--dry-run" in args for args in calls)


def test_stop_is_confirmed_and_scoped(cli):
    q, calls = cli
    for state in ("Running", "Stopped"):
        q.append(dict(succeeded=[dict(instance=HOST, final=dict(UHostSet=[
            dict(UHostId=HOST, State=state)]))], failed=[]))
    with pytest.raises(cs.CompShareError):
        run(cs.stop(HOST))
    assert run(cs.stop(HOST)) == {"instance_id": HOST, "state": "Stopped"}
    assert all(c[:3] == ("instance", "stop", HOST) and "--wait" in c for c in calls)


def test_error_disclosure_and_ssh_exit_code(cli):
    q, calls = cli
    q.extend([dict(instance=HOST, exit_code=0, stdout="gpu", stderr=""),
              (2, dict(ok=False, error=dict(code="remote_exit_nonzero", message="private",
                 details=dict(instance=HOST, phase="remote_command", exit_code=2, stdout="", stderr="oops")))),
              (1, dict(ok=False, error=dict(code="api_error", message="private")))])
    command = "printf '%s' '--show-sensitive'"
    assert run(cs.ssh(HOST, command)) == (0, "gpu", "")
    assert calls[-1][-4:] == ("--", "bash", "-lc", command)
    assert "--no-cache" in calls[-1] and "--no-wait" in calls[-1]
    assert run(cs.ssh(HOST, "exit 2")) == (2, "", "oops")
    with pytest.raises(cs.CompShareError) as err:
        run(cs.ssh(HOST, "ls"))
    assert "private" not in str(err.value)


def test_copy_direction(cli, tmp_path):
    q, calls = cli
    for upload in (True, False):
        q.append(dict(instance=HOST, exit_code=0))
        run(cs.copy(HOST, tmp_path, "/workspace/path", upload))
        expected = (str(tmp_path), ":/workspace/path")
        assert calls[-1][-2:] == (expected if upload else expected[::-1])
    with pytest.raises(cs.CompShareError):
        run(cs.copy(HOST, tmp_path, "/workspace/../path"))
    assert len(calls) == 2


@pytest.mark.parametrize("identity", ["uhost-", "-i", "cpod-1;echo", HOST+"\n", "../cpod-1", 1])
def test_fail_closed_before_exec(cli, identity):
    with pytest.raises(cs.CompShareError):
        run(cs.stop(identity))
    assert not cli[1]


def test_timeout_cleanup(cli):
    proc = Mock(returncode=None, communicate=AsyncMock(side_effect=TimeoutError),
                wait=AsyncMock(return_value=1))
    cli[0].append(proc)
    with pytest.raises(cs.CompShareTimeout, match="timeout"):
        run(cs.ssh("uhost-abc", "true"))
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()
