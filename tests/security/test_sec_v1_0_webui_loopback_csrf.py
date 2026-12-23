"""Security Unit Group (v1.0.0): Multi-instance port fallback, DNS-rebinding defense, CSRF Origin checks & HttpOnly cookie auth."""

from __future__ import annotations

import http.client
import json
from pathlib import Path

from octopus.bridge import BridgeServer


def test_sec_multi_instance_eaddrinuse_ephemeral_loopback_fallback(tmp_path: Path):
    """Second BridgeServer colliding on requested_port must auto-fallback to an ephemeral 127.0.0.1 port."""
    shared_dir = tmp_path / "shared"
    srv1 = BridgeServer(data_dir=shared_dir, env_path=tmp_path / ".env", port=0)
    assert srv1.start_in_thread() is True
    try:
        occupied_port = srv1.port
        assert occupied_port > 0
        assert srv1.port_fallback is False

        # Second process/instance requests the exact occupied port
        srv2 = BridgeServer(data_dir=shared_dir, env_path=tmp_path / ".env", port=occupied_port)
        assert srv2.start_in_thread() is True
        try:
            assert srv2.port_fallback is True
            assert srv2.requested_port == occupied_port
            assert srv2.port != occupied_port
            assert srv2.port > 0
            assert srv2._httpd is not None
            assert srv2._httpd.server_address[0] == "127.0.0.1"
            assert srv1.token == srv2.token

            # Both loopback servers respond independently
            for srv in (srv1, srv2):
                conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
                conn.request("GET", "/api/v1/dashboard", headers={"X-Octopus-Token": srv.token})
                resp = conn.getresponse()
                data = json.loads(resp.read().decode("utf-8"))
                conn.close()
                assert resp.status == 200
                assert data["ok"] is True
        finally:
            srv2.stop()
    finally:
        srv1.stop()


