"""Local Loopback HTTP Bridge (127.0.0.1:27182) for the Octopus Companion Browser Extension.

Security guarantees:
- Binds strictly to 127.0.0.1 (never 0.0.0.0).
- Requires constant-time verified `X-Octopus-Token` header on every API request.
- Plaintext SSH passwords submitted from the browser extension's Shadow-DOM drawer
  are written directly to `~/.env` (mode 0600) under `OCTOPUS_SSH_PASS_<SLUG>` and
  never stored in `nodes.json`, returned in HTTP responses, or exposed to LLM context.
"""

from __future__ import annotations

import errno
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
from typing import Any

from octopus import __version__
from octopus.cost import CostLedger, suggest_gpu_rate
from octopus.models import CostPolicy, LifecyclePolicy
from octopus.registry import NodeRegistry
from octopus.ssh_parser import parse_ssh_command

DEFAULT_BRIDGE_PORT = 27182
_ENV_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def _slug_env_suffix(node_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", node_id.strip()).strip("_").upper()
    return cleaned or "NODE"


def _encode_dotenv_double_quoted(secret: str) -> str:
    escaped = (
        secret.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def ensure_bridge_token(data_dir: str | Path) -> str:
    """Load or atomically create a 0600 48-hex-char pairing token in `data_dir/bridge_token`."""
    base = Path(data_dir).expanduser()
    base.mkdir(parents=True, exist_ok=True)
    tok_path = base / "bridge_token"
    if tok_path.exists():
        existing = tok_path.read_text(encoding="utf-8").strip()
        if len(existing) >= 32:
            os.chmod(tok_path, 0o600)
            return existing

    token = secrets.token_hex(24)
    fd, tmp_name = tempfile.mkstemp(prefix=".bridge_token_", dir=str(base))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
        os.replace(tmp_name, tok_path)
        os.chmod(tok_path, 0o600)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return token


def upsert_env_secret(env_path: str | Path, key: str, secret_value: str) -> str:
    """Atomically insert or update `KEY="escaped"` inside `~/.env` with strict 0600 permissions."""
    norm_key = key.strip()
    if not _ENV_KEY_RE.match(norm_key):
        raise ValueError(f"Invalid environment variable name: {key!r}")

    path = Path(env_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)

    existing_lines: list[str] = []
    if path.exists():
        existing_lines = path.read_text(encoding="utf-8").splitlines()

    encoded_line = f"{norm_key}={_encode_dotenv_double_quoted(secret_value)}"
    key_pattern = re.compile(rf"^(?:export\s+)?{re.escape(norm_key)}\s*=")

    replaced = False
    new_lines: list[str] = []
    for ln in existing_lines:
        if key_pattern.match(ln.strip()):
            if not replaced:
                new_lines.append(encoded_line)
                replaced = True
        else:
            new_lines.append(ln)
    if not replaced:
        new_lines.append(encoded_line)

    fd, tmp_name = tempfile.mkstemp(prefix=".octopus_env_", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(new_lines) + "\n")
        os.replace(tmp_name, path)
        os.chmod(path, 0o600)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return norm_key


class BridgeServer:
    """Authenticated 127.0.0.1 HTTP server pairing the Octopus Browser Extension with local state."""

    def __init__(
        self,
        data_dir: str | Path,
        registry: NodeRegistry | None = None,
        ledger: CostLedger | None = None,
        env_path: str | Path = "~/.env",
        port: int = DEFAULT_BRIDGE_PORT,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.registry = registry or NodeRegistry(self.data_dir)
        self.ledger = ledger or CostLedger(self.data_dir)
        self.env_path = Path(env_path).expanduser()
        self.requested_port = port
        self.port = port
        self.token = ensure_bridge_token(self.data_dir)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.running = False
        self.running_externally = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def info(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "port": self.port,
            "token": self.token,
            "running": self.running or self.running_externally,
        }

    def handle_api_request(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        raw_body: str = "",
    ) -> tuple[int, dict[str, Any]]:
        """Pure protocol router shared by HTTP server and unit tests."""
        upper_method = method.upper()
        if upper_method == "OPTIONS":
            return 200, {"ok": True}

        # Case-insensitive header lookup for X-Octopus-Token
        provided = ""
        for hk, hv in headers.items():
            if hk.lower() == "x-octopus-token":
                provided = str(hv).strip()
                break
        if not provided or not hmac.compare_digest(provided, self.token):
            return 401, {"ok": False, "error": "Invalid or missing X-Octopus-Token"}

        if upper_method == "GET":
            if path.startswith("/api/v1/status"):
                nodes = self.registry.list_nodes()
                cost_sum = self.ledger.summarize(nodes=nodes)
                totals = cost_sum.get("totals_by_currency", {})
                active_sessions = [s.to_dict() for s in self.ledger.list_sessions(active_only=True)]
                burn_by_cur = {
                    cur: float(vals.get("current_burn_rate_per_hour", 0.0))
                    for cur, vals in totals.items()
                }
                return 200, {
                    "ok": True,
                    "version": __version__,
                    "node_count": len(nodes),
                    "active_billing_sessions": cost_sum.get("active_session_count", 0),
                    "active_sessions": active_sessions,
                    "burn_rate_by_currency": burn_by_cur,
                    "nodes": [n.to_dict() for n in nodes],
                    "cost_totals": totals,
                }
            return 404, {"ok": False, "error": f"Unknown endpoint: {path}"}

        if upper_method != "POST":
            return 405, {"ok": False, "error": f"Method not allowed: {upper_method}"}

        if len(raw_body.encode("utf-8")) > 1024 * 256:
            return 400, {"ok": False, "error": "Payload too large"}

        try:
            payload = json.loads(raw_body) if raw_body.strip() else {}
        except Exception as exc:
            return 400, {"ok": False, "error": f"Invalid JSON: {exc}"}

        if path == "/api/v1/nodes/parse":
            try:
                ssh_cmd = str(payload.get("ssh_command") or payload.get("text") or "").strip()
                node = parse_ssh_command(ssh_cmd)
                gpu_hint = str(payload.get("gpu_name") or "")
                rate_suggestion = suggest_gpu_rate(
                    gpu_hint or "RTX 4090",
                    currency=str(payload.get("currency") or ("CNY" if node.provider == "autodl" else "USD")),
                    provider=node.provider,
                )
                if node.provider == "autodl":
                    node.workdir = "/root/autodl-tmp"
                elif node.provider in ("runpod", "vastai"):
                    node.workdir = "/workspace"
                return 200, {
                    "ok": True,
                    "suggested_node": node.to_dict(),
                    "rate_suggestion": rate_suggestion,
                }
            except Exception as exc:
                return 400, {"ok": False, "error": str(exc)}

        if path == "/api/v1/nodes/enroll":
            try:
                ssh_cmd = str(payload.get("ssh_command") or "").strip()
                if not ssh_cmd:
                    raise ValueError("ssh_command is required")

                req_node_id = str(payload.get("node_id") or "").strip() or None
                role = str(payload.get("role") or "direct").strip()
                raw_password = str(payload.get("password") or "")
                explicit_env_var = str(payload.get("password_env_var") or "").strip() or None

                parsed = parse_ssh_command(
                    ssh_cmd,
                    node_id=req_node_id,
                    password_env_var=explicit_env_var,
                    role=role,
                )

                if payload.get("provider"):
                    parsed.provider = str(payload["provider"]).strip()

                if payload.get("workdir"):
                    parsed.workdir = str(payload["workdir"]).strip()
                elif parsed.provider == "autodl":
                    parsed.workdir = "/root/autodl-tmp"
                elif parsed.provider in ("runpod", "vastai"):
                    parsed.workdir = "/workspace"

                if isinstance(payload.get("tags"), list):
                    parsed.tags = [str(t).strip() for t in payload["tags"] if str(t).strip()]

                # Write plaintext password directly to local ~/.env (0600), NEVER to nodes.json
                if raw_password:
                    target_var = explicit_env_var or f"OCTOPUS_SSH_PASS_{_slug_env_suffix(parsed.node_id)}"
                    upsert_env_secret(self.env_path, target_var, raw_password)
                    parsed.auth_type = "password_env"
                    parsed.password_env_var = target_var

                budget_raw = payload.get("budget_limit")
                budget_val = float(budget_raw) if budget_raw not in (None, "") else None
                gpu_count_raw = payload.get("gpu_count")
                gpu_count_val = int(gpu_count_raw) if gpu_count_raw not in (None, "") else None

                parsed.cost_policy = CostPolicy(
                    hourly_rate=float(payload.get("hourly_rate") or 0.0),
                    currency=str(payload.get("currency") or ("CNY" if parsed.provider == "autodl" else "USD")).upper(),
                    billing_mode=str(payload.get("billing_mode") or "per_instance"),
                    stopped_storage_hourly_rate=float(payload.get("stopped_storage_hourly_rate") or 0.0),
                    gpu_count_override=gpu_count_val,
                    budget_limit=budget_val,
                )
                parsed.lifecycle = LifecyclePolicy(
                    idle_gpu_util_threshold=float(payload.get("idle_gpu_util_threshold") or 5.0),
                    idle_timeout_minutes=int(payload.get("idle_timeout_minutes") or 15),
                    auto_shutdown_on_idle=bool(payload.get("auto_shutdown_on_idle", False)),
                    shutdown_command=str(
                        payload.get("shutdown_command")
                        or ("shutdown -h now" if parsed.provider == "autodl" else "sudo -n shutdown -h now || shutdown -h now")
                    ),
                )

                saved = self.registry.upsert_node(parsed)

                billing_session_dict = None
                if payload.get("start_billing"):
                    sess = self.ledger.start_session(
                        saved,
                        project=str(payload.get("project") or "default"),
                        experiment=str(payload.get("experiment") or ""),
                        gpu_count=gpu_count_val or 1,
                        notes="Started from Octopus Browser Companion",
                    )
                    billing_session_dict = sess.to_dict()

                return 200, {
                    "ok": True,
                    "node": saved.to_dict(),
                    "billing_session": billing_session_dict,
                }
            except Exception as exc:
                return 400, {"ok": False, "error": str(exc)}

        if path == "/api/v1/nodes/stop-billing":
            node_id = str(payload.get("node_id") or "").strip()
            if not node_id:
                return 400, {"ok": False, "error": "node_id is required"}
            closed = self.ledger.stop_session(node_id=node_id)
            return 200, {
                "ok": True,
                "node_id": node_id,
                "stopped_count": len(closed),
            }

        return 404, {"ok": False, "error": f"Unknown endpoint: {path}"}

    def start_in_thread(self) -> bool:
        if self.running:
            return True

        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Octopus-Token")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.end_headers()
                self.wfile.write(raw)

            def _dispatch(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else ""
                hdrs = {k: v for k, v in self.headers.items()}
                status, body = bridge.handle_api_request(method, self.path, hdrs, raw)
                self._send_json(status, body)

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._dispatch("OPTIONS")

            def do_GET(self) -> None:  # noqa: N802
                self._dispatch("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._dispatch("POST")

        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", self.requested_port), Handler)
        except OSError as exc:
            if exc.errno in (errno.EADDRINUSE, errno.EPERM, errno.EACCES):
                self.running_externally = exc.errno == errno.EADDRINUSE
                return False
            raise

        self._httpd = httpd
        self.port = int(httpd.server_address[1])
        self.running = True
        self._thread = threading.Thread(target=httpd.serve_forever, name="octopus-bridge", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.running = False
