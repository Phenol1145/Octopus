"""Security Unit Group (v0.2.0 update): Loopback-only BridgeServer binding, token auth & dotenv shell-expansion defense."""

from __future__ import annotations

from pathlib import Path
import pytest

from octopus.bridge import BridgeServer, ensure_bridge_token, upsert_env_secret
from octopus.cost import CostLedger
from octopus.registry import NodeRegistry
from octopus.transport import load_env_secrets


def test_bridge_server_strict_loopback_binding_token_enforcement_and_payload_cap(tmp_path: Path):
    """BridgeServer must bind strictly to 127.0.0.1, enforce constant-time X-Octopus-Token, and cap body <= 256KB."""
    data_dir = tmp_path / "data"
    srv = BridgeServer(
        data_dir=data_dir,
        registry=NodeRegistry(data_dir),
        ledger=CostLedger(data_dir),
        env_path=tmp_path / ".env",
        port=0,
    )
    srv.start_in_thread()
    try:
        assert srv._httpd is not None
        bound_ip, _ = srv._httpd.server_address[:2]
        assert bound_ip == "127.0.0.1", f"BridgeServer MUST NEVER bind outside loopback, got {bound_ip}"

        # Missing, empty, or near-miss tokens must all return 401
        # A random token can already end in zero. Always change its final digit.
        near_miss = srv.token[:-1] + ("1" if srv.token.endswith("0") else "0")
        assert near_miss != srv.token
        for bad_headers in ({}, {"X-Octopus-Token": ""}, {"X-Octopus-Token": near_miss}):
            code, resp = srv.handle_api_request("GET", "/api/v1/status", bad_headers)
            assert code == 401
            assert resp["ok"] is False

        # Oversized payload (> 256 KB) must be rejected before JSON parsing (DoS guard)
        huge_body = '{"a":"' + ("x" * (1024 * 260)) + '"}'
        code, resp = srv.handle_api_request(
            "POST", "/api/v1/nodes/parse", {"X-Octopus-Token": srv.token}, huge_body
        )
        assert code == 400
        assert "too large" in resp["error"].lower()
    finally:
        srv.stop()


def test_dotenv_secret_hardening_0600_mode_and_command_substitution_neutralization(tmp_path: Path):
    """upsert_env_secret must tighten lax 0644 files to 0600, reject key injection, and neutralize $() / backticks."""
    tok_dir = tmp_path / "tok"
    ensure_bridge_token(tok_dir)
    assert ((tok_dir / "bridge_token").stat().st_mode & 0o777) == 0o600

    env_file = tmp_path / ".env"
    env_file.write_text("EXISTING=1\n", encoding="utf-8")
    env_file.chmod(0o644)  # Simulate dangerously permissive pre-existing file

    for invalid_key in ("", "123KEY", "lowercase_key", "KEY=INJECT", "KEY;rm", "KEY\nNEW=1"):
        with pytest.raises(ValueError):
            upsert_env_secret(env_file, invalid_key, "secret")

    tricky_secret = '$(touch /tmp/pwned)`whoami`"quote"\\slash\nline2'
    upsert_env_secret(env_file, "OCTOPUS_SSH_PASS_HARDENED", tricky_secret)

    # Permissions must be forcibly tightened back to 0600
    assert (env_file.stat().st_mode & 0o777) == 0o600

    # Enroll response via BridgeServer must never echo plaintext password back
    data_dir = tmp_path / "bdata"
    srv = BridgeServer(
        data_dir=data_dir,
        registry=NodeRegistry(data_dir),
        ledger=CostLedger(data_dir),
        env_path=env_file,
        port=0,
    )
    code, body = srv.handle_api_request(
        "POST",
        "/api/v1/nodes/enroll",
        {"X-Octopus-Token": srv.token},
        '{"ssh_command":"ssh -p 22022 root@connect.bjb1.seetacloud.com","password":"SuperSecretValue99!"}',
    )
    assert code == 200
    serialized_resp = str(body)
    assert "SuperSecretValue99!" not in serialized_resp
    assert "SuperSecretValue99!" not in (data_dir / "nodes.json").read_text(encoding="utf-8")

    # Exact literal round-trip with zero shell evaluation
    secrets = load_env_secrets(env_file)
    assert secrets["OCTOPUS_SSH_PASS_HARDENED"] == tricky_secret
