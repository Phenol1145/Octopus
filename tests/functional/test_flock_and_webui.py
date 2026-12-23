"""Functional TDD tests for cross-process file locking (#8) and standalone Web Console (#12)."""

from __future__ import annotations

import asyncio
import http.client
import json
import multiprocessing
from pathlib import Path
import subprocess

from octopus.bridge import BridgeServer, _extract_auth_token
from octopus.cost import CostLedger
from octopus.filelock import interprocess_lock
from octopus.jobs import JobManager
from octopus.models import CommandResult, ComputeNode, CostPolicy, ProviderProfile, StorageProfile
from octopus.providers import ProviderRegistry
from octopus.registry import NodeRegistry
from octopus.storage import StorageRegistry
import octopus.web as octopus_web


def _mp_ledger_and_storage_worker(data_dir_str: str, worker_idx: int, barrier: object) -> None:
    data_dir = Path(data_dir_str)
    ledger = CostLedger(data_dir)
    p_reg = ProviderRegistry(data_dir)
    s_reg = StorageRegistry(data_dir)
    node = ComputeNode(
        node_id=f"node-{worker_idx}",
        host=f"10.0.0.{worker_idx + 1}",
        cost_policy=CostPolicy(hourly_rate=2.5, currency="CNY"),
    )
    barrier.wait(timeout=10)
    for step in range(4):
        ledger.start_session(node, project="flock-test", experiment=f"w{worker_idx}-s{step}")
        p_reg.upsert_provider(
            ProviderProfile(
                provider_id=f"custom-p-{worker_idx}-{step}",
                display_name=f"Custom {worker_idx}-{step}",
                category="rental",
            )
        )
        s_reg.upsert_profile(
            StorageProfile(
                profile_id=f"store-{worker_idx}-{step}",
                kind="webdav",
                endpoint_url="https://dav.example.com",
            )
        )


def test_filelock_across_all_registries_and_multiprocess_integrity(tmp_path: Path):
    """All 5 persistent stores create their dedicated .*.lock files and preserve concurrent updates."""
    data_dir = tmp_path / "shared_data"
    n_reg = NodeRegistry(data_dir)
    p_reg = ProviderRegistry(data_dir)
    s_reg = StorageRegistry(data_dir)
    ledger = CostLedger(data_dir)
    jobs = JobManager(data_dir)

    node = ComputeNode(node_id="n-1", host="connect.westb.seetacloud.com", provider="autodl")
    n_reg.upsert_node(node)
    p_reg.upsert_provider(ProviderProfile(provider_id="lab-1", display_name="Lab 1"))
    s_reg.upsert_profile(StorageProfile(profile_id="dav-1", kind="webdav", endpoint_url="https://dav.local"))
    ledger.start_session(node, project="init")

    async def fake_runner(_node: ComputeNode, _cmd: str) -> CommandResult:
        return CommandResult(
            node_id=_node.node_id,
            command=_cmd,
            exit_code=0,
            stdout="BACKEND=nohup\nPID=4242\n",
            stderr="",
            duration_sec=0.01,
        )

    asyncio.run(jobs.launch_job(node=node, runner=fake_runner, command="echo hi"))

    assert (data_dir / ".nodes.lock").exists()
    assert (data_dir / ".providers.lock").exists()
    assert (data_dir / ".storage.lock").exists()
    assert (data_dir / ".cost_ledger.lock").exists()
    assert (data_dir / ".jobs.lock").exists()

    # Nested re-entrancy on the same lockfile in the same thread
    lock_file = data_dir / ".manual.lock"
    with interprocess_lock(lock_file):
        with interprocess_lock(lock_file):
            assert lock_file.exists()

    # Multi-process concurrent CostLedger + ProviderRegistry + StorageRegistry writes
    mp_ctx = multiprocessing.get_context("spawn")
    barrier = mp_ctx.Barrier(4)
    procs = [
        mp_ctx.Process(target=_mp_ledger_and_storage_worker, args=(str(data_dir), idx, barrier))
        for idx in range(4)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=20)
        assert p.exitcode == 0

    assert len(ledger.list_sessions()) == 1 + (4 * 4)
    custom_provs = [p for p in p_reg.list_providers() if p.provider_id.startswith("custom-p-")]
    assert len(custom_provs) == 16
    assert len(s_reg.list_profiles()) == 1 + 16


