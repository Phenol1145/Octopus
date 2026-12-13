"""TDD tests for Octopus Local Loopback Browser Extension Bridge (octopus/bridge.py)."""

import http.client
import json

from octopus.bridge import BridgeServer, ensure_bridge_token, upsert_env_secret
from octopus.cost import CostLedger
from octopus.registry import NodeRegistry
from octopus.transport import load_env_secrets


def test_ensure_bridge_token_and_upsert_env_secret_roundtrip(tmp_path):
    tok1 = ensure_bridge_token(tmp_path)
    assert len(tok1) >= 32
    tok2 = ensure_bridge_token(tmp_path)
    assert tok1 == tok2
    tok_path = tmp_path / "bridge_token"
    assert (tok_path.stat().st_mode & 0o777) == 0o600

    env_file = tmp_path / ".env"
    special_pw = "s3cr3t'Pass!#1$foo\"bar"
    upsert_env_secret(env_file, "OCTOPUS_SSH_PASS_AUTODL_1", special_pw)
    assert (env_file.stat().st_mode & 0o777) == 0o600

    # Verify exact round-trip decoding with transport.load_env_secrets!
    loaded = load_env_secrets(env_file)
    assert loaded["OCTOPUS_SSH_PASS_AUTODL_1"] == special_pw

    # Updating existing variable replaces in place without duplicate keys
    upsert_env_secret(env_file, "OCTOPUS_SSH_PASS_AUTODL_1", "newPass999")
    lines = [
        ln
        for ln in env_file.read_text(encoding="utf-8").splitlines()
        if ln.startswith("OCTOPUS_SSH_PASS_AUTODL_1=")
    ]
    assert len(lines) == 1
    assert load_env_secrets(env_file)["OCTOPUS_SSH_PASS_AUTODL_1"] == "newPass999"


def test_bridge_server_auth_enroll_parse_and_stop_billing(tmp_path):
    data_dir = tmp_path / "data"
    env_file = tmp_path / ".env"
    registry = NodeRegistry(data_dir)
    ledger = CostLedger(data_dir)
    server = BridgeServer(data_dir=data_dir, registry=registry, ledger=ledger, env_path=env_file, port=0)
    token = server.token

    # 1. Reject unauthenticated or wrong-token requests (prevents CSRF / drive-by localhost access)
    code, body = server.handle_api_request("GET", "/api/v1/status", {"X-Octopus-Token": "wrong-token"})
    assert code == 401
    assert body["ok"] is False

    # 2. Authenticated status
    code, body = server.handle_api_request("GET", "/api/v1/status", {"X-Octopus-Token": token})
    assert code == 200
    assert body["ok"] is True
    assert body["node_count"] == 0

    # 3. Parse helper endpoint
    code, parsed_resp = server.handle_api_request(
        "POST",
        "/api/v1/nodes/parse",
        {"X-Octopus-Token": token},
        json.dumps({"ssh_command": "ssh -p 38122 root@connect.westb.seetacloud.com", "gpu_name": "RTX 4090"}),
    )
    assert code == 200
    assert parsed_resp["suggested_node"]["provider"] == "autodl"
    assert parsed_resp["suggested_node"]["workdir"] == "/root/autodl-tmp"

    # 4. Enroll node from browser extension drawer WITH password & start_billing=True
    code, enrolled = server.handle_api_request(
        "POST",
        "/api/v1/nodes/enroll",
        {"X-Octopus-Token": token},
        json.dumps(
            {
                "ssh_command": "ssh -p 38122 root@connect.westb.seetacloud.com",
                "node_id": "autodl-westb-38122",
                "password": "my-autodl-secret-pw",
                "workdir": "/root/autodl-tmp",
                "hourly_rate": 2.48,
                "currency": "CNY",
                "billing_mode": "per_instance",
                "budget_limit": 50.0,
                "auto_shutdown_on_idle": True,
                "idle_timeout_minutes": 12,
                "start_billing": True,
                "project": "scaling-law",
            }
        ),
    )
    assert code == 200
    assert enrolled["ok"] is True
    node_dict = enrolled["node"]
    assert node_dict["node_id"] == "autodl-westb-38122"
    assert node_dict["auth_type"] == "password_env"
    assert node_dict["password_env_var"] == "OCTOPUS_SSH_PASS_AUTODL_WESTB_38122"
    assert node_dict["workdir"] == "/root/autodl-tmp"
    assert node_dict["cost_policy"]["hourly_rate"] == 2.48
    # Plaintext password MUST NEVER appear anywhere in response or nodes.json
    assert "my-autodl-secret-pw" not in json.dumps(enrolled)
    assert "my-autodl-secret-pw" not in (data_dir / "nodes.json").read_text(encoding="utf-8")
    # Secret WAS written to ~/.env with 0600 mode and decodes cleanly
    assert load_env_secrets(env_file)["OCTOPUS_SSH_PASS_AUTODL_WESTB_38122"] == "my-autodl-secret-pw"
    assert enrolled["billing_session"] is not None

    # Verify GET /api/v1/status exposes active_sessions and burn_rate_by_currency for Browser Extension UI
    code, st_after = server.handle_api_request("GET", "/api/v1/status", {"X-Octopus-Token": token})
    assert code == 200
    assert len(st_after["active_sessions"]) == 1
    assert st_after["active_sessions"][0]["node_id"] == "autodl-westb-38122"
    assert st_after["burn_rate_by_currency"]["CNY"] == 2.48

    # 5. Live loopback socket smoke check using raw HTTPConnection (bypassing HTTP_PROXY env)
    started = server.start_in_thread()
    if started:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            conn.request("GET", "/api/v1/status", headers={"X-Octopus-Token": token})
            resp = conn.getresponse()
            live_data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 200
            assert live_data["node_count"] == 1
        finally:
            server.stop()

    # 6. Stop billing from browser extension
    code, stopped = server.handle_api_request(
        "POST",
        "/api/v1/nodes/stop-billing",
        {"X-Octopus-Token": token},
        json.dumps({"node_id": "autodl-westb-38122"}),
    )
    assert code == 200
    assert stopped["ok"] is True
    assert stopped["stopped_count"] == 1
