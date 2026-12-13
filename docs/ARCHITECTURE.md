# Octopus Architecture & Domain Specification

**Octopus** (`octopus`) is an Antigravity plugin that unifies heterogeneous remote GPU/CPU compute orchestration, real-time cost accounting, Slurm cluster scheduling, and WebDAV / Cloud Drive (`网盘`) data staging under a single MCP server + interactive MCP App side pane + disciplined agent skills and guardrails.

## 1. Core Design Principles

1. **Zero Secret Leakage**: Passwords, SSH key passphrases, WebDAV tokens, and cloud-drive secrets are **never** stored in `nodes.json`, `storage.json`, or passed on CLI `argv`. Nodes store only `password_env_var` (referencing `~/.env`), and OpenSSH receives secrets out-of-band via ephemeral `0700` `SSH_ASKPASS` helper scripts (`SSH_ASKPASS_REQUIRE=force`).
2. **Multi-Instance Parallelism First**: Command execution, GPU telemetry probes, and ablation job launches run concurrently across multiple SSH nodes via bounded `asyncio` fan-out.
3. **Resilient Remote Execution**:
   - Long-running training jobs run detached via `tmux` with automatic fallback to `nohup` + self-recording wrapper scripts (`~/.octopus/jobs/<job_id>/`) for minimal Docker rental containers (AutoDL, RunPod, Vast.ai).
   - Incremental code/artifact sync uses `rsync` with smart exclusions and automatic `tar`-over-`ssh` fallback when remote containers lack `rsync`.
   - Cloud storage transfers run **directly between remote GPU nodes and WebDAV / `rclone` cloud drives**, bypassing the user's local laptop bandwidth bottleneck.
4. **First-Class Cost Accounting & Idle-Burn Protection**: Every node carries a `CostPolicy` (preset or custom hourly/per-GPU rate in CNY/USD + stopped storage rate). Billing sessions split active vs. idle GPU hours, enforce budget alerts, attribute costs to `project` / `experiment` / `job_id`, and integrate with idle-detection + customizable shutdown/release hooks.

## 2. Module Boundaries

| Module | Responsibility |
| :--- | :--- |
| `octopus/models.py` | Pure dataclasses (`ComputeNode`, `CostPolicy`, `LifecyclePolicy`, `GpuTelemetry`, `NodeTelemetry`, `CommandResult`, `RemoteJob`, `BillingSession`, `StorageProfile`, `SlurmJobSpec`, `SlurmJobStatus`) with JSON serialization. |
| `octopus/ssh_parser.py` | Parse rental platform SSH strings (`AutoDL` / `RunPod` / `Vast.ai`), parse `~/.ssh/config` host blocks, detect provider & GPU hints, construct `ssh`/`scp`/`rsync` argv with `ControlMaster` & `ProxyJump`. |
| `octopus/registry.py` | Thread-safe JSON store (`nodes.json`) for compute nodes, SSH config batch import, and node filtering by tag/role/provider. |
| `octopus/transport.py` | `SSHTransport` sync/async command runner + ephemeral `SSH_ASKPASS` secret injector reading `~/.env` + `run_parallel` multi-node fan-out + local SSH port-forward tunnel manager. |
| `octopus/telemetry.py` | Remote probe script builder & parser (`nvidia-smi` GPUs + compute PIDs, CPU, RAM, disk), idle GPU selector (`pick_idle_gpus`), and idle-burn lifecycle evaluator (`evaluate_idle_nodes`). |
| `octopus/cost.py` | Reference GPU market pricing catalog (AutoDL/RunPod/Lambda/Vast.ai CNY & USD), `CostLedger` (`cost_ledger.json`) for active/historical billing sessions, pre-run `estimate_cost`, active vs. idle spend breakdown, budget alerts, and CSV/JSON export. |
| `octopus/jobs.py` | Detached remote job manager (`tmux` + `nohup` fallback), `CUDA_VISIBLE_DEVICES` assignment, status polling, live log tailing, job termination, and post-job auto-shutdown hook wrapper. |
| `octopus/slurm.py` | University/Lab Slurm `#SBATCH` script generator and `sinfo`, `sbatch`, `squeue`, `scancel`, `sacct` output parsers + remote execution wrappers. |
| `octopus/sync.py` | Bidirectional `rsync` (with `tar`-over-`ssh` fallback) excluding `.git`, `__pycache__`, `.venv`, `node_modules`, etc. |
| `octopus/storage.py` | `StorageRegistry` (`storage.json`) + zero-dependency remote/local WebDAV client (`PROPFIND`, `MKCOL`, streaming `PUT`, resumable `GET`) + `rclone` cloud-drive (`网盘`: AList, AliyunDrive, BaiduPCS, OneDrive, S3/OSS) sync commands. |
| `octopus/server.py` | FastMCP stdio server exposing structured tools + MCP App UI resource `ui://octopus/dashboard.html` (`aux_pane` & `global` entrypoints). |
| `ui/` | `@modelcontextprotocol/ext-apps` interactive TypeScript/CSS dashboard bundled via `esbuild` into self-contained `ui/dist/dashboard.html`. |