def test_webui_login_html_cookie_bootstrap_dashboard_and_standalone_crud(tmp_path: Path):
    """BridgeServer hosts login HTML, token/cookie bootstrap, /api/v1/dashboard, and standalone /api/v1/action CRUD."""
    data_dir = tmp_path / "web_data"
    ui_html = tmp_path / "dashboard.html"
    ui_html.write_text("<!DOCTYPE html><html><body><h1>Custom Octopus Bundle</h1></body></html>", encoding="utf-8")

    # Verify _extract_auth_token precedence: X-Octopus-Token header > Cookie > query_params
    assert (
        _extract_auth_token(
            {"X-Octopus-Token": "hdr-tok", "Cookie": "octopus_session=cookie-tok"},
            {"token": ["query-tok"]},
        )
        == "hdr-tok"
    )
    assert (
        _extract_auth_token(
            {"Cookie": "other=1; octopus_session=cookie-tok; theme=dark"},
            {"token": ["query-tok"]},
        )
        == "cookie-tok"
    )

    srv = BridgeServer(
        data_dir=data_dir,
        env_path=tmp_path / ".env",
        port=0,
        ui_html_path=ui_html,
    )
    assert srv.start_in_thread() is True
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)

        # 1. Unauthenticated GET / serves login HTML page
        conn.request("GET", "/", headers={"Host": f"127.0.0.1:{srv.port}"})
        resp = conn.getresponse()
        login_html = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "text/html" in (resp.getheader("Content-Type") or "")
        assert "Octopus Web Console — Local Authentication" in login_html
        assert "./bin/octopus-web --open" in login_html
        assert "/api/v1/auth/session" in login_html

        # 2. GET /dashboard?token=<valid> serves dashboard bundle AND sets HttpOnly session cookie
        conn.request("GET", f"/dashboard?token={srv.token}", headers={"Host": f"localhost:{srv.port}"})
        resp = conn.getresponse()
        dash_html = resp.read().decode("utf-8")
        set_cookie = resp.getheader("Set-Cookie") or ""
        assert resp.status == 200
        assert "Custom Octopus Bundle" in dash_html
        assert f"octopus_session={srv.token}" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=Strict" in set_cookie

        cookie_hdr = {
            "Host": f"127.0.0.1:{srv.port}",
            "Origin": f"http://127.0.0.1:{srv.port}",
            "Cookie": f"octopus_session={srv.token}",
            "Content-Type": "application/json",
        }

        # 3. Standalone CRUD via POST /api/v1/action (action_handler=None)
        srv.registry.upsert_node(ComputeNode(node_id="temp-node-1", host="10.1.2.3"))

        conn.request(
            "POST",
            "/api/v1/action",
            body=json.dumps(
                {
                    "tool": "octopus_app_upsert_provider",
                    "args": {
                        "provider_id": "tsinghua-slurm",
                        "display_name": "Tsinghua HPC",
                        "category": "slurm",
                        "default_currency": "CNY",
                    },
                }
            ),
            headers=cookie_hdr,
        )
        resp = conn.getresponse()
        up_body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert up_body["ok"] is True
        assert any(p["provider_id"] == "tsinghua-slurm" for p in up_body["state"]["providers"])

        conn.request(
            "POST",
            "/api/v1/action",
            body=json.dumps({"tool": "octopus_app_remove_node", "args": {"node_id": "temp-node-1"}}),
            headers=cookie_hdr,
        )
        resp = conn.getresponse()
        rm_node_body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert rm_node_body["ok"] is True
        assert rm_node_body["state"]["nodes"] == []

        conn.request(
            "POST",
            "/api/v1/action",
            body=json.dumps({"tool": "octopus_app_delete_provider", "args": {"provider_id": "tsinghua-slurm"}}),
            headers=cookie_hdr,
        )
        resp = conn.getresponse()
        rm_prov_body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert rm_prov_body["ok"] is True
        assert not any(p["provider_id"] == "tsinghua-slurm" for p in rm_prov_body["state"]["providers"])

        conn.request(
            "POST",
            "/api/v1/action",
            body=json.dumps({"tool": "octopus_app_refresh", "args": {"probe": False}}),
            headers=cookie_hdr,
        )
        resp = conn.getresponse()
        ref_body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert ref_body["ok"] is True
        assert ref_body["state"]["bridge"]["port"] == srv.port

        # 4. GET /api/v1/dashboard authenticated via cookie
        conn.request(
            "GET",
            "/api/v1/dashboard",
            headers={"Host": f"127.0.0.1:{srv.port}", "Cookie": f"octopus_session={srv.token}"},
        )
        resp = conn.getresponse()
        dash_state = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert dash_state["ok"] is True
        assert "nodes" in dash_state["state"]
        assert "providers" in dash_state["state"]
        assert "cost" in dash_state["state"]
        assert dash_state["state"]["bridge"]["running"] is True
        conn.close()
    finally:
        srv.stop()


