"""Local Loopback HTTP Bridge & Standalone Web Console Server (127.0.0.1:27182).

Security guarantees:
- Binds strictly to 127.0.0.1 (never 0.0.0.0), automatically falling back to an ephemeral
  loopback port (`127.0.0.1:0`) when `requested_port` is already occupied (`EADDRINUSE`) so
  multiple concurrent MCP / Web-UI instances never crash on startup.
- Enforces DNS-rebinding protection via `Host` header validation (`127.0.0.1` / `localhost`).
- Enforces CSRF protection via `Origin` header validation on mutating requests (`POST`, `PUT`,
  `DELETE`), allowing only loopback origins and `chrome-extension://` / `moz-extension://`.
- Authenticates requests via constant-time `hmac.compare_digest` checking `X-Octopus-Token`
  header or `octopus_session` (`HttpOnly; SameSite=Strict; Path=/`) cookie.
- Plaintext SSH passwords submitted from the browser extension's Shadow-DOM drawer
  are written directly to `~/.env` (mode 0600) under `OCTOPUS_SSH_PASS_<SLUG>` and
  never stored in `nodes.json`, returned in HTTP responses, or exposed to LLM context.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import concurrent.futures
import errno
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socketserver
import inspect
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
from typing import Any
import urllib.parse

from octopus import __version__
from octopus.cost import GPU_PRICE_CATALOG, CostLedger, suggest_gpu_rate
from octopus.filelock import interprocess_lock
from octopus.jobs import JobManager
from octopus.models import ComputeNode, CostPolicy, LifecyclePolicy, ProviderProfile, StorageProfile
from octopus.providers import BUILTIN_PROVIDERS, ProviderRegistry, inspect_ssh_command_explicit_fields
from octopus.registry import NodeRegistry
from octopus.ssh_parser import parse_ssh_command
from octopus.storage import StorageRegistry

DEFAULT_BRIDGE_PORT = 27182
SESSION_COOKIE_NAME = "octopus_session"
_ENV_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_LOOPBACK_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?$", re.IGNORECASE)
_LOOPBACK_ORIGIN_RE = re.compile(
    r"^http://(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?$",
    re.IGNORECASE,
)
_EXTENSION_ORIGIN_RE = re.compile(r"^(?:chrome-extension|moz-extension)://[A-Za-z0-9._-]+/?$", re.IGNORECASE)
_MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})


class _LoopbackThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that skips `socket.getfqdn()` reverse-DNS lookup on `127.0.0.1`.

    Avoids 5–30s `mDNSResponder` `.local` stalls on macOS hosts/CI runners during `server_bind()`.
    """

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host or "127.0.0.1")
        self.server_port = int(port)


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


def _lookup_header(headers: Mapping[str, str], target_lower: str) -> tuple[bool, str]:
    for hk, hv in headers.items():
        if hk.lower() == target_lower:
            return True, str(hv).strip()
    return False, ""


def _is_valid_host_header(host_val: str) -> bool:
    m = _LOOPBACK_HOST_RE.fullmatch(host_val.strip())
    if not m:
        return False
    port_str = m.group(1)
    if port_str is not None:
        port_num = int(port_str)
        if port_num < 1 or port_num > 65535:
            return False
    return True


def _is_allowed_origin(origin_val: str) -> bool:
    cleaned = origin_val.strip()
    if not cleaned:
        return False
    m = _LOOPBACK_ORIGIN_RE.fullmatch(cleaned)
    if m:
        port_str = m.group(1)
        if port_str is not None:
            port_num = int(port_str)
            return 1 <= port_num <= 65535
        return True
    return bool(_EXTENSION_ORIGIN_RE.fullmatch(cleaned))


def _is_same_server_origin(origin_val: str, server_port: int) -> bool:
    """Return True only when `Origin` matches this `BridgeServer`'s own loopback port."""
    cleaned = origin_val.strip()
    if not cleaned:
        return False
    m = _LOOPBACK_ORIGIN_RE.fullmatch(cleaned)
    if not m:
        return False
    port_str = m.group(1)
    if port_str is None:
        return server_port in (0, 80)
    port_num = int(port_str)
    return server_port == 0 or port_num == server_port


def _parse_cookie_value(raw_cookie: str, cookie_name: str) -> str:
    if not raw_cookie:
        return ""
    try:
        jar = SimpleCookie()
        jar.load(raw_cookie)
        if cookie_name in jar:
            return jar[cookie_name].value.strip()
    except Exception:
        pass
    for chunk in raw_cookie.split(";"):
        part = chunk.strip()
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == cookie_name:
            val = v.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] == '"':
                val = val[1:-1]
            return val
    return ""


