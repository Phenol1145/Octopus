"""Extensible Provider catalog, host-pattern matching, template inheritance, and fleet propagation."""

from __future__ import annotations

from collections.abc import Iterable
import copy
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import threading
import urllib.parse

from octopus.filelock import interprocess_lock
from octopus.models import ComputeNode, ProviderProfile, compshare_instance_id, is_compshare_node
from octopus.registry import NodeRegistry

_SSH_OPTS_TAKING_ARG = frozenset(
    {"-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-L", "-m", "-O", "-Q", "-R", "-S", "-W", "-w"}
)

BUILTIN_PROVIDERS: dict[str, ProviderProfile] = {
    "autodl": ProviderProfile(
        provider_id="autodl",
        display_name="AutoDL",
        builtin=True,
        category="rental",
        form_mode="rental_password",
        host_patterns=["*.seetacloud.com", "*autodl*"],
        default_role="direct",
        default_user="root",
        default_port=22,
        default_auth_type="key",
        default_workdir="/root/autodl-tmp",
        shared_fs_dir="/root/autodl-fs",
        default_currency="CNY",
        default_billing_mode="per_gpu",
        default_hourly_rate=0.0,
        default_stopped_storage_hourly_rate=0.0,
        default_shutdown_command="shutdown -h now",
        description="AutoDL GPU rental containers (CNY, /root/autodl-tmp)",
    ),
    "featurize": ProviderProfile(
        provider_id="featurize",
        display_name="Featurize",
        builtin=True,
        category="rental",
        form_mode="rental_password",
        host_patterns=["*.featurize.cn", "*featurize*"],
        default_role="direct",
        default_user="featurize",
        default_port=22,
        default_auth_type="key",
        default_workdir="/home/featurize/work",
        default_currency="CNY",
        default_billing_mode="per_gpu",
        default_hourly_rate=0.0,
        default_shutdown_command="sudo -n shutdown -h now || shutdown -h now",
        description="Featurize GPU rental workspace (CNY)",
    ),
    "matpool": ProviderProfile(
        provider_id="matpool",
        display_name="MatPool",
        builtin=True,
        category="rental",
        form_mode="rental_password",
        host_patterns=["*.matpool.com", "*matpool*"],
        default_role="direct",
        default_user="root",
        default_port=22,
        default_auth_type="key",
        default_workdir="/mnt",
        default_currency="CNY",
        default_billing_mode="per_gpu",
        default_hourly_rate=0.0,
        default_shutdown_command="shutdown -h now",
        description="MatPool GPU rental containers (CNY, /mnt)",
    ),
    "runpod": ProviderProfile(
        provider_id="runpod",
        display_name="RunPod",
        builtin=True,
        category="rental",
        form_mode="rental_key",
        host_patterns=["*.runpod.io", "*runpod*"],
        default_role="direct",
        default_user="root",
        default_port=22,
        default_auth_type="key",
        default_workdir="/workspace",
        default_currency="USD",
        default_billing_mode="per_gpu",
        default_hourly_rate=0.0,
        default_shutdown_command="sudo -n shutdown -h now || shutdown -h now",
        description="RunPod GPU Pods (USD, /workspace)",
    ),
    "vastai": ProviderProfile(
        provider_id="vastai",
        display_name="Vast.ai",
        builtin=True,
        category="rental",
        form_mode="rental_key",
        host_patterns=["*.vast.ai", "*vast.ai*"],
        default_role="direct",
        default_user="root",
        default_port=22,
        default_auth_type="key",
        default_workdir="/workspace",
        default_currency="USD",
        default_billing_mode="per_gpu",
        default_hourly_rate=0.0,
        default_shutdown_command="sudo -n shutdown -h now || shutdown -h now",
        description="Vast.ai GPU instances (USD, /workspace)",
    ),
    "lambda": ProviderProfile(
        provider_id="lambda",
        display_name="Lambda Cloud",
        builtin=True,
        category="cloud",
        form_mode="rental_key",
        host_patterns=["*.lambdalabs.com", "*lambdalabs*"],
        default_role="direct",
        default_user="ubuntu",
        default_port=22,
        default_auth_type="key",
        default_workdir="~/workspace",
        default_currency="USD",
        default_billing_mode="per_gpu",
        default_hourly_rate=0.0,
        default_shutdown_command="sudo -n shutdown -h now || shutdown -h now",
        description="Lambda Cloud GPU VMs (USD)",
    ),
    "compshare": ProviderProfile(
        provider_id="compshare",
        display_name="CompShare · 优云智算",
        builtin=True,
        category="cloud",
        form_mode="direct_ssh",
        host_patterns=["cpod-*", "uhost-*"],
        default_role="direct",
        default_auth_type="compshare_cli",
        default_workdir="/workspace",
        default_currency="CNY",
        default_billing_mode="per_instance",
        default_shutdown_command="",
        description="Existing CompShare instance ID. Credentials are managed by compshare-cli.",
    ),
    "colab": ProviderProfile(
        provider_id="colab",
        display_name="Google Colab",
        builtin=True,
        category="cloud",
        form_mode="direct_ssh",
        host_patterns=["*.colab.local", "colab-*", "colab://*"],
        default_role="direct",
        default_user="root",
        default_port=22,
        default_auth_type="colab_cli",
        default_workdir="/content",
        default_currency="CU",
        default_billing_mode="per_instance",
        default_hourly_rate=4.82,
        default_shutdown_command="",
        description="Google Colab GPU/TPU runtimes managed via colab-cli (Compute Units CU, /content)",
    ),
    "slurm": ProviderProfile(
        provider_id="slurm",
        display_name="Slurm Cluster",
        builtin=True,
        category="slurm",
        form_mode="slurm_cluster",
        host_patterns=[],
        default_role="slurm_login",
        default_user="root",
        default_port=22,
        default_auth_type="key",
        default_workdir="~/workspace",
        default_currency="CNY",
        default_billing_mode="per_gpu",
        default_hourly_rate=0.0,
        default_shutdown_command="sudo -n shutdown -h now || shutdown -h now",
        description="University or lab Slurm login node",
    ),
    "custom": ProviderProfile(
        provider_id="custom",
        display_name="Custom SSH",
        builtin=True,
        category="self_hosted",
        form_mode="direct_ssh",
        host_patterns=[],
        default_role="direct",
        default_user="root",
        default_port=22,
        default_auth_type="key",
        default_workdir="~/workspace",
        default_currency="CNY",
        default_billing_mode="per_instance",
        default_hourly_rate=0.0,
        default_shutdown_command="sudo -n shutdown -h now || shutdown -h now",
        description="Self-hosted lab workstation or generic SSH server",
    ),
}