def test_async_action_handler_and_standalone_octopus_web_launcher(tmp_path: Path, monkeypatch):
    """BridgeServer supports async action_handler callbacks, and bin/octopus-web + octopus.web launch cleanly."""
    data_dir = tmp_path / "launcher_data"

    async def custom_async_handler(tool: str, args: dict) -> dict:
        await asyncio.sleep(0.005)
        return {"handled_tool": tool, "echo": args}

    srv = BridgeServer(
        data_dir=data_dir,
        env_path=tmp_path / ".env",
        port=0,
        dashboard_provider=lambda: {"custom_snapshot": True, "nodes": []},
        action_handler=custom_async_handler,
    )
    code, dash = srv.handle_api_request("GET", "/api/v1/dashboard", {"X-Octopus-Token": srv.token})
    assert code == 200
    assert dash["state"]["custom_snapshot"] is True

    code, act = srv.handle_api_request(
        "POST",
        "/api/v1/action",
        {"X-Octopus-Token": srv.token},
        json.dumps({"tool": "ping_async", "args": {"x": 42}}),
    )
    assert code == 200
    assert act["ok"] is True
    assert act["handled_tool"] == "ping_async"
    assert act["echo"] == {"x": 42}

    # Test octopus.web.main with --open and --print-url
    opened_urls: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened_urls.append(url) or True)

    web_srv = octopus_web.create_web_server(
        data_dir=data_dir,
        env_path=tmp_path / ".env",
        port=0,
        start_bridge=True,
    )
    try:
        assert web_srv.running is True
        code2, act2 = web_srv.handle_api_request(
            "POST",
            "/api/v1/action",
            {"X-Octopus-Token": web_srv.token},
            json.dumps({"tool": "octopus_app_add_node", "args": {"host": "10.9.8.7", "node_id": "web-node-1"}}),
        )
        assert code2 == 200
        assert act2["ok"] is True
        assert any(n["node_id"] == "web-node-1" for n in act2["state"]["nodes"])
    finally:
        web_srv.stop()

    rc = octopus_web.main(["--data-dir", str(data_dir), "--port", "0", "--open", "--print-url"])
    assert rc == 0
    assert len(opened_urls) == 1
    assert f"token={web_srv.token}" in opened_urls[0]

    # Verify executable bin/octopus-web script
    repo_root = Path(__file__).resolve().parents[2]
    bin_web = repo_root / "bin" / "octopus-web"
    assert bin_web.is_file()
    proc = subprocess.run(
        [str(bin_web), "--data-dir", str(data_dir), "--port", "0", "--print-url"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"bin/octopus-web failed: {proc.stderr}"
    assert "http://127.0.0.1:" in proc.stdout
    assert f"token={web_srv.token}" in proc.stdout