def _extract_auth_token(
    headers: Mapping[str, str],
    query_params: Mapping[str, Any] | None = None,
) -> str:
    """Extract bearer token checking `X-Octopus-Token` header first, then `octopus_session` Cookie."""
    has_hdr, hdr_tok = _lookup_header(headers, "x-octopus-token")
    if has_hdr and hdr_tok:
        return hdr_tok

    has_cookie, raw_cookie = _lookup_header(headers, "cookie")
    if has_cookie and raw_cookie:
        cookie_tok = _parse_cookie_value(raw_cookie, SESSION_COOKIE_NAME)
        if cookie_tok:
            return cookie_tok

    if query_params:
        raw_q = query_params.get("token")
        if isinstance(raw_q, list) and raw_q:
            return str(raw_q[0]).strip()
        if isinstance(raw_q, str) and raw_q.strip():
            return raw_q.strip()

    return ""


def _format_session_cookie(token: str) -> str:
    return f"{SESSION_COOKIE_NAME}={token}; HttpOnly; SameSite=Strict; Path=/"


def _run_awaitable_sync(awaitable: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(asyncio.run, awaitable)
        return fut.result()


def ensure_bridge_token(data_dir: str | Path) -> str:
    """Load or atomically create a 0600 48-hex-char pairing token in `data_dir/bridge_token`."""
    base = Path(data_dir).expanduser()
    base.mkdir(parents=True, exist_ok=True)
    tok_path = base / "bridge_token"
    with interprocess_lock(base / ".bridge_token.lock"):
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
                fh.flush()
                os.fsync(fh.fileno())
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
    lock_file = path.parent / f".{path.name}.octopus.lock"

    with interprocess_lock(lock_file):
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
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
            os.chmod(path, 0o600)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
    return norm_key


_LOGIN_PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Octopus Web Console — Local Authentication</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #0b1020;
      --card: #131b31;
      --border: #263459;
      --text: #e8eefc;
      --muted: #97a6c9;
      --accent: #4f8cff;
      --danger: #ff6b7a;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top, #17254a 0%, var(--bg) 62%);
      color: var(--text);
      padding: 24px;
    }
    .card {
      width: 100%;
      max-width: 480px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 28px;
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.45);
    }
    h1 { margin: 0 0 8px; font-size: 1.25rem; }
    p { margin: 0 0 18px; color: var(--muted); font-size: 0.92rem; line-height: 1.5; }
    label { display: block; font-size: 0.84rem; font-weight: 600; margin-bottom: 6px; }
    input {
      width: 100%;
      padding: 10px 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: #0d1426;
      color: var(--text);
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 0.9rem;
    }
    button {
      margin-top: 14px;
      width: 100%;
      padding: 10px 14px;
      border-radius: 8px;
      border: none;
      background: var(--accent);
      color: #fff;
      font-weight: 600;
      font-size: 0.92rem;
      cursor: pointer;
    }
    .hint {
      margin-top: 18px;
      padding: 12px;
      border-radius: 8px;
      background: #0d1426;
      border: 1px solid var(--border);
      font-size: 0.82rem;
      color: var(--muted);
    }
    code { color: #b7d1ff; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
    #err { margin-top: 10px; color: var(--danger); font-size: 0.85rem; min-height: 1.2em; }
  </style>
</head>
<body>
  <main class="card">
    <h1>Octopus Web Console — Local Authentication</h1>
    <p>This loopback console binds strictly to <code>127.0.0.1</code>. Enter your local pairing token to start an HttpOnly session.</p>
    <form id="auth-form">
      <label for="token-input">Local Pairing Token</label>
      <input id="token-input" type="password" autocomplete="off" placeholder="Paste token from bridge_token..." required />
      <button type="submit">Unlock Octopus Console</button>
      <div id="err" role="alert"></div>
    </form>
    <div class="hint">
      Tip: launch directly in your default browser via<br />
      <code>./bin/octopus-web --open</code>
    </div>
  </main>
  <script>
    document.getElementById('auth-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const errEl = document.getElementById('err');
      errEl.textContent = '';
      const token = document.getElementById('token-input').value.trim();
      try {
        const res = await fetch('/api/v1/auth/session', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token }),
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          window.location.replace('/');
        } else {
          errEl.textContent = data.error || 'Authentication failed';
        }
      } catch (err) {
        errEl.textContent = String(err);
      }
    });
  </script>
