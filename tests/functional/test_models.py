"""TDD tests for shared Octopus domain models (octopus/models.py)."""

from octopus.models import (
    BillingSession,
    CommandResult,
    ComputeNode,
    CostPolicy,
    GpuProcess,
    GpuTelemetry,
    LifecyclePolicy,
    NodeTelemetry,
    ProviderProfile,
    RemoteJob,
    SlurmJobSpec,
    SlurmJobStatus,
    StorageProfile,
)


def test_provider_profile_roundtrip():
    prof = ProviderProfile(
        provider_id="pku-hpc",
        display_name="PKU HPC Slurm Cluster",
        builtin=False,
        category="slurm",
        form_mode="slurm_cluster",
        host_patterns=["*.hpc.pku.edu.cn", "162.105.*"],
        default_role="slurm_login",
        default_user="stu2026",
        default_proxy_jump="bastion.pku.edu.cn",
        default_workdir="/lustre/stu2026/work",
        default_slurm_partition="gpu-a800",
        default_slurm_account="ai_lab",
        default_currency="CNY",
        provider_budget_limit=500.0,
    )
    raw = prof.to_dict()
    assert raw["provider_id"] == "pku-hpc"
    assert raw["host_patterns"] == ["*.hpc.pku.edu.cn", "162.105.*"]
    assert ProviderProfile.from_dict(raw) == prof


def test_compute_node_roundtrip_and_safe_view():
    node = ComputeNode(
        node_id="autodl-4090-a",
        host="connect.westb.seetacloud.com",
        user="root",
        port=38122,
        auth_type="password_env",
        password_env_var="OCTOPUS_SSH_PASS_AUTODL_A",
        provider="autodl",
        tags=["4090", "ablation"],
        cost_policy=CostPolicy(
            hourly_rate=2.48,
            currency="CNY",
            billing_mode="per_gpu",
            stopped_storage_hourly_rate=0.05,
            budget_limit=100.0,
        ),
        lifecycle=LifecyclePolicy(
            idle_gpu_util_threshold=5.0,
            idle_timeout_minutes=10,
            auto_shutdown_on_idle=True,
            shutdown_command="shutdown -h now",
        ),
    )
    raw = node.to_dict()
    assert raw["node_id"] == "autodl-4090-a"
    assert raw["port"] == 38122
    assert raw["cost_policy"]["hourly_rate"] == 2.48
    assert raw["lifecycle"]["auto_shutdown_on_idle"] is True

    restored = ComputeNode.from_dict(raw)
    assert restored == node


def test_gpu_telemetry_free_memory_and_idle_detection():
    gpu = GpuTelemetry(
        index=0,
        name="NVIDIA A100-SXM4-80GB",
        memory_used_mib=240.0,
        memory_total_mib=81920.0,
        utilization_gpu_pct=2.0,
    )
    assert gpu.memory_free_mib == 81680.0
    assert gpu.is_idle(util_threshold=5.0, mem_threshold_mib=512.0) is True

    busy_gpu = GpuTelemetry(
        index=1,
        name="NVIDIA A100-SXM4-80GB",
        memory_used_mib=42000.0,
        memory_total_mib=81920.0,
        utilization_gpu_pct=94.0,
    )
    assert busy_gpu.is_idle(util_threshold=5.0, mem_threshold_mib=512.0) is False


def test_node_telemetry_and_command_result_serialization():
    tel = NodeTelemetry(
        node_id="node-1",
        reachable=True,
        latency_ms=34.5,
        gpus=[
            GpuTelemetry(
                index=0,
                name="NVIDIA H100 80GB HBM3",
                memory_used_mib=100.0,
                memory_total_mib=81559.0,
                utilization_gpu_pct=0.0,
            )
        ],
        processes=[GpuProcess(gpu_index=0, pid=1234, process_name="python", used_memory_mib=100.0)],
        cpu_cores=32,
        ram_used_mib=4096.0,
        ram_total_mib=131072.0,
        disk_free_gib=220.5,
        hostname="gpu-node-1",
    )
    restored = NodeTelemetry.from_dict(tel.to_dict())
    assert restored.node_id == "node-1"
    assert len(restored.gpus) == 1
    assert restored.gpus[0].name == "NVIDIA H100 80GB HBM3"
    assert restored.processes[0].pid == 1234

    cmd = CommandResult(
        node_id="node-1",
        command="nvidia-smi",
        exit_code=0,
        stdout="ok",
        stderr="",
        duration_sec=0.42,
    )
    assert CommandResult.from_dict(cmd.to_dict()) == cmd


def test_job_billing_storage_and_slurm_models_roundtrip():
    job = RemoteJob(
        job_id="job-001",
        node_id="node-1",
        name="scaling-law-125m",
        command="python train.py --lr 3e-4",
        workdir="~/proj",
        backend="tmux",
        gpu_indices=[0, 1],
        project="nhdl",
        experiment="ablation-a",
    )
    assert RemoteJob.from_dict(job.to_dict()) == job

    session = BillingSession(
        session_id="bill-001",
        node_id="node-1",
        project="nhdl",
        hourly_rate=14.5,
        currency="CNY",
        billing_mode="per_gpu",
        gpu_count=2,
        idle_seconds=120.0,
    )
    assert BillingSession.from_dict(session.to_dict()) == session

    storage = StorageProfile(
        profile_id="jianguoyun",
        kind="webdav",
        endpoint_url="https://dav.jianguoyun.com/dav/",
        username="researcher@example.com",
        password_env_var="OCTOPUS_WEBDAV_PASS",
        base_path="/datasets",
    )
    assert StorageProfile.from_dict(storage.to_dict()) == storage

    spec = SlurmJobSpec(
        job_name="llama-eval",
        command="srun python eval.py",
        partition="gpu-a100",
        gpus=4,
        gpu_type="a100",
    )
    assert SlurmJobSpec.from_dict(spec.to_dict()) == spec

    st = SlurmJobStatus(
        slurm_id="982341",
        name="llama-eval",
        partition="gpu-a100",
        state="RUNNING",
        elapsed="01:12:09",
        nodes=1,
        nodelist="gpu04",
    )
    assert SlurmJobStatus.from_dict(st.to_dict()) == st


def test_v1_ownership_metadata_defaults_and_legacy_roundtrip():
    node = ComputeNode.from_dict({"node_id": "n1", "host": "10.0.0.1"})
    job = RemoteJob.from_dict({"job_id": "j1", "node_id": "n1", "name": "t", "command": "true"})
    bill = BillingSession.from_dict({"session_id": "b1", "node_id": "n1"})
    storage = StorageProfile.from_dict({"profile_id": "s1", "kind": "webdav"})

    for rec in (node, job, bill, storage):
        assert rec.owner_agent == ""
        assert rec.workspace_id == "public"
        assert rec.visibility == "public"

    owned = ComputeNode(
        node_id="n2",
        host="10.0.0.2",
        owner_agent="codex",
        workspace_id="ws-codex",
        visibility="private",
    )
    raw = owned.to_dict()
    assert raw["owner_agent"] == "codex"
    assert raw["workspace_id"] == "ws-codex"
    assert raw["visibility"] == "private"
    assert ComputeNode.from_dict(raw) == owned