def inspect_ssh_command_explicit_fields(raw_cmd: str) -> set[str]:
    """Identify which connection fields (`user`, `port`, `identity_file`, `proxy_jump`, `extra_ssh_opts`) were explicitly set in `raw_cmd`."""
    explicit: set[str] = set()
    cleaned = (raw_cmd or "").strip()
    if not cleaned:
        return explicit

    try:
        tokens = shlex.split(cleaned)
    except ValueError:
        return explicit
    if not tokens:
        return explicit

    idx = 1 if Path(tokens[0]).name == "ssh" else 0
    dest_token: str | None = None

    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "-p" or (tok.startswith("-p") and len(tok) > 2):
            explicit.add("port")
            idx += 2 if tok == "-p" else 1
        elif tok == "-i" or (tok.startswith("-i") and len(tok) > 2):
            explicit.update({"identity_file", "auth_type"})
            idx += 2 if tok == "-i" else 1
        elif tok == "-J" or (tok.startswith("-J") and len(tok) > 2):
            explicit.add("proxy_jump")
            idx += 2 if tok == "-J" else 1
        elif tok == "-l" or (tok.startswith("-l") and len(tok) > 2):
            explicit.add("user")
            idx += 2 if tok == "-l" else 1
        elif tok == "-o" or (tok.startswith("-o") and len(tok) > 2):
            explicit.add("extra_ssh_opts")
            idx += 2 if tok == "-o" else 1
        elif tok in _SSH_OPTS_TAKING_ARG:
            idx += 2
        elif tok[:2] in _SSH_OPTS_TAKING_ARG and len(tok) > 2:
            idx += 1
        elif tok.startswith("-"):
            idx += 1
        else:
            if dest_token is None:
                dest_token = tok
            idx += 1

    if dest_token:
        if dest_token.startswith("ssh://"):
            parsed = urllib.parse.urlsplit(dest_token)
            if parsed.username:
                explicit.add("user")
            if parsed.port is not None:
                explicit.add("port")
        else:
            if "@" in dest_token:
                user_part, host_part = dest_token.rsplit("@", 1)
                if user_part:
                    explicit.add("user")
            else:
                host_part = dest_token

            if host_part.startswith("["):
                m = re.match(r"^\[([^\]]+)\](?::(\d+))?$", host_part)
                if m and m.group(2):
                    explicit.add("port")
            elif ":" in host_part and host_part.count(":") == 1:
                explicit.add("port")

    return explicit


