"""Shared domain dataclasses for Octopus SSH Cloud Compute, Slurm, Storage & Cost Accounting."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
import time
from typing import Any


def _normalize_ownership_dict(valid: dict[str, Any]) -> dict[str, Any]:
    """Ensure legacy or null ownership fields fall back cleanly to v1.0 public defaults."""
    if "owner_agent" in valid and valid["owner_agent"] is None:
        valid["owner_agent"] = ""
    if "workspace_id" in valid and not valid["workspace_id"]:
        valid["workspace_id"] = "public"
    if "visibility" in valid and not valid["visibility"]:
        valid["visibility"] = "public"
    return valid


@dataclass
class CostPolicy:
    hourly_rate: float = 0.0
    currency: str = "CNY"
    billing_mode: str = "per_instance"  # "per_instance" | "per_gpu"
    stopped_storage_hourly_rate: float = 0.0
    gpu_count_override: int | None = None
    budget_limit: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> CostPolicy:
        if not data:
            return cls()
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class LifecyclePolicy:
    idle_gpu_util_threshold: float = 5.0
    idle_timeout_minutes: int = 15
    auto_shutdown_on_idle: bool = False
    shutdown_command: str = "sudo -n shutdown -h now || shutdown -h now"
    local_release_hook: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> LifecyclePolicy:
        if not data:
            return cls()
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class ProviderProfile:
    provider_id: str
    display_name: str
    builtin: bool = False
    category: str = "rental"  # "rental" | "slurm" | "self_hosted" | "cloud"
    form_mode: str = "rental_password"  # "rental_password" | "rental_key" | "slurm_cluster" | "direct_ssh"
    host_patterns: list[str] = field(default_factory=list)
    default_role: str = "direct"  # "direct" | "slurm_login"
    default_user: str = "root"
    default_port: int = 22
    default_auth_type: str = "key"  # "key" | "password_env" | "ssh_config" | "colab_cli" | "compshare_cli"
    default_identity_file: str | None = None
    default_password_env_var: str | None = None
    default_proxy_jump: str | None = None
    extra_ssh_opts: list[str] = field(default_factory=list)
    default_workdir: str = "~/workspace"
    shared_fs_dir: str | None = None
    default_setup_commands: list[str] = field(default_factory=list)
    default_slurm_partition: str = ""
    default_slurm_account: str = ""
    default_slurm_qos: str = ""
    default_tags: list[str] = field(default_factory=list)
    default_currency: str = "CNY"
    default_billing_mode: str = "per_gpu"  # "per_gpu" | "per_instance"
    default_hourly_rate: float = 0.0
    default_stopped_storage_hourly_rate: float = 0.0
    provider_budget_limit: float | None = None
    default_idle_gpu_util_threshold: float = 5.0
    default_idle_timeout_minutes: int = 15
    default_auto_shutdown_on_idle: bool = False
    default_shutdown_command: str = "sudo -n shutdown -h now || shutdown -h now"
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProviderProfile:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class ComputeNode:
    node_id: str
    host: str
    user: str = "root"
    port: int = 22
    auth_type: str = "key"  # "key" | "password_env" | "ssh_config" | "colab_cli" | "compshare_cli"
    identity_file: str | None = None
    password_env_var: str | None = None
    proxy_jump: str | None = None
    ssh_config_alias: str | None = None
    role: str = "direct"  # "direct" | "slurm_login"
    provider: str = "custom"  # Built-in or custom provider ID.
    workdir: str = "~/workspace"
    tags: list[str] = field(default_factory=list)
    cost_policy: CostPolicy = field(default_factory=CostPolicy)
    lifecycle: LifecyclePolicy = field(default_factory=LifecyclePolicy)
    extra_ssh_opts: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    owner_agent: str = ""
    workspace_id: str = "public"
    visibility: str = "public"  # "public" | "private"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["cost_policy"] = self.cost_policy.to_dict()
        d["lifecycle"] = self.lifecycle.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ComputeNode:
        raw = dict(data)
        cost = CostPolicy.from_dict(raw.pop("cost_policy", None))
        lifecycle = LifecyclePolicy.from_dict(raw.pop("lifecycle", None))
        valid = _normalize_ownership_dict({k: v for k, v in raw.items() if k in cls.__dataclass_fields__})
        return cls(cost_policy=cost, lifecycle=lifecycle, **valid)


_COMPSHARE_ID = re.compile(r"(?:cpod|uhost)-[A-Za-z0-9][A-Za-z0-9-]{0,62}")


def is_compshare_node(node: ComputeNode) -> bool:
    """Recognize partial records too. Never pass a CompShare target to ordinary SSH."""
    return (node.provider == "compshare" or node.auth_type == "compshare_cli"
            or any(isinstance(v, str) and _COMPSHARE_ID.fullmatch(v)
                   for v in (node.host, node.ssh_config_alias)))


def compshare_instance_id(node: ComputeNode) -> str:
    """Only the official CLI may resolve the endpoint and credentials."""
    if (node.provider != "compshare" or node.auth_type != "compshare_cli"
            or node.role != "direct" or not isinstance(node.host, str)
            or not _COMPSHARE_ID.fullmatch(node.host) or node.ssh_config_alias != node.host
            or node.user != "root" or node.port != 22 or node.proxy_jump or node.extra_ssh_opts
            or node.identity_file or node.password_env_var):
        raise ValueError("Expected an unambiguous CompShare CLI instance without SSH overrides")
    return node.host


@dataclass
class GpuProcess:
    gpu_index: int
    pid: int
    process_name: str
    used_memory_mib: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GpuProcess:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class GpuTelemetry:
    index: int
    name: str
    uuid: str = ""
    memory_used_mib: float = 0.0
    memory_total_mib: float = 0.0
    utilization_gpu_pct: float = 0.0
    utilization_mem_pct: float = 0.0
    temperature_c: float = 0.0
    power_draw_w: float = 0.0
    power_limit_w: float = 0.0
    idle_metrics_known: bool = True  # Preserve N/A separately from legacy numeric display defaults.

    @property
    def memory_free_mib(self) -> float:
        return max(0.0, self.memory_total_mib - self.memory_used_mib)

    def is_idle(self, util_threshold: float = 5.0, mem_threshold_mib: float = 512.0) -> bool:
        return (self.idle_metrics_known and 0 <= self.utilization_gpu_pct <= util_threshold
                and 0 <= self.memory_used_mib <= mem_threshold_mib)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["memory_free_mib"] = self.memory_free_mib
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GpuTelemetry:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class NodeTelemetry:
    node_id: str
    reachable: bool
    latency_ms: float = 0.0
    gpus: list[GpuTelemetry] = field(default_factory=list)
    processes: list[GpuProcess] = field(default_factory=list)
    cpu_cores: int = 0
    load_avg_1m: float = 0.0
    ram_used_mib: float = 0.0
    ram_total_mib: float = 0.0
    disk_free_gib: float = 0.0
    hostname: str = ""
    error: str | None = None
    probed_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["gpus"] = [g.to_dict() for g in self.gpus]
        d["processes"] = [p.to_dict() for p in self.processes]
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NodeTelemetry:
        raw = dict(data)
        gpus = [GpuTelemetry.from_dict(g) for g in raw.pop("gpus", [])]
        procs = [GpuProcess.from_dict(p) for p in raw.pop("processes", [])]
        valid = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        return cls(gpus=gpus, processes=procs, **valid)


@dataclass
class CommandResult:
    node_id: str
    command: str
    exit_code: int
    stdout: str
    stderr: str
    duration_sec: float
    timed_out: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommandResult:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class RemoteJob:
    job_id: str
    node_id: str
    name: str
    command: str
    workdir: str = "~/workspace"
    backend: str = "tmux"  # "tmux" | "nohup"
    gpu_indices: list[int] = field(default_factory=list)
    status: str = "running"  # "running" | "succeeded" | "failed" | "stopped" | "unknown"
    pid: int | None = None
    tmux_session: str | None = None
    remote_dir: str = ""
    exit_code: int | None = None
    project: str = "default"
    experiment: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    auto_shutdown: bool = False
    owner_agent: str = ""
    workspace_id: str = "public"
    visibility: str = "public"  # "public" | "private"
    provider_instance_id: str | None = None  # Bind cloud jobs even if the alias is removed and reused.

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RemoteJob:
        valid = _normalize_ownership_dict({k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        return cls(**valid)


@dataclass
class BillingSession:
    session_id: str
    node_id: str
    project: str = "default"
    experiment: str = ""
    job_id: str | None = None
    currency: str = "CNY"
    hourly_rate: float = 0.0
    billing_mode: str = "per_instance"  # "per_instance" | "per_gpu"
    gpu_count: int = 1
    stopped_storage_hourly_rate: float = 0.0
    state: str = "active"  # "active" | "stopped_storage" | "closed"
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    idle_seconds: float = 0.0
    notes: str = ""
    owner_agent: str = ""
    workspace_id: str = "public"
    visibility: str = "public"  # "public" | "private"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BillingSession:
        valid = _normalize_ownership_dict({k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        return cls(**valid)


@dataclass
class StorageProfile:
    profile_id: str
    kind: str  # "webdav" | "rclone"
    endpoint_url: str = ""
    username: str = ""
    password_env_var: str | None = None
    rclone_remote: str = ""
    base_path: str = "/"
    notes: str = ""
    owner_agent: str = ""
    workspace_id: str = "public"
    visibility: str = "public"  # "public" | "private"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StorageProfile:
        valid = _normalize_ownership_dict({k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        return cls(**valid)


@dataclass
class SlurmJobSpec:
    job_name: str
    command: str
    partition: str = ""
    gpus: int = 1
    gpu_type: str = ""
    nodes: int = 1
    ntasks_per_node: int = 1
    cpus_per_task: int = 8
    mem: str = "32G"
    time_limit: str = "24:00:00"
    workdir: str = "~/workspace"
    output_log: str = "slurm-%j.out"
    account: str = ""
    qos: str = ""
    setup_commands: list[str] = field(default_factory=list)
    extra_sbatch_directives: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SlurmJobSpec:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class SlurmJobStatus:
    slurm_id: str
    name: str
    partition: str
    state: str
    elapsed: str
    nodes: int = 1
    nodelist: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SlurmJobStatus:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)
