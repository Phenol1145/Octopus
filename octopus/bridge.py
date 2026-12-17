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
from octopus.models import ComputeNode, CostPolicy, LifecyclePolicy
from octopus.providers import ProviderRegistry, inspect_ssh_command_explicit_fields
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
        provider_registry: ProviderRegistry | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.registry = registry or NodeRegistry(self.data_dir)
        self.ledger = ledger or CostLedger(self.data_dir)
        self.provider_registry = provider_registry or ProviderRegistry(self.data_dir)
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
        """Public connection status, also included in model-visible tool results."""
        return {
            "url": self.url,
            "port": self.port,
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
                providers_list = self.provider_registry.list_providers()
                cost_sum = self.ledger.summarize(nodes=nodes, providers=providers_list)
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
                    "providers": [p.to_dict() for p in providers_list],
                    "cost_totals": totals,
                    "by_provider": cost_sum.get("by_provider", {}),
                    "provider_budget_alerts": cost_sum.get("provider_budget_alerts", []),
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
                role_in = str(payload.get("role") or "").strip()
                explicit_fields = inspect_ssh_command_explicit_fields(ssh_cmd)
                if role_in:
                    explicit_fields.add("role")
                node = parse_ssh_command(ssh_cmd, role=role_in or "direct")

                req_provider = str(payload.get("provider") or "").strip()
                if req_provider:
                    explicit_fields.add("provider")
                    target_pid = req_provider
                else:
                    target_pid = self.provider_registry.match_provider_for_host(
                        node.host, role=role_in or "direct"
                    )

                if self.provider_registry.has_provider(target_pid):
                    self.provider_registry.apply_provider_defaults(
                        node,
                        explicit_fields=explicit_fields,
                        provider_id=target_pid,
                    )
                else:
                    node.provider = target_pid

                gpu_hint = str(payload.get("gpu_name") or "")
                raw_cur = str(
                    payload.get("currency") or node.cost_policy.currency or "CNY"
                ).strip().upper()
                lookup_cur = raw_cur if raw_cur in ("CNY", "USD") else "USD"
                rate_suggestion = suggest_gpu_rate(
                    gpu_hint or "RTX 4090",
                    currency=lookup_cur,
                    provider=node.provider,
                )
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
                host_in = str(payload.get("host") or "").strip()
                if not ssh_cmd and not host_in:
                    raise ValueError("ssh_command is required")

                req_node_id = str(payload.get("node_id") or "").strip() or None
                role_in = str(payload.get("role") or "").strip()
                raw_password = str(payload.get("password") or "")
                explicit_env_var = str(payload.get("password_env_var") or "").strip() or None

                explicit_fields: set[str] = set()
                if role_in:
                    explicit_fields.add("role")
                if explicit_env_var:
                    explicit_fields.update({"password_env_var", "auth_type"})

                if ssh_cmd:
                    explicit_fields |= inspect_ssh_command_explicit_fields(ssh_cmd)
                    parsed = parse_ssh_command(
                        ssh_cmd,
                        node_id=req_node_id,
                        password_env_var=explicit_env_var,
                        role=role_in or "direct",
                    )
                else:
                    parsed = ComputeNode(
                        node_id=req_node_id or host_in.replace(".", "-"),
                        host=host_in,
                        role=role_in or "direct",
                        password_env_var=explicit_env_var,
                        auth_type="password_env" if explicit_env_var else "key",
                    )

                if payload.get("user"):
                    parsed.user = str(payload["user"]).strip()
                    explicit_fields.add("user")
                if payload.get("port") not in (None, ""):
                    parsed.port = int(payload["port"])
                    explicit_fields.add("port")
                if payload.get("identity_file"):
                    parsed.identity_file = str(payload["identity_file"]).strip()
                    explicit_fields.update({"identity_file", "auth_type"})
                if payload.get("proxy_jump"):
                    parsed.proxy_jump = str(payload["proxy_jump"]).strip()
                    explicit_fields.add("proxy_jump")

                req_provider = str(payload.get("provider") or "").strip()
                if req_provider:
                    parsed.provider = req_provider
                    explicit_fields.add("provider")
                    target_pid = req_provider
                else:
                    target_pid = self.provider_registry.match_provider_for_host(
                        parsed.host,
                        role=parsed.role if "role" in explicit_fields else "direct",
                    )

                if payload.get("workdir"):
                    parsed.workdir = str(payload["workdir"]).strip()
                    explicit_fields.add("workdir")

                if isinstance(payload.get("tags"), list):
                    parsed.tags = [str(t).strip() for t in payload["tags"] if str(t).strip()]
                    explicit_fields.add("tags")

                # Write plaintext password directly to local ~/.env (0600), NEVER to nodes.json
                if raw_password:
                    target_var = explicit_env_var or f"OCTOPUS_SSH_PASS_{_slug_env_suffix(parsed.node_id)}"
                    upsert_env_secret(self.env_path, target_var, raw_password)
                    parsed.auth_type = "password_env"
                    parsed.password_env_var = target_var
                    explicit_fields.update({"auth_type", "password_env_var"})

                budget_raw = payload.get("budget_limit")
                budget_val = float(budget_raw) if budget_raw not in (None, "") else None
                gpu_count_raw = payload.get("gpu_count")
                gpu_count_val = int(gpu_count_raw) if gpu_count_raw not in (None, "") else None

                parsed.cost_policy = CostPolicy(
                    gpu_count_override=gpu_count_val,
                    budget_limit=budget_val,
                )
                if payload.get("hourly_rate") not in (None, ""):
                    parsed.cost_policy.hourly_rate = float(payload["hourly_rate"])
                    explicit_fields.add("hourly_rate")
                if payload.get("currency") not in (None, ""):
                    parsed.cost_policy.currency = str(payload["currency"]).strip().upper()
                    explicit_fields.add("currency")
                if payload.get("billing_mode") not in (None, ""):
                    parsed.cost_policy.billing_mode = str(payload["billing_mode"]).strip()
                    explicit_fields.add("billing_mode")
                if payload.get("stopped_storage_hourly_rate") not in (None, ""):
                    parsed.cost_policy.stopped_storage_hourly_rate = float(
                        payload["stopped_storage_hourly_rate"]
                    )
                    explicit_fields.add("stopped_storage_hourly_rate")

                parsed.lifecycle = LifecyclePolicy()
                if payload.get("idle_gpu_util_threshold") not in (None, ""):
                    parsed.lifecycle.idle_gpu_util_threshold = float(payload["idle_gpu_util_threshold"])
                    explicit_fields.add("idle_gpu_util_threshold")
                if payload.get("idle_timeout_minutes") not in (None, ""):
                    parsed.lifecycle.idle_timeout_minutes = int(payload["idle_timeout_minutes"])
                    explicit_fields.add("idle_timeout_minutes")
                if "auto_shutdown_on_idle" in payload and payload["auto_shutdown_on_idle"] is not None:
                    parsed.lifecycle.auto_shutdown_on_idle = bool(payload["auto_shutdown_on_idle"])
                    explicit_fields.add("auto_shutdown_on_idle")
                if payload.get("shutdown_command"):
                    parsed.lifecycle.shutdown_command = str(payload["shutdown_command"]).strip()
                    explicit_fields.add("shutdown_command")

                if self.provider_registry.has_provider(target_pid):
                    self.provider_registry.apply_provider_defaults(
                        parsed,
                        explicit_fields=explicit_fields,
                        provider_id=target_pid,
                    )
                else:
                    parsed.provider = target_pid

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