def test_sec_dns_rebinding_host_header_403_block(tmp_path: Path):
    """Non-loopback Host headers (DNS-rebinding attack) must be rejected with 403 before serving HTML or APIs."""
    srv = BridgeServer(data_dir=tmp_path / "dns", env_path=tmp_path / ".env", port=0)
    assert srv.start_in_thread() is True
    try:
        malicious_hosts = [
            "evil.com",
            "evil.com:27182",
            "127.0.0.1.evil.com",
            "localhost.attacker.example:8080",
            "0.0.0.0:27182",
            "192.168.1.50:27182",
        ]
        for bad_host in malicious_hosts:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request(
                "GET",
                "/api/v1/dashboard",
                headers={"Host": bad_host, "X-Octopus-Token": srv.token},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 403, f"Expected 403 for Host={bad_host!r}, got {resp.status}"
            assert body == {"ok": False, "error": "Invalid Host header"}

            # Even GET / (HTML route) with ?token= must be blocked on invalid Host!
            conn2 = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn2.request("GET", f"/?token={srv.token}", headers={"Host": bad_host})
            resp2 = conn2.getresponse()
            body2 = json.loads(resp2.read().decode("utf-8"))
            conn2.close()
            assert resp2.status == 403
            assert body2["error"] == "Invalid Host header"

        # Valid loopback Host variants must succeed
        for good_host in ("127.0.0.1", "localhost", f"127.0.0.1:{srv.port}", f"localhost:{srv.port}"):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request(
                "GET",
                "/api/v1/dashboard",
                headers={"Host": good_host, "X-Octopus-Token": srv.token},
            )
            resp = conn.getresponse()
            _ = resp.read()
            conn.close()
            assert resp.status == 200, f"Valid Host={good_host!r} rejected with {resp.status}"
    finally:
        srv.stop()


def test_sec_csrf_origin_header_403_block_and_extension_loopback_allowlist(tmp_path: Path):
    """Mutating requests from external web Origins must return 403; loopback and browser-extension Origins pass."""
    srv = BridgeServer(data_dir=tmp_path / "csrf", env_path=tmp_path / ".env", port=0)
    assert srv.start_in_thread() is True
    try:
        forbidden_origins = [
            "https://attacker.example",
            "http://evil.com",
            "http://127.0.0.1.evil.com:27182",
            "https://localhost.attacker.org",
            "null",
        ]
        action_payload = json.dumps({"tool": "octopus_app_refresh", "args": {}})
        for bad_origin in forbidden_origins:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request(
                "POST",
                "/api/v1/action",
                body=action_payload,
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Origin": bad_origin,
                    "Cookie": f"octopus_session={srv.token}",
                    "X-Octopus-Token": srv.token,
                    "Content-Type": "application/json",
                },
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 403, f"Expected 403 for Origin={bad_origin!r}, got {resp.status}"
            assert body == {"ok": False, "error": "Forbidden cross-origin request"}

            # PUT and DELETE with external Origin must also be rejected with 403
            for method in ("PUT", "DELETE"):
                code, err_body = srv.handle_api_request(
                    method,
                    "/api/v1/action",
                    {"Origin": bad_origin, "X-Octopus-Token": srv.token},
                    action_payload,
                )
                assert code == 403
                assert err_body["error"] == "Forbidden cross-origin request"

        allowed_origins = [
            f"http://127.0.0.1:{srv.port}",
            "http://localhost:5173",
            "chrome-extension://abcdefghijklmnopabcdefghijklmnop",
            "moz-extension://12345678-1234-1234-1234-1234567890ab",
        ]
        for ok_origin in allowed_origins:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request(
                "POST",
                "/api/v1/action",
                body=action_payload,
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Origin": ok_origin,
                    "X-Octopus-Token": srv.token,
                    "Content-Type": "application/json",
                },
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 200, f"Allowed Origin={ok_origin!r} rejected with {resp.status}"
            assert body["ok"] is True
    finally:
        srv.stop()


def test_sec_unauthenticated_401_block_and_httponly_samesite_cookie_bootstrap(tmp_path: Path):
    """Unauthenticated /api/v1/dashboard & /api/v1/action return 401; /api/v1/auth/session issues HttpOnly SameSite=Strict cookie."""
    srv = BridgeServer(data_dir=tmp_path / "auth", env_path=tmp_path / ".env", port=0)
    assert srv.start_in_thread() is True
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)

        # 1. Unauthenticated login HTML must NEVER leak the secret pairing token
        conn.request("GET", "/", headers={"Host": f"127.0.0.1:{srv.port}"})
        r_login = conn.getresponse()
        login_text = r_login.read().decode("utf-8")
        assert r_login.status == 200
        assert srv.token not in login_text
        assert r_login.getheader("Set-Cookie") is None

        # 2. Unauthenticated or forged-cookie /api/v1/dashboard and /api/v1/action -> 401
        for bad_cookie in ("", "octopus_session=forged", f"octopus_session={srv.token[:-1]}x"):
            hdrs = {"Host": f"127.0.0.1:{srv.port}"}
            if bad_cookie:
                hdrs["Cookie"] = bad_cookie
            conn.request("GET", "/api/v1/dashboard", headers=hdrs)
            r1 = conn.getresponse()
            _ = r1.read()
            assert r1.status == 401

            post_hdrs = {**hdrs, "Origin": f"http://127.0.0.1:{srv.port}", "Content-Type": "application/json"}
            conn.request("POST", "/api/v1/action", body='{"tool":"octopus_app_refresh","args":{}}', headers=post_hdrs)
            r2 = conn.getresponse()
            _ = r2.read()
            assert r2.status == 401

        # 3. Wrong token on POST /api/v1/auth/session -> 401 without Set-Cookie
        conn.request(
            "POST",
            "/api/v1/auth/session",
            body=json.dumps({"token": "wrong-token"}),
            headers={
                "Host": f"127.0.0.1:{srv.port}",
                "Origin": f"http://127.0.0.1:{srv.port}",
                "Content-Type": "application/json",
            },
        )
        r_bad_auth = conn.getresponse()
        _ = r_bad_auth.read()
        assert r_bad_auth.status == 401
        assert r_bad_auth.getheader("Set-Cookie") is None

        # 4. Valid token on POST /api/v1/auth/session -> 200 with HttpOnly; SameSite=Strict; Path=/
        conn.request(
            "POST",
            "/api/v1/auth/session",
            body=json.dumps({"token": srv.token}),
            headers={
                "Host": f"127.0.0.1:{srv.port}",
                "Origin": f"http://127.0.0.1:{srv.port}",
                "Content-Type": "application/json",
            },
        )
        r_ok_auth = conn.getresponse()
        auth_body = json.loads(r_ok_auth.read().decode("utf-8"))
        cookie_header = r_ok_auth.getheader("Set-Cookie") or ""
        assert r_ok_auth.status == 200
        assert auth_body == {"ok": True}
        assert f"octopus_session={srv.token}" in cookie_header
        assert "HttpOnly" in cookie_header
        assert "SameSite=Strict" in cookie_header
        assert "Path=/" in cookie_header

        # 5. Subsequent cookie-authenticated GET /api/v1/dashboard succeeds with 200
        conn.request(
            "GET",
            "/api/v1/dashboard",
            headers={"Host": f"127.0.0.1:{srv.port}", "Cookie": f"octopus_session={srv.token}"},
        )
        r_dash = conn.getresponse()
        dash_body = json.loads(r_dash.read().decode("utf-8"))
        assert r_dash.status == 200
        assert dash_body["ok"] is True

        # 6. Cross-port localhost Origin (e.g. tunneled web app on localhost:8888) MUST NOT ride ambient cookie!
        conn.request(
            "GET",
            "/api/v1/dashboard",
            headers={
                "Host": f"127.0.0.1:{srv.port}",
                "Origin": "http://localhost:8888",
                "Cookie": f"octopus_session={srv.token}",
            },
        )
        r_cross_port = conn.getresponse()
        _ = r_cross_port.read()
        assert r_cross_port.status == 401
        assert r_cross_port.getheader("Access-Control-Allow-Credentials") is None

        # 7. Pre-auth oversized Content-Length (> 256 KiB) MUST be rejected with 413 immediately
        conn.request(
            "POST",
            "/api/v1/action",
            body="x",
            headers={
                "Host": f"127.0.0.1:{srv.port}",
                "Content-Length": str(512 * 1024),
                "Content-Type": "application/json",
            },
        )
        r_big = conn.getresponse()
        _ = r_big.read()
        conn.close()
        assert r_big.status == 413
    finally:
        srv.stop()