def _host_matches_pattern(host: str, pattern: str) -> bool:
    pat = (pattern or "").strip()
    if not pat:
        return False
    return fnmatchcase(host, pat) or fnmatchcase(host.lower(), pat.lower())


class ProviderRegistry:
    """Thread-safe and cross-process-safe persistent store for ProviderProfiles (`providers.json`)."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.providers_path = self.data_dir / "providers.json"
        self.lock_path = self.data_dir / ".providers.lock"
        self._lock = threading.RLock()
        self._cache_sig: tuple[int, int, int] | None = (-1, -1, -1)
        self._cached_merged: dict[str, ProviderProfile] | None = None

    def _file_sig_unlocked(self) -> tuple[int, int, int] | None:
        try:
            st = self.providers_path.stat()
            return (st.st_ino, st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return None

    def _invalidate_cache_unlocked(self) -> None:
        self._cache_sig = (-1, -1, -1)
        self._cached_merged = None

    def _load_overrides_unlocked(self) -> dict[str, ProviderProfile]:
        if not self.providers_path.exists():
            return {}
        raw_text = self.providers_path.read_text(encoding="utf-8").strip()
        if not raw_text:
            return {}
        payload = json.loads(raw_text)
        if isinstance(payload, dict) and isinstance(payload.get("providers"), list):
            items = payload["providers"]
        elif isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            items = list(payload.values())
        else:
            items = []

        overrides: dict[str, ProviderProfile] = {}
        for item in items:
            if isinstance(item, dict) and item.get("provider_id"):
                prof = ProviderProfile.from_dict(item)
                prof.builtin = prof.provider_id in BUILTIN_PROVIDERS
                overrides[prof.provider_id] = prof
        return overrides

    def _save_overrides_unlocked(self, overrides: dict[str, ProviderProfile]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"providers": [p.to_dict() for p in overrides.values()]}
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=self.data_dir,
                prefix=".providers.",
                suffix=".tmp",
                encoding="utf-8",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                json.dump(payload, tmp_file, indent=2, ensure_ascii=False)
                tmp_file.write("\n")
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self.providers_path)
            self._invalidate_cache_unlocked()
        except Exception:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise

    def _merged_readonly_unlocked(self) -> dict[str, ProviderProfile]:
        sig = self._file_sig_unlocked()
        if self._cached_merged is not None and sig == self._cache_sig:
            return self._cached_merged
        merged: dict[str, ProviderProfile] = {
            pid: copy.deepcopy(prof) for pid, prof in BUILTIN_PROVIDERS.items()
        }
        if sig is not None:
            for pid, prof in self._load_overrides_unlocked().items():
                cloned = copy.deepcopy(prof)
                cloned.builtin = pid in BUILTIN_PROVIDERS
                merged[pid] = cloned
        self._cache_sig = sig
        self._cached_merged = merged
        return merged

    def _merged_unlocked(self) -> dict[str, ProviderProfile]:
        return {
            pid: copy.deepcopy(prof) for pid, prof in self._merged_readonly_unlocked().items()
        }

    def list_providers(self, category: str | None = None) -> list[ProviderProfile]:
        with self._lock:
            sig = self._file_sig_unlocked()
            if self._cached_merged is not None and sig == self._cache_sig:
                providers = [copy.deepcopy(p) for p in self._cached_merged.values()]
            else:
                with interprocess_lock(self.lock_path):
                    providers = list(self._merged_unlocked().values())
        if category:
            cat_norm = category.strip()
            return [p for p in providers if p.category == cat_norm]
        return providers

    def has_provider(self, provider_id: str) -> bool:
        pid = (provider_id or "").strip()
        if not pid:
            return False
        if pid in BUILTIN_PROVIDERS:
            return True
        with self._lock:
            sig = self._file_sig_unlocked()
            if self._cached_merged is not None and sig == self._cache_sig:
                return pid in self._cached_merged
            with interprocess_lock(self.lock_path):
                return pid in self._merged_readonly_unlocked()

    def get_provider(self, provider_id: str) -> ProviderProfile:
        pid = (provider_id or "").strip()
        with self._lock:
            sig = self._file_sig_unlocked()
            if self._cached_merged is not None and sig == self._cache_sig:
                if pid not in self._cached_merged:
                    raise KeyError(f"ProviderProfile not found: {provider_id}")
                return copy.deepcopy(self._cached_merged[pid])
            with interprocess_lock(self.lock_path):
                merged = self._merged_readonly_unlocked()
                if pid not in merged:
                    raise KeyError(f"ProviderProfile not found: {provider_id}")
                return copy.deepcopy(merged[pid])

    def upsert_provider(self, profile: ProviderProfile) -> ProviderProfile:
        pid = (profile.provider_id or "").strip()
        if not pid:
            raise ValueError("provider_id must not be empty")

        stored = copy.deepcopy(profile)
        stored.provider_id = pid
        stored.display_name = (stored.display_name or pid).strip()
        stored.builtin = pid in BUILTIN_PROVIDERS
        stored.default_currency = (stored.default_currency or "CNY").strip().upper()

        with self._lock, interprocess_lock(self.lock_path):
            overrides = self._load_overrides_unlocked()
            overrides[pid] = stored
            self._save_overrides_unlocked(overrides)
            return copy.deepcopy(stored)

    def remove_provider(self, provider_id: str) -> bool:
        """Delete a custom provider or reset an overridden built-in provider back to factory defaults."""
        pid = (provider_id or "").strip()
        if not pid:
            return False
        with self._lock, interprocess_lock(self.lock_path):
            overrides = self._load_overrides_unlocked()
            if pid in BUILTIN_PROVIDERS:
                if pid in overrides:
                    del overrides[pid]
                    self._save_overrides_unlocked(overrides)
                return True
            if pid not in overrides:
                return False
            del overrides[pid]
            self._save_overrides_unlocked(overrides)
            return True

    def match_provider_for_host(self, host: str, role: str = "direct") -> str:
        """Match `host` against custom providers first (precedence), then built-ins, with role-aware fallback."""
        h = (host or "").strip()
        if h:
            with self._lock:
                sig = self._file_sig_unlocked()
                if self._cached_merged is not None and sig == self._cache_sig:
                    all_providers = list(self._cached_merged.values())
                else:
                    with interprocess_lock(self.lock_path):
                        all_providers = list(self._merged_readonly_unlocked().values())
            custom_providers = [p for p in all_providers if not p.builtin]
            builtin_providers = [p for p in all_providers if p.builtin]

            for prof in custom_providers:
                for pat in prof.host_patterns:
                    if _host_matches_pattern(h, pat):
                        return prof.provider_id

            for prof in builtin_providers:
                for pat in prof.host_patterns:
                    if _host_matches_pattern(h, pat):
                        return prof.provider_id

        return "slurm" if role == "slurm_login" else "custom"

    def apply_provider_defaults(
        self,
        node: ComputeNode,
        explicit_fields: Iterable[str] | None = None,
        provider_id: str | None = None,
    ) -> ComputeNode:
        """Populate non-explicit fields on `node` from the resolved `ProviderProfile` template."""
        explicit = set(explicit_fields or ())

        if provider_id and provider_id.strip():
            resolved_pid = provider_id.strip()
        elif "provider" in explicit and node.provider:
            resolved_pid = node.provider.strip()
        elif node.provider and node.provider != "custom" and self.has_provider(node.provider):
            resolved_pid = node.provider
        else:
            eff_role = node.role if "role" in explicit else "direct"
            resolved_pid = self.match_provider_for_host(node.host, role=eff_role)

        prof = self.get_provider(resolved_pid)
        node.provider = prof.provider_id

        if "role" not in explicit:
            node.role = prof.default_role
        if "user" not in explicit:
            node.user = prof.default_user
        if "port" not in explicit:
            node.port = int(prof.default_port)
        if "auth_type" not in explicit:
            node.auth_type = prof.default_auth_type
        if "identity_file" not in explicit:
            node.identity_file = prof.default_identity_file
        if "password_env_var" not in explicit:
            node.password_env_var = prof.default_password_env_var
        if "proxy_jump" not in explicit:
            node.proxy_jump = prof.default_proxy_jump
        if "extra_ssh_opts" not in explicit:
            node.extra_ssh_opts = list(prof.extra_ssh_opts)
        if "workdir" not in explicit:
            node.workdir = prof.default_workdir
        if "tags" not in explicit:
            node.tags = list(prof.default_tags)

        if "cost_policy" not in explicit:
            if "hourly_rate" not in explicit:
                node.cost_policy.hourly_rate = float(prof.default_hourly_rate)
            if "currency" not in explicit:
                node.cost_policy.currency = (prof.default_currency or "CNY").strip().upper()
            if "billing_mode" not in explicit:
                node.cost_policy.billing_mode = prof.default_billing_mode
            if "stopped_storage_hourly_rate" not in explicit:
                node.cost_policy.stopped_storage_hourly_rate = float(
                    prof.default_stopped_storage_hourly_rate
                )

        if "lifecycle" not in explicit:
            if "idle_gpu_util_threshold" not in explicit:
                node.lifecycle.idle_gpu_util_threshold = float(prof.default_idle_gpu_util_threshold)
            if "idle_timeout_minutes" not in explicit:
                node.lifecycle.idle_timeout_minutes = int(prof.default_idle_timeout_minutes)
            if "auto_shutdown_on_idle" not in explicit:
                node.lifecycle.auto_shutdown_on_idle = bool(prof.default_auto_shutdown_on_idle)
            if "shutdown_command" not in explicit:
                node.lifecycle.shutdown_command = prof.default_shutdown_command

        if is_compshare_node(node):
            if node.ssh_config_alias is None:
                node.ssh_config_alias = node.host
            compshare_instance_id(node)
            if node.lifecycle.auto_shutdown_on_idle or node.lifecycle.shutdown_command or node.lifecycle.local_release_hook:
                raise ValueError("Generic shutdown hooks are disabled for CompShare")

        return node

    def propagate_to_nodes(
        self,
        provider_id: str,
        node_registry: NodeRegistry,
        overwrite_cost: bool = True,
        overwrite_lifecycle: bool = True,
        overwrite_connection: bool = False,
        overwrite_workdir: bool = False,
    ) -> list[ComputeNode]:
        """Batch-apply a `ProviderProfile` template onto existing nodes matching `node.provider == provider_id`."""
        prof = self.get_provider(provider_id)
        matching = node_registry.list_nodes(provider=prof.provider_id)
        updated: list[ComputeNode] = []

        for node in matching:
            if overwrite_cost:
                node.cost_policy.hourly_rate = float(prof.default_hourly_rate)
                node.cost_policy.currency = (prof.default_currency or "CNY").strip().upper()
                node.cost_policy.billing_mode = prof.default_billing_mode
                node.cost_policy.stopped_storage_hourly_rate = float(
                    prof.default_stopped_storage_hourly_rate
                )

            if overwrite_lifecycle:
                node.lifecycle.idle_gpu_util_threshold = float(prof.default_idle_gpu_util_threshold)
                node.lifecycle.idle_timeout_minutes = int(prof.default_idle_timeout_minutes)
                node.lifecycle.auto_shutdown_on_idle = bool(prof.default_auto_shutdown_on_idle)
                node.lifecycle.shutdown_command = prof.default_shutdown_command

            if overwrite_connection:
                node.role = prof.default_role
                node.user = prof.default_user
                node.port = int(prof.default_port)
                node.auth_type = prof.default_auth_type
                node.identity_file = prof.default_identity_file
                node.password_env_var = prof.default_password_env_var
                node.proxy_jump = prof.default_proxy_jump
                node.extra_ssh_opts = list(prof.extra_ssh_opts)

            if overwrite_workdir:
                node.workdir = prof.default_workdir

            for tag in prof.default_tags:
                if tag not in node.tags:
                    node.tags.append(tag)

            updated.append(node_registry.upsert_node(node))

        return updated
