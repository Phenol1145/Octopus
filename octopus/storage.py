"""Cloud storage registry and direct remote GPU <-> WebDAV / rclone data bridge."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import textwrap
import threading
from typing import Any

from octopus.filelock import interprocess_lock
from octopus.models import CommandResult, ComputeNode, StorageProfile

_RCLONE_INSTALL_HINT = (
    "Hint: rclone is not installed on the remote node. "
    "Install via: curl https://rclone.org/install.sh | sudo bash "
    "(or conda install -c conda-forge rclone)"
)


def _load_dotenv(env_path: str | Path) -> dict[str, str]:
    """Read KEY=VALUE pairs from a dotenv file without third-party dependencies."""
    path = Path(env_path).expanduser()
    if not path.is_file():
        return {}
    entries: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        entries[key] = val
    return entries


def _quote_remote_path(path: str) -> str:
    """Safely quote a POSIX path for remote execution while preserving leading ~/ expansion."""
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        rest = path[2:]
        return '"$HOME"' if not rest else f'"$HOME"/{shlex.quote(rest)}'
    return shlex.quote(path)


class StorageRegistry:
    """Thread-safe and cross-process-safe JSON persistence store (`storage.json`) for storage profiles."""

    def __init__(self, data_dir: str | Path) -> None:
        self._data_dir = Path(data_dir).expanduser()
        self._path = self._data_dir / "storage.json"
        self._lock_path = self._data_dir / ".storage.lock"
        self._lock = threading.RLock()
        self._data_dir.mkdir(parents=True, exist_ok=True)

    @property
    def storage_path(self) -> Path:
        return self._path

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    def _load_unlocked(self) -> dict[str, StorageProfile]:
        if not self._path.is_file():
            return {}
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            items = raw.get("profiles", [])
            if isinstance(items, dict):
                items = list(items.values())
        elif isinstance(raw, list):
            items = raw
        else:
            items = []
        profiles: dict[str, StorageProfile] = {}
        for item in items:
            if isinstance(item, dict):
                prof = StorageProfile.from_dict(item)
                profiles[prof.profile_id] = prof
        return profiles

    def _save_unlocked(self, profiles: dict[str, StorageProfile]) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"profiles": [p.to_dict() for p in profiles.values()]},
            indent=2,
            ensure_ascii=False,
        )
        fd, tmp_name = tempfile.mkstemp(prefix=".storage_", suffix=".json.tmp", dir=str(self._data_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self._path)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def upsert_profile(self, profile: StorageProfile) -> StorageProfile:
        if not profile.profile_id or not profile.profile_id.strip():
            raise ValueError("StorageProfile.profile_id must be non-empty")
        if profile.kind not in ("webdav", "rclone"):
            raise ValueError(f"Unsupported StorageProfile.kind: {profile.kind!r}")
        with self._lock, interprocess_lock(self._lock_path):
            profiles = self._load_unlocked()
            profiles[profile.profile_id] = profile
            self._save_unlocked(profiles)
        return profile

    def get_profile(self, profile_id: str) -> StorageProfile:
        with self._lock, interprocess_lock(self._lock_path):
            profiles = self._load_unlocked()
            if profile_id not in profiles:
                raise KeyError(f"Storage profile not found: {profile_id}")
            return profiles[profile_id]

    def list_profiles(self) -> list[StorageProfile]:
        with self._lock, interprocess_lock(self._lock_path):
            return list(self._load_unlocked().values())

    def remove_profile(self, profile_id: str) -> bool:
        with self._lock, interprocess_lock(self._lock_path):
            profiles = self._load_unlocked()
            if profile_id not in profiles:
                return False
            del profiles[profile_id]
            self._save_unlocked(profiles)
            return True


def build_webdav_worker_script() -> str:
    """Return a zero-dependency Python 3 stdlib WebDAV worker reading credentials from stdin JSON."""
    return textwrap.dedent(
        """\
        import base64
        import json
        import os
        from pathlib import Path
        import sys
        import urllib.error
        import urllib.parse
        import urllib.request
        import xml.etree.ElementTree as ET


        def _localname(tag: str) -> str:
            return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


        def _split_segments(raw: str) -> list[str]:
            return [seg for seg in (raw or "").split("/") if seg]


        def _build_url(endpoint_url: str, base_path: str, dav_path: str, trailing_slash: bool = False) -> str:
            sp = urllib.parse.urlsplit(endpoint_url)
            ep_segs = [urllib.parse.unquote(s) for s in _split_segments(sp.path)]
            all_segs = ep_segs + _split_segments(base_path) + _split_segments(dav_path)
            encoded = "/".join(urllib.parse.quote(s, safe="") for s in all_segs)
            full_path = "/" + encoded if encoded else "/"
            if (trailing_slash or (dav_path or "").endswith("/")) and full_path != "/":
                full_path += "/"
            return urllib.parse.urlunsplit((sp.scheme, sp.netloc, full_path, "", ""))


        def _auth_headers(username: str, password: str) -> dict[str, str]:
            headers: dict[str, str] = {"User-Agent": "Octopus-WebDAV/0.1"}
            if username or password:
                raw = f"{username}:{password}".encode("utf-8")
                headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
            return headers


        def _open_url(req: urllib.request.Request, timeout: float = 120):
            host = (urllib.parse.urlsplit(req.full_url).hostname or "").lower()
            if host in ("127.0.0.1", "localhost", "::1"):
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                return opener.open(req, timeout=timeout)
            return urllib.request.urlopen(req, timeout=timeout)


        def _propfind(endpoint_url: str, base_path: str, dav_path: str, auth: dict[str, str]) -> list[dict]:
            url = _build_url(endpoint_url, base_path, dav_path)
            body = b'<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:allprop/></d:propfind>'
            hdrs = dict(auth)
            hdrs["Depth"] = "1"
            hdrs["Content-Type"] = "application/xml; charset=utf-8"
            req = urllib.request.Request(url, data=body, headers=hdrs, method="PROPFIND")
            with _open_url(req, timeout=120) as resp:
                xml_bytes = resp.read()

            req_norm = urllib.parse.unquote(urllib.parse.urlsplit(url).path).rstrip("/")
            root = ET.fromstring(xml_bytes)
            items: list[dict] = []
            for resp_el in root.iter():
                if _localname(resp_el.tag) != "response":
                    continue
                href = ""
                is_dir = False
                size = 0
                modified = ""
                displayname = ""
                for child in resp_el:
                    cname = _localname(child.tag)
                    if cname == "href" and child.text:
                        href = child.text.strip()
                    elif cname == "propstat":
                        for pchild in child:
                            if _localname(pchild.tag) == "prop":
                                for prop_el in pchild:
                                    pname = _localname(prop_el.tag)
                                    if pname == "resourcetype":
                                        for rt in prop_el:
                                            if _localname(rt.tag) == "collection":
                                                is_dir = True
                                    elif pname == "getcontentlength" and prop_el.text:
                                        try:
                                            size = int(prop_el.text.strip())
                                        except ValueError:
                                            size = 0
                                    elif pname == "getlastmodified" and prop_el.text:
                                        modified = prop_el.text.strip()
                                    elif pname == "displayname" and prop_el.text:
                                        displayname = prop_el.text.strip()

                href_path = urllib.parse.unquote(urllib.parse.urlsplit(href).path)
                href_norm = href_path.rstrip("/")
                if is_dir and href_norm == req_norm:
                    continue
                name = href_norm.rsplit("/", 1)[-1] if href_norm else (displayname or "/")
                items.append(
                    {
                        "name": name,
                        "href": href,
                        "size": size,
                        "is_dir": is_dir,
                        "modified": modified,
                    }
                )
            return items


        def _mkdir_all(endpoint_url: str, base_path: str, dav_path: str, auth: dict[str, str]) -> int:
            sp = urllib.parse.urlsplit(endpoint_url)
            ep_segs = [urllib.parse.unquote(s) for s in _split_segments(sp.path)]
            base_segs = _split_segments(base_path)
            dav_segs = _split_segments(dav_path)
            target_segs = base_segs + dav_segs
            created = 0
            for idx in range(1, len(target_segs) + 1):
                cur_segs = ep_segs + target_segs[:idx]
                encoded = "/" + "/".join(urllib.parse.quote(s, safe="") for s in cur_segs) + "/"
                col_url = urllib.parse.urlunsplit((sp.scheme, sp.netloc, encoded, "", ""))
                req = urllib.request.Request(col_url, headers=dict(auth), method="MKCOL")
                try:
                    with _open_url(req, timeout=60) as resp:
                        if resp.status in (200, 201, 204):
                            created += 1
                except urllib.error.HTTPError as exc:
                    if exc.code in (301, 302, 405):
                        continue
                    if exc.code == 403 and idx <= len(base_segs):
                        continue
                    raise
            return created


        def _put_file(url: str, file_path: Path, auth: dict[str, str]) -> int:
            fsize = file_path.stat().st_size
            hdrs = dict(auth)
            hdrs["Content-Type"] = "application/octet-stream"
            hdrs["Content-Length"] = str(fsize)
            with file_path.open("rb") as fh:
                req = urllib.request.Request(url, data=fh, headers=hdrs, method="PUT")
                with _open_url(req, timeout=1800) as resp:
                    _ = resp.read()
            return fsize


        def _get_file(url: str, dest_path: Path, auth: dict[str, str]) -> int:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(url, headers=dict(auth), method="GET")
            total = 0
            with _open_url(req, timeout=1800) as resp, dest_path.open("wb") as out_fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out_fh.write(chunk)
                    total += len(chunk)
            return total


        def _download_dir_recursive(
            endpoint_url: str,
            base_path: str,
            dav_dir: str,
            local_dir: Path,
            auth: dict[str, str],
        ) -> int:
            local_dir.mkdir(parents=True, exist_ok=True)
            total = 0
            entries = _propfind(endpoint_url, base_path, dav_dir, auth)
            clean_prefix = "/" + "/".join(_split_segments(dav_dir)) if _split_segments(dav_dir) else ""
            for entry in entries:
                name = entry["name"]
                if not name or name in (".", ".."):
                    continue
                child_dav = f"{clean_prefix}/{name}"
                if entry["is_dir"]:
                    total += _download_dir_recursive(
                        endpoint_url,
                        base_path,
                        child_dav + "/",
                        local_dir / name,
                        auth,
                    )
                else:
                    file_url = _build_url(endpoint_url, base_path, child_dav)
                    total += _get_file(file_url, local_dir / name, auth)
            return total


        def main() -> None:
            payload = json.loads(sys.stdin.read())
            action = payload["action"]
            endpoint_url = payload["endpoint_url"]
            base_path = payload.get("base_path", "/")
            dav_path = payload.get("dav_path", "/")
            local_raw = payload.get("local_path", "")
            username = payload.get("username", "")
            password = payload.get("password", "")
            auth = _auth_headers(username, password)

            try:
                if action == "list":
                    items = _propfind(endpoint_url, base_path, dav_path, auth)
                    print(json.dumps({"ok": True, "items": items}))
                elif action == "mkdir":
                    created = _mkdir_all(endpoint_url, base_path, dav_path, auth)
                    print(json.dumps({"ok": True, "dav_path": dav_path, "created": created}))
                elif action == "upload":
                    src = Path(local_raw).expanduser()
                    if not src.exists():
                        print(json.dumps({"ok": False, "error": f"Local path does not exist: {src}"}))
                        sys.exit(1)
                    if src.is_file():
                        if (dav_path or "").endswith("/"):
                            remote_file_dav = dav_path.rstrip("/") + "/" + src.name
                        else:
                            remote_file_dav = dav_path
                        parent_segs = _split_segments(remote_file_dav)[:-1]
                        if parent_segs or _split_segments(base_path):
                            _mkdir_all(endpoint_url, base_path, "/".join(parent_segs), auth)
                        target_url = _build_url(endpoint_url, base_path, remote_file_dav)
                        sent = _put_file(target_url, src, auth)
                        print(json.dumps({"ok": True, "bytes": sent, "files": 1}))
                    else:
                        root_dav = "/" + "/".join(_split_segments(dav_path)) if _split_segments(dav_path) else "/"
                        _mkdir_all(endpoint_url, base_path, root_dav, auth)
                        total_bytes = 0
                        file_count = 0
                        for dirpath, dirnames, filenames in os.walk(src):
                            dirnames.sort()
                            filenames.sort()
                            rel_dir = Path(dirpath).relative_to(src)
                            rel_parts = [] if str(rel_dir) == "." else list(rel_dir.parts)
                            cur_dav = "/".join(_split_segments(root_dav) + rel_parts)
                            if rel_parts:
                                _mkdir_all(endpoint_url, base_path, cur_dav, auth)
                            for fname in filenames:
                                fpath = Path(dirpath) / fname
                                if not fpath.is_file():
                                    continue
                                file_dav = f"{cur_dav}/{fname}" if cur_dav else fname
                                file_url = _build_url(endpoint_url, base_path, file_dav)
                                total_bytes += _put_file(file_url, fpath, auth)
                                file_count += 1
                        print(json.dumps({"ok": True, "bytes": total_bytes, "files": file_count}))
                elif action == "download":
                    dst = Path(local_raw).expanduser()
                    if (dav_path or "").endswith("/"):
                        received = _download_dir_recursive(endpoint_url, base_path, dav_path, dst, auth)
                        print(json.dumps({"ok": True, "bytes": received, "local_path": str(dst)}))
                    else:
                        if local_raw.endswith("/") or dst.is_dir():
                            remote_name = (_split_segments(dav_path) or ["download.bin"])[-1]
                            target_file = dst / remote_name
                        else:
                            target_file = dst
                        file_url = _build_url(endpoint_url, base_path, dav_path)
                        received = _get_file(file_url, target_file, auth)
                        print(json.dumps({"ok": True, "bytes": received, "local_path": str(target_file)}))
                else:
                    print(json.dumps({"ok": False, "error": f"Unknown action: {action}"}))
                    sys.exit(1)
            except urllib.error.HTTPError as exc:
                print(json.dumps({"ok": False, "status": exc.code, "error": f"HTTP {exc.code}: {exc.reason}"}))
                sys.exit(1)
            except Exception as exc:
                msg = str(exc)
                if password:
                    msg = msg.replace(password, "***")
                print(json.dumps({"ok": False, "error": msg}))
                sys.exit(1)


        if __name__ == "__main__":
            main()
        """
    )


def _normalize_rclone_remote_spec(profile: StorageProfile, cloud_path: str) -> str:
    raw_remote = (profile.rclone_remote or "").strip()
    if not raw_remote:
        raise ValueError(f"StorageProfile {profile.profile_id!r} has empty rclone_remote")
    if ":" not in raw_remote:
        remote_prefix = f"{raw_remote}:"
        remote_sub = ""
    else:
        r_name, r_sub = raw_remote.split(":", 1)
        remote_prefix = f"{r_name}:"
        remote_sub = r_sub.strip("/")

    parts = [
        p
        for p in (
            remote_sub,
            (profile.base_path or "").strip("/"),
            (cloud_path or "").strip("/"),
        )
        if p
    ]
    joined = "/".join(parts)
    if (cloud_path or "").endswith("/") and joined:
        joined += "/"
    return f"{remote_prefix}{joined}"


def build_rclone_command(
    profile: StorageProfile,
    action: str,
    cloud_path: str,
    node_path: str = "",
    transfers: int = 8,
    extra_flags: list[str] | None = None,
) -> str:
    """Build a shell-safe `rclone` command string for cloud drive listing, mkdir, copy, or sync."""
    valid_actions = (
        "list",
        "copy_to_cloud",
        "copy_from_cloud",
        "sync_to_cloud",
        "sync_from_cloud",
        "mkdir",
    )
    if action not in valid_actions:
        raise ValueError(f"Unsupported rclone action {action!r}; expected one of {valid_actions}")

    remote_spec = _normalize_rclone_remote_spec(profile, cloud_path)
    q_remote = shlex.quote(remote_spec)
    quoted_extra = [shlex.quote(flag) for flag in (extra_flags or [])]

    if action == "list":
        parts = ["rclone", "lsjson", q_remote, *quoted_extra]
        return " ".join(parts)

    if action == "mkdir":
        parts = ["rclone", "mkdir", q_remote, *quoted_extra]
        return " ".join(parts)

    if not node_path or not node_path.strip():
        raise ValueError(f"node_path is required for rclone action {action!r}")

    q_node_path = _quote_remote_path(node_path)
    tf_flag = shlex.quote(f"--transfers={int(transfers)}")

    if action == "copy_to_cloud":
        parts = ["rclone", "copy", tf_flag, q_node_path, q_remote, *quoted_extra]
    elif action == "copy_from_cloud":
        parts = ["rclone", "copy", tf_flag, q_remote, q_node_path, *quoted_extra]
    elif action == "sync_to_cloud":
        parts = ["rclone", "sync", tf_flag, q_node_path, q_remote, *quoted_extra]
    else:  # sync_from_cloud
        parts = ["rclone", "sync", tf_flag, q_remote, q_node_path, *quoted_extra]

    return " ".join(parts)


class CloudStorageBridge:
    """Executes zero-leakage WebDAV and rclone transfers directly on remote GPU nodes or locally."""

    def __init__(self, registry: StorageRegistry, env_path: str | Path = "~/.env") -> None:
        self.registry = registry
        self.env_path = Path(env_path).expanduser()

    def _resolve_secret(self, env_var: str | None) -> str:
        if not env_var:
            return ""
        dotenv_map = _load_dotenv(self.env_path)
        if env_var in dotenv_map and dotenv_map[env_var] != "":
            return dotenv_map[env_var]
        env_val = os.environ.get(env_var, "")
        if env_val != "":
            return env_val
        raise RuntimeError(
            f"Secret environment variable {env_var!r} not found in {self.env_path} or os.environ"
        )

    async def webdav_list(
        self,
        profile_id: str,
        dav_path: str = "/",
        node: ComputeNode | None = None,
        runner: Any = None,
    ) -> list[dict[str, Any]]:
        profile = self.registry.get_profile(profile_id)
        if profile.kind != "webdav":
            raise ValueError(f"Profile {profile_id!r} has kind={profile.kind!r}, expected 'webdav'")

        password = self._resolve_secret(profile.password_env_var)
        worker = build_webdav_worker_script()
        payload_json = json.dumps(
            {
                "action": "list",
                "endpoint_url": profile.endpoint_url,
                "base_path": profile.base_path,
                "dav_path": dav_path,
                "local_path": "",
                "username": profile.username,
                "password": password,
            }
        )

        if node is not None and runner is not None:
            res = await runner.run(node, f"python3 -c {shlex.quote(worker)}", stdin_data=payload_json)
            raw_out = res.stdout.strip()
            raw_err = res.stderr.strip()
            exit_code = res.exit_code
        else:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                worker,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_b, err_b = await proc.communicate(payload_json.encode("utf-8"))
            raw_out = out_b.decode("utf-8", errors="replace").strip()
            raw_err = err_b.decode("utf-8", errors="replace").strip()
            exit_code = proc.returncode if proc.returncode is not None else 1

        try:
            parsed = json.loads(raw_out) if raw_out else {}
        except json.JSONDecodeError as exc:
            msg = raw_err or raw_out or str(exc)
            if password:
                msg = msg.replace(password, "***")
            raise RuntimeError(f"WebDAV list failed (exit {exit_code}): {msg}") from exc

        if exit_code != 0 or not parsed.get("ok"):
            err_msg = str(parsed.get("error") or raw_err or f"exit code {exit_code}")
            if password:
                err_msg = err_msg.replace(password, "***")
            raise RuntimeError(f"WebDAV list failed: {err_msg}")

        return list(parsed.get("items", []))

    async def webdav_transfer(
        self,
        profile_id: str,
        direction: str,
        node_path: str,
        dav_path: str,
        node: ComputeNode,
        runner: Any,
        timeout: float = 1800.0,
    ) -> dict[str, Any]:
        if direction not in ("upload", "download"):
            raise ValueError(f"direction must be 'upload' or 'download', got {direction!r}")

        profile = self.registry.get_profile(profile_id)
        if profile.kind != "webdav":
            raise ValueError(f"Profile {profile_id!r} has kind={profile.kind!r}, expected 'webdav'")

        password = self._resolve_secret(profile.password_env_var)
        worker = build_webdav_worker_script()
        payload_json = json.dumps(
            {
                "action": direction,
                "endpoint_url": profile.endpoint_url,
                "base_path": profile.base_path,
                "dav_path": dav_path,
                "local_path": node_path,
                "username": profile.username,
                "password": password,
            }
        )

        res = await runner.run(
            node,
            f"python3 -c {shlex.quote(worker)}",
            timeout=timeout,
            stdin_data=payload_json,
        )

        raw_out = res.stdout.strip()
        try:
            parsed: dict[str, Any] = json.loads(raw_out) if raw_out else {}
        except json.JSONDecodeError:
            err_msg = res.stderr.strip() or raw_out or "Invalid JSON from remote WebDAV worker"
            if password:
                err_msg = err_msg.replace(password, "***")
            return {
                "ok": False,
                "direction": direction,
                "profile_id": profile_id,
                "node_id": node.node_id,
                "exit_code": res.exit_code,
                "error": err_msg,
            }

        parsed.setdefault("ok", res.exit_code == 0)
        parsed["direction"] = direction
        parsed["profile_id"] = profile_id
        parsed["node_id"] = node.node_id
        parsed["exit_code"] = res.exit_code
        return parsed

    async def rclone_transfer(
        self,
        profile_id: str,
        direction: str,
        node_path: str,
        cloud_path: str,
        node: ComputeNode,
        runner: Any,
        mode: str = "copy",
        transfers: int = 8,
        timeout: float = 1800.0,
    ) -> CommandResult:
        if mode not in ("copy", "sync"):
            raise ValueError(f"mode must be 'copy' or 'sync', got {mode!r}")

        if direction in ("upload", "to_cloud"):
            action = f"{mode}_to_cloud"
        elif direction in ("download", "from_cloud"):
            action = f"{mode}_from_cloud"
        else:
            raise ValueError(f"direction must be 'upload' or 'download', got {direction!r}")

        profile = self.registry.get_profile(profile_id)
        if profile.kind != "rclone":
            raise ValueError(f"Profile {profile_id!r} has kind={profile.kind!r}, expected 'rclone'")

        rclone_cmd = build_rclone_command(
            profile=profile,
            action=action,
            cloud_path=cloud_path,
            node_path=node_path,
            transfers=transfers,
        )
        remote_script = (
            f"if ! command -v rclone >/dev/null 2>&1; then "
            f"echo {shlex.quote(_RCLONE_INSTALL_HINT)} >&2; exit 127; fi; "
            f"{rclone_cmd}"
        )

        res: CommandResult = await runner.run(node, remote_script, timeout=timeout)
        if res.exit_code == 127 and "install" not in res.stderr.lower():
            combined_err = f"{res.stderr.rstrip()}\n{_RCLONE_INSTALL_HINT}".strip()
            return CommandResult(
                node_id=res.node_id,
                command=res.command,
                exit_code=res.exit_code,
                stdout=res.stdout,
                stderr=combined_err,
                duration_sec=res.duration_sec,
                timed_out=res.timed_out,
            )
        return res