</body>
</html>
"""


class BridgeServer:
    """Authenticated 127.0.0.1 HTTP server hosting the Browser Extension API and Standalone Web Console."""

    def __init__(
        self,
        data_dir: str | Path,
        registry: NodeRegistry | None = None,
        ledger: CostLedger | None = None,
        env_path: str | Path = "~/.env",
        port: int = DEFAULT_BRIDGE_PORT,
        provider_registry: ProviderRegistry | None = None,
        dashboard_provider: Callable[[], dict[str, Any]] | None = None,
        action_handler: Callable[[str, dict[str, Any]], Any] | None = None,
        ui_html_path: str | Path | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.registry = registry or NodeRegistry(self.data_dir)
        self.ledger = ledger or CostLedger(self.data_dir)
        self.provider_registry = provider_registry or ProviderRegistry(self.data_dir)
        self.env_path = Path(env_path).expanduser()
        self.requested_port = port
        self.port = port
        self.port_fallback: bool = False
        self.dashboard_provider = dashboard_provider
        self.action_handler = action_handler
        default_ui = Path(__file__).resolve().parent.parent / "ui" / "dist" / "dashboard.html"
        self._explicit_ui_html = ui_html_path is not None
        self.ui_html_path = Path(ui_html_path).expanduser() if ui_html_path is not None else default_ui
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
            "requested_port": self.requested_port,
            "port_fallback": self.port_fallback,
            "token": self.token,
            "running": self.running or self.running_externally,
        }

    def _verify_token(self, candidate: str) -> bool:
        return bool(candidate) and hmac.compare_digest(candidate, self.token)

    def _load_ui_html(self) -> str:
        if self._explicit_ui_html and self.ui_html_path.exists():
            return self.ui_html_path.read_text(encoding="utf-8")
        env_override = os.environ.get("OCTOPUS_APP_HTML")
        if env_override and Path(env_override).exists():
            return Path(env_override).read_text(encoding="utf-8")
        if self.ui_html_path.exists():
            return self.ui_html_path.read_text(encoding="utf-8")
        return (
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            "<title>Octopus Compute Dashboard</title></head>"
            "<body><h3>Octopus UI bundle missing. Run npm run build in ui/.</h3></body></html>"
        )

    def _build_dashboard_snapshot(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.dashboard_provider is not None:
            snap = dict(self.dashboard_provider())
        else:
            nodes = self.registry.list_nodes()
            providers_list = self.provider_registry.list_providers()
            jobs_list = JobManager(self.data_dir).list_jobs()
            storage_list = StorageRegistry(self.data_dir).list_profiles()
            snap = {
                "nodes": [n.to_dict() for n in nodes],
                "providers": [p.to_dict() for p in providers_list],
                "telemetry": {},
                "jobs": [j.to_dict() for j in jobs_list],
                "cost": self.ledger.summarize(nodes=nodes, providers=providers_list),
                "catalog": GPU_PRICE_CATALOG,
                "storage_profiles": [p.to_dict() for p in storage_list],
                "tunnels": [],
                "slurm_jobs": [],
                "idle_alerts": [],
                "bridge": {
                    "url": self.url,
                    "port": self.port,
                    "running": self.running or self.running_externally,
                },
            }
        if extra:
            snap.update(extra)
        return snap

    def _enroll_node_from_payload(self, payload: dict[str, Any]) -> tuple[ComputeNode, dict[str, Any] | None]:
        ssh_cmd = str(payload.get("ssh_command") or "").strip()
        host_in = str(payload.get("host") or "").strip()
        if not ssh_cmd and not host_in:
            raise ValueError("ssh_command or host is required")

        req_node_id = str(payload.get("node_id") or "").strip() or None
        raw_role_in = str(payload.get("role") or "").strip()
        role_in = "direct" if raw_role_in == "worker" else raw_role_in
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

        vis = str(payload.get("visibility") or "public").strip().lower()
        parsed.visibility = "private" if vis == "private" else "public"
        ws_id = str(payload.get("workspace_id") or "").strip()
        owner_ag = str(payload.get("owner_agent") or "").strip()
        if owner_ag:
            parsed.owner_agent = owner_ag
        if ws_id:
            parsed.workspace_id = ws_id
        elif parsed.visibility == "private":
            parsed.workspace_id = owner_ag or "private"
        else:
            parsed.workspace_id = "public"

        if not bool(payload.get("force", False)):
            try:
                existing_node = self.registry.get_node(parsed.node_id)
            except KeyError:
                existing_node = None
            if existing_node is not None:
                from octopus.workspace import WorkspaceContext, check_cooperative_action

                enroll_ctx = WorkspaceContext(
                    agent_id=owner_ag or "browser-companion",
                    workspace_mode=parsed.visibility,
                    workspace_id=parsed.workspace_id,
                )
                conflict = check_cooperative_action(
                    existing_node,
                    enroll_ctx,
                    action="enroll_overwrite_node",
                    target_id=parsed.node_id,
                    active_jobs=JobManager(self.data_dir).list_jobs(node_id=parsed.node_id),
                    force=False,
                )
                if conflict is not None:
                    raise PermissionError(conflict["message"])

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
        return saved, billing_session_dict

    def _execute_standalone_action(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        result_meta: dict[str, Any] = {}

        if tool in ("octopus_app_refresh", "octopus_dashboard"):
            result_meta = {"refreshed": True}
        elif tool in ("octopus_app_upsert_provider", "octopus_provider_upsert"):
            pid = str(args.get("provider_id") or "").strip()
            if not pid:
                raise ValueError("provider_id must not be empty")
            existing = self.provider_registry.get_provider(pid) if self.provider_registry.has_provider(pid) else None
            disp_name = str(args.get("display_name") or (existing.display_name if existing else pid)).strip() or pid
            category = str(args.get("category") or (existing.category if existing else "rental")).strip()
            default_mode = (
                "slurm_cluster"
                if category == "slurm"
                else ("direct_ssh" if category == "self_hosted" else "rental_password")
            )
            form_mode = str(args.get("form_mode") or (existing.form_mode if existing else default_mode)).strip()
            default_role = str(
                args.get("default_role")
                or (existing.default_role if existing else ("slurm_login" if category == "slurm" else "direct"))
            ).strip()
            default_auth = str(
                args.get("default_auth_type") or (existing.default_auth_type if existing else "key")
            ).strip()
            pw_env = args.get("default_password_env_var", existing.default_password_env_var if existing else None)
            id_file = args.get("default_identity_file", existing.default_identity_file if existing else None)
            if pw_env and default_auth == "key" and not id_file and "default_auth_type" not in args:
                default_auth = "password_env"

            raw_patterns = args.get("host_patterns")
            patterns = (
                [str(p).strip() for p in raw_patterns if str(p).strip()]
                if isinstance(raw_patterns, list)
                else (list(existing.host_patterns) if existing else [])
            )
            budget_raw = args.get(
                "provider_budget_limit",
                existing.provider_budget_limit if existing else None,
            )
            budget_limit = float(budget_raw) if budget_raw not in (None, "") else None

            prof = ProviderProfile(
                provider_id=pid,
                display_name=disp_name,
                builtin=pid in BUILTIN_PROVIDERS,
                category=category,
                form_mode=form_mode,
                host_patterns=patterns,
                default_role=default_role,
                default_user=str(args.get("default_user") or (existing.default_user if existing else "root")),
                default_port=int(args.get("default_port") or (existing.default_port if existing else 22)),
                default_auth_type=default_auth,
                default_identity_file=id_file,
                default_password_env_var=pw_env,
                default_proxy_jump=args.get(
                    "default_proxy_jump",
                    existing.default_proxy_jump if existing else None,
                ),
                extra_ssh_opts=list(existing.extra_ssh_opts) if existing else [],
                default_workdir=str(
                    args.get("default_workdir") or (existing.default_workdir if existing else "~/workspace")
                ),
                shared_fs_dir=args.get("shared_fs_dir", existing.shared_fs_dir if existing else None),
                default_setup_commands=list(existing.default_setup_commands) if existing else [],
                default_slurm_partition=str(
                    args.get("default_slurm_partition", existing.default_slurm_partition if existing else "")
                ),
                default_slurm_account=str(
                    args.get("default_slurm_account", existing.default_slurm_account if existing else "")
                ),
                default_slurm_qos=str(
                    args.get("default_slurm_qos", existing.default_slurm_qos if existing else "")
                ),
                default_tags=list(existing.default_tags) if existing else [],
                default_currency=str(
                    args.get("default_currency") or (existing.default_currency if existing else "CNY")
                ).strip().upper(),
                default_billing_mode=str(
                    args.get("default_billing_mode") or (existing.default_billing_mode if existing else "per_gpu")
                ),
                default_hourly_rate=float(
                    args.get(
                        "default_hourly_rate",
                        existing.default_hourly_rate if existing else 0.0,
                    )
                    or 0.0
                ),
                default_stopped_storage_hourly_rate=float(
                    args.get(
                        "default_stopped_storage_hourly_rate",
                        existing.default_stopped_storage_hourly_rate if existing else 0.0,
                    )
                    or 0.0
                ),
                provider_budget_limit=budget_limit,
                default_idle_gpu_util_threshold=float(
                    args.get(
                        "default_idle_gpu_util_threshold",
                        existing.default_idle_gpu_util_threshold if existing else 5.0,
                    )
                ),
                default_idle_timeout_minutes=int(
                    args.get(
                        "default_idle_timeout_minutes",
                        existing.default_idle_timeout_minutes if existing else 15,
                    )
                ),
                default_auto_shutdown_on_idle=bool(
                    args.get(
                        "default_auto_shutdown_on_idle",
                        existing.default_auto_shutdown_on_idle if existing else False,
                    )
                ),
                default_shutdown_command=str(
                    args.get(
                        "default_shutdown_command",
                        existing.default_shutdown_command
                        if existing
                        else ("shutdown -h now" if pid == "autodl" else "sudo -n shutdown -h now || shutdown -h now"),
                    )
                ),
                description=str(args.get("description", existing.description if existing else "")),
            )
            saved = self.provider_registry.upsert_provider(prof)
            updated_nodes = (
                self.provider_registry.propagate_to_nodes(saved.provider_id, self.registry)
                if args.get("apply_to_existing_nodes")
                else []
            )
            result_meta = {"provider": saved.to_dict(), "updated_nodes_count": len(updated_nodes)}
        elif tool in ("octopus_app_delete_provider", "octopus_app_remove_provider", "octopus_provider_remove"):
            pid = str(args.get("provider_id") or "").strip()
            if not pid:
                raise ValueError("provider_id is required")
            removed = self.provider_registry.remove_provider(pid)
            result_meta = {"provider_id": pid, "removed": removed}
        elif tool in ("octopus_app_apply_provider", "octopus_provider_apply"):
            pid = str(args.get("provider_id") or "").strip()
            updated = self.provider_registry.propagate_to_nodes(
                provider_id=pid,
                node_registry=self.registry,
                overwrite_cost=bool(args.get("overwrite_cost", True)),
                overwrite_lifecycle=bool(args.get("overwrite_lifecycle", True)),
                overwrite_connection=bool(args.get("overwrite_connection", False)),
                overwrite_workdir=bool(args.get("overwrite_workdir", False)),
            )
            result_meta = {"provider_id": pid, "updated_count": len(updated)}
        elif tool in ("octopus_app_remove_node", "octopus_remove_node"):
            nid = str(args.get("node_id") or "").strip()
            if not nid:
                raise ValueError("node_id is required")
            removed = self.registry.remove_node(nid)
            result_meta = {"node_id": nid, "removed": removed}
        elif tool in ("octopus_app_add_node", "octopus_add_node"):
            saved_node, billing = self._enroll_node_from_payload(args)
            result_meta = {"node": saved_node.to_dict(), "billing_session": billing}
        elif tool == "octopus_app_toggle_billing":
            nid = str(args.get("node_id") or "").strip()
            if bool(args.get("active")):
                node = self.registry.get_node(nid)
                sess = self.ledger.start_session(node)
                result_meta = {"session": sess.to_dict()}
            else:
                closed = self.ledger.stop_session(node_id=nid)
                result_meta = {"stopped_count": len(closed)}
        elif tool in ("octopus_app_export_cost", "octopus_cost_export"):
            fmt = str(args.get("fmt") or "csv")
            report = self.ledger.export_report(fmt=fmt)
            extra["report"] = report
            result_meta = {"fmt": fmt, "report": report}
        elif tool in ("octopus_app_add_storage", "octopus_storage_add"):
            prof_s = StorageProfile(
                profile_id=str(args.get("profile_id") or "").strip(),
                kind=str(args.get("kind") or "webdav").strip(),
                endpoint_url=str(args.get("endpoint_url") or ""),
                username=str(args.get("username") or ""),
                password_env_var=args.get("password_env_var"),
                rclone_remote=str(args.get("rclone_remote") or ""),
                base_path=str(args.get("base_path") or "/"),
                notes=str(args.get("notes") or ""),
            )
            saved_s = StorageRegistry(self.data_dir).upsert_profile(prof_s)
            result_meta = {"profile": saved_s.to_dict()}
        elif tool in ("octopus_app_set_workspace", "octopus_workspace_context"):
            from octopus.workspace import WorkspaceContext, generate_mcp_client_configs

            ws_ctx = WorkspaceContext(
                agent_id=str(args.get("agent_id") or "default").strip() or "default",
                workspace_mode=str(args.get("workspace_mode") or args.get("mode") or "public"),
                workspace_id=str(args.get("workspace_id") or "").strip() or None,
                include_public=args.get("include_public"),
                include_foreign=args.get("include_foreign"),
            )
            extra["workspace"] = ws_ctx.to_dict()
            extra["mcp_configs"] = generate_mcp_client_configs(ws_ctx, data_dir=self.data_dir)
            result_meta = {"workspace": ws_ctx.to_dict()}
        else:
            raise ValueError(f"Unsupported standalone action: {tool}")

        state = self._build_dashboard_snapshot(extra or None)
        return {
            "ok": True,
            "tool": tool,
            "result": result_meta,
            "state": state,
            "structuredContent": state,
        }

    def _dispatch_action(self, tool: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if not tool:
            return 400, {"ok": False, "error": "tool is required"}

        try:
            if self.action_handler is None:
                return 200, self._execute_standalone_action(tool, args)

            raw_res = self.action_handler(tool, args)
            if inspect.isawaitable(raw_res):
                raw_res = _run_awaitable_sync(raw_res)

            if isinstance(raw_res, dict):
                resp: dict[str, Any] = {"ok": bool(raw_res.get("ok", True)), "tool": tool, **raw_res}
                if "state" not in resp:
                    if isinstance(resp.get("structuredContent"), dict):
                        resp["state"] = resp["structuredContent"]
                    elif self.dashboard_provider is not None:
                        resp["state"] = self._build_dashboard_snapshot()
                if "structuredContent" not in resp and isinstance(resp.get("state"), dict):
                    resp["structuredContent"] = resp["state"]
                return 200, resp

            if hasattr(raw_res, "structuredContent"):
                structured = getattr(raw_res, "structuredContent", None)
                is_err = bool(getattr(raw_res, "isError", False))
                content_blocks = getattr(raw_res, "content", None) or []
                msg_parts = [str(getattr(b, "text", "")) for b in content_blocks if getattr(b, "text", None)]
                state_snap = structured if isinstance(structured, dict) else self._build_dashboard_snapshot()
                return 200, {
                    "ok": not is_err,
                    "isError": is_err,
                    "tool": tool,
                    "message": "\n".join(msg_parts),
                    "state": state_snap,
                    "structuredContent": state_snap,
                }

            if isinstance(raw_res, tuple) and len(raw_res) == 2 and isinstance(raw_res[1], dict):
                content_blocks, structured = raw_res
                msg_parts = [
                    str(getattr(b, "text", ""))
                    for b in (content_blocks or [])
                    if getattr(b, "text", None)
                ]
                return 200, {
                    "ok": True,
                    "tool": tool,
                    "message": "\n".join(msg_parts),
                    "state": structured,
                    "structuredContent": structured,
                }

            state_snap = self._build_dashboard_snapshot()
            return 200, {
                "ok": True,
                "tool": tool,
                "result": raw_res,
                "state": state_snap,
                "structuredContent": state_snap,
            }
        except Exception as exc:
            return 400, {"ok": False, "isError": True, "tool": tool, "error": str(exc)}

    def _route_request(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str],
        raw_body: str = "",
    ) -> tuple[int, dict[str, str], dict[str, Any] | None, str | None]:
        """Core security + HTTP router returning `(status, extra_headers, json_dict, html_str)`."""
        upper_method = method.upper()

        # 1. DNS-Rebinding Guard: validate Host header whenever present
        has_host, host_val = _lookup_header(headers, "host")
        if has_host and not _is_valid_host_header(host_val):
            return 403, {}, {"ok": False, "error": "Invalid Host header"}, None

        # 2. CSRF Guard: validate Origin header on mutating methods (and CORS preflight)
        has_origin, origin_val = _lookup_header(headers, "origin")
        if upper_method in _MUTATING_METHODS and has_origin and not _is_allowed_origin(origin_val):
            return 403, {}, {"ok": False, "error": "Forbidden cross-origin request"}, None

        if upper_method == "OPTIONS":
            if has_origin and not _is_allowed_origin(origin_val):
                return 403, {}, {"ok": False, "error": "Forbidden cross-origin request"}, None
            return 200, {}, {"ok": True}, None

        parsed_url = urllib.parse.urlsplit(path)
        route_path = parsed_url.path or "/"
        query_params = urllib.parse.parse_qs(parsed_url.query, keep_blank_values=False)

        # 3. Standalone Web-UI HTML entrypoints (`GET /` and `GET /dashboard`)
        if upper_method == "GET" and route_path in ("/", "/dashboard"):
            query_tok = (query_params.get("token") or [""])[0].strip()
            if query_tok and self._verify_token(query_tok):
                return (
                    200,
                    {
                        "Set-Cookie": _format_session_cookie(self.token),
                        "Cache-Control": "no-store",
                        "Referrer-Policy": "no-referrer",
                    },
                    None,
                    self._load_ui_html(),
                )

            hdr_or_cookie_tok = _extract_auth_token(headers, None)
            if self._verify_token(hdr_or_cookie_tok) and not query_tok:
                return (
                    200,
                    {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
                    None,
                    self._load_ui_html(),
                )

            return (
                200,
                {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
                None,
                _LOGIN_PAGE_HTML,
            )

        # 4. Local Session Bootstrap (`POST /api/v1/auth/session`)
        if upper_method == "POST" and route_path == "/api/v1/auth/session":
            if has_origin and not _is_same_server_origin(origin_val, self.port):
                return 403, {}, {"ok": False, "error": "Session cookie bootstrap requires same-port origin"}, None
            if len(raw_body.encode("utf-8")) > 1024 * 256:
                return 400, {}, {"ok": False, "error": "Payload too large"}, None
            try:
                auth_payload = json.loads(raw_body) if raw_body.strip() else {}
            except Exception as exc:
                return 400, {}, {"ok": False, "error": f"Invalid JSON: {exc}"}, None
            submitted_tok = str(auth_payload.get("token") or "").strip()
            if not self._verify_token(submitted_tok):
                return 401, {}, {"ok": False, "error": "Invalid pairing token"}, None
            return (
                200,
                {
                    "Set-Cookie": _format_session_cookie(self.token),
                    "Cache-Control": "no-store",
                },
                {"ok": True},
                None,
            )

        # 5. Authenticated API Endpoints (`X-Octopus-Token` header OR same-port `octopus_session` cookie)
        has_hdr_tok, hdr_tok = _lookup_header(headers, "x-octopus-token")
        if has_hdr_tok and hdr_tok:
            provided = hdr_tok
        else:
            # Ambient browser cookies are NOT port-isolated (RFC 6265): reject cross-port cookie riding!
            if has_origin and not _is_same_server_origin(origin_val, self.port):
                return (
                    401,
                    {},
                    {"ok": False, "error": "Cross-port origin requires explicit X-Octopus-Token"},
                    None,
                )
            provided = _extract_auth_token(headers, None)
        if not self._verify_token(provided):
            return 401, {}, {"ok": False, "error": "Invalid or missing X-Octopus-Token"}, None

        if upper_method == "GET":
            if route_path == "/api/v1/status" or route_path.startswith("/api/v1/status"):
                nodes = self.registry.list_nodes()
                providers_list = self.provider_registry.list_providers()
                cost_sum = self.ledger.summarize(nodes=nodes, providers=providers_list)
                totals = cost_sum.get("totals_by_currency", {})
                active_sessions = [s.to_dict() for s in self.ledger.list_sessions(active_only=True)]
                burn_by_cur = {
                    cur: float(vals.get("current_burn_rate_per_hour", 0.0))
                    for cur, vals in totals.items()
                }
                return (
                    200,
                    {},
                    {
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
                    },
                    None,
                )

            if route_path == "/api/v1/dashboard":
                return 200, {}, {"ok": True, "state": self._build_dashboard_snapshot()}, None

            return 404, {}, {"ok": False, "error": f"Unknown endpoint: {path}"}, None

        if upper_method != "POST":
            return 405, {}, {"ok": False, "error": f"Method not allowed: {upper_method}"}, None

        if len(raw_body.encode("utf-8")) > 1024 * 256:
            return 400, {}, {"ok": False, "error": "Payload too large"}, None

        try:
            payload = json.loads(raw_body) if raw_body.strip() else {}
        except Exception as exc:
            return 400, {}, {"ok": False, "error": f"Invalid JSON: {exc}"}, None

        if route_path == "/api/v1/action":
            tool_name = str(payload.get("tool") or payload.get("name") or "").strip()
            raw_args = payload.get("args")
            if not isinstance(raw_args, dict):
                raw_args = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
            status_code, action_resp = self._dispatch_action(tool_name, raw_args)
            return status_code, {}, action_resp, None

        if route_path == "/api/v1/nodes/parse":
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
                return (
                    200,
                    {},
                    {
                        "ok": True,
                        "suggested_node": node.to_dict(),
                        "rate_suggestion": rate_suggestion,
                    },
                    None,
                )
            except Exception as exc:
                return 400, {}, {"ok": False, "error": str(exc)}, None

        if route_path == "/api/v1/nodes/enroll":
            try:
                if not str(payload.get("ssh_command") or "").strip() and not str(payload.get("host") or "").strip():
                    raise ValueError("ssh_command is required")
                saved, billing_session_dict = self._enroll_node_from_payload(payload)
                return (
                    200,
                    {},
                    {
                        "ok": True,
                        "node": saved.to_dict(),
                        "billing_session": billing_session_dict,
                    },
                    None,
                )
            except Exception as exc:
                return 400, {}, {"ok": False, "error": str(exc)}, None

        if route_path == "/api/v1/nodes/stop-billing":
            node_id = str(payload.get("node_id") or "").strip()
            if not node_id:
                return 400, {}, {"ok": False, "error": "node_id is required"}
            closed = self.ledger.stop_session(node_id=node_id)
            return (
                200,
                {},
                {
                    "ok": True,
                    "node_id": node_id,
                    "stopped_count": len(closed),
                },
                None,
            )

        return 404, {}, {"ok": False, "error": f"Unknown endpoint: {path}"}, None

    def handle_api_request(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        raw_body: str = "",
    ) -> tuple[int, dict[str, Any]]:
        """Pure JSON protocol router shared by HTTP server and unit tests."""
        status, _extra_headers, json_body, html_body = self._route_request(method, path, headers, raw_body)
        if json_body is not None:
            return status, json_body
        return status, {"ok": status == 200, "html": html_body or ""}

    def handle_http_request(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str],
        raw_body: str = "",
    ) -> tuple[int, dict[str, str], bytes]:
        """Full HTTP protocol router returning `(status, response_headers, body_bytes)`."""
        status, extra_headers, json_body, html_body = self._route_request(method, path, headers, raw_body)
        resp_headers: dict[str, str] = {}

        has_origin, origin_val = _lookup_header(headers, "origin")
        if has_origin and _is_allowed_origin(origin_val):
            resp_headers["Access-Control-Allow-Origin"] = origin_val
            resp_headers["Vary"] = "Origin"
            if _is_same_server_origin(origin_val, self.port):
                resp_headers["Access-Control-Allow-Credentials"] = "true"
            resp_headers["Access-Control-Allow-Headers"] = "Content-Type, X-Octopus-Token"
            resp_headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        elif not has_origin:
            resp_headers["Access-Control-Allow-Headers"] = "Content-Type, X-Octopus-Token"
            resp_headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"

        resp_headers.update(extra_headers)

        if html_body is not None:
            raw_bytes = html_body.encode("utf-8")
            resp_headers["Content-Type"] = "text/html; charset=utf-8"
        else:
            raw_bytes = json.dumps(json_body or {"ok": False}, ensure_ascii=False).encode("utf-8")
            resp_headers["Content-Type"] = "application/json; charset=utf-8"

        resp_headers["Content-Length"] = str(len(raw_bytes))
        return status, resp_headers, raw_bytes

    def start_in_thread(self) -> bool:
        if self.running:
            return True

        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _dispatch(self, method: str) -> None:
                max_body_bytes = 256 * 1024
                raw_len = self.headers.get("Content-Length")
                length = 0
                if raw_len is not None and str(raw_len).strip() != "":
                    try:
                        length = int(str(raw_len).strip())
                    except ValueError:
                        err_b = b'{"ok": false, "error": "Invalid Content-Length"}'
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(err_b)
                        self.close_connection = True
                        return
                    if length < 0 or length > max_body_bytes:
                        err_b = b'{"ok": false, "error": "Payload too large"}'
                        self.send_response(413)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(err_b)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(err_b)
                        self.close_connection = True
                        return

                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else ""
                hdrs = {k: v for k, v in self.headers.items()}
                status, resp_headers, raw_bytes = bridge.handle_http_request(method, self.path, hdrs, raw)
                self.send_response(status)
                for hk, hv in resp_headers.items():
                    self.send_header(hk, hv)
                self.end_headers()
                self.wfile.write(raw_bytes)

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._dispatch("OPTIONS")

            def do_GET(self) -> None:  # noqa: N802
                self._dispatch("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._dispatch("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self._dispatch("PUT")

            def do_DELETE(self) -> None:  # noqa: N802
                self._dispatch("DELETE")

        port_fallback = False
        try:
            httpd = _LoopbackThreadingHTTPServer(("127.0.0.1", self.requested_port), Handler)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE and self.requested_port != 0:
                try:
                    httpd = _LoopbackThreadingHTTPServer(("127.0.0.1", 0), Handler)
                    port_fallback = True
                except OSError as fallback_exc:
                    if fallback_exc.errno in (errno.EADDRINUSE, errno.EPERM, errno.EACCES):
                        self.running_externally = True
                        return False
                    raise
            elif exc.errno in (errno.EADDRINUSE, errno.EPERM, errno.EACCES):
                self.running_externally = exc.errno == errno.EADDRINUSE
                return False
            else:
                raise

        self._httpd = httpd
        self.port = int(httpd.server_address[1])
        self.port_fallback = port_fallback
        self.running_externally = False
        self.running = True
        ready_evt = threading.Event()

        def _serve() -> None:
            ready_evt.set()
            httpd.serve_forever(poll_interval=0.1)

        self._thread = threading.Thread(target=_serve, name="octopus-bridge", daemon=True)
        self._thread.start()
        ready_evt.wait(timeout=2.0)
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
