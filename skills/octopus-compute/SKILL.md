---
name: octopus-compute
description: Use when connecting to remote SSH servers, AutoDL, RunPod, Vast.ai, or Slurm GPU clusters, syncing training code or datasets, staging files via WebDAV or cloud drives, running detached or parallel multi-node jobs, or tracking GPU compute costs
---

# Octopus Cloud Compute & Cost Orchestration

## Overview

Orchestrate heterogeneous SSH GPU servers, rental containers (AutoDL, RunPod, Vast.ai), and university Slurm clusters with parallel multi-instance execution, direct cloud-drive data staging, detached job survival, and zero idle-billing waste.

**REQUIRED SUB-SKILL:** Use `octopus-credentials` whenever password or WebDAV/cloud-drive token authentication is needed.

## Workflow Decision Guide

```dot
digraph octopus_routing {
    "Cluster Type?" [shape=diamond];
    "Dataset > 500MB?" [shape=diamond];
    "Job > 2 min?" [shape=diamond];
    "Slurm Tools (sbatch/squeue)" [shape=box];
    "WebDAV / rclone Direct-to-Node" [shape=box];
    "octopus_sync (rsync code only)" [shape=box];
    "octopus_launch_job / parallel" [shape=box];
    "octopus_exec / exec_parallel" [shape=box];

    "Cluster Type?" -> "Slurm Tools (sbatch/squeue)" [label="slurm_login"];
    "Cluster Type?" -> "Dataset > 500MB?" [label="direct SSH"];
    "Dataset > 500MB?" -> "WebDAV / rclone Direct-to-Node" [label="yes"];
    "Dataset > 500MB?" -> "octopus_sync (rsync code only)" [label="no"];
    "WebDAV / rclone Direct-to-Node" -> "Job > 2 min?";
    "octopus_sync (rsync code only)" -> "Job > 2 min?";
    "Job > 2 min?" -> "octopus_launch_job / parallel" [label="yes (tmux/nohup)"];
    "Job > 2 min?" -> "octopus_exec / exec_parallel" [label="no (probe/smoke)"];
}
```

## Quick Reference

| Phase | Octopus Tooling & Mandatory Practice |
| :--- | :--- |
| **00. Workspace & Web Console** | In multi-agent environments (e.g. concurrent GPT/Codex/Claude/Antigravity sessions), inspect or switch isolation mode via `octopus_workspace_context(workspace_mode="private", workspace_id="...", agent_id="...")` (`public` shared pool vs `private` isolated pool). Users can also configure nodes, providers, and generate multi-client MCP configs from any browser via `./bin/octopus-web --open` (`http://127.0.0.1:27182`). |
| **0. Provider Templates** | Configure shared defaults per provider via `octopus_provider_list` / `octopus_provider_upsert` (built-in `autodl`, `runpod`, `vastai`, `featurize`, `matpool`, `lambda`, `colab`, `slurm`, `custom`, or custom providers like `pku-hpc` / `aliyun-pai` with `host_patterns`, `default_proxy_jump`, `default_workdir`, and `provider_budget_limit`). Use `octopus_provider_apply` to batch-sync updated policies across existing nodes. |
| **1. Register & Probe** | `octopus_add_node` (auto-stamps `owner_agent`, `workspace_id`, and `visibility` matching current workspace mode, inherits `ProviderProfile` defaults, and supports `provider="colab"` for `colab-cli` runtimes) / `octopus_import_ssh_config` -> `octopus_probe_gpus` (check free VRAM, idle GPUs, and fast data disk: e.g. `/root/autodl-tmp` on AutoDL instead of small 30GB `/root` system disk). |
| **2. Cost Preflight** | `octopus_cost_estimate` before long runs; `octopus_cost_start` (or `start_billing=True` on job launch) to track active vs. idle spend and budget limits. |
| **3. Data & Code Staging** | Use `octopus_sync` (`direction="push"`) for lightweight code. For datasets/checkpoints > 500 MB, transfer directly between cloud storage and GPU nodes via `octopus_webdav_transfer` or `octopus_rclone_transfer` — never upload multi-GB datasets N times from the user's laptop. |
| **4. Smoke -> Parallel Launch** | Run a 1–2 step preflight check first to catch OOM/import bugs in seconds. Fan out independent ablations concurrently via `octopus_launch_parallel_jobs` (`tmux`/`nohup`), binding specific idle `gpu_indices`. |
| **5. Pull & Teardown** | Archive final weights/metrics to WebDAV/rclone or `octopus_sync` (`direction="pull"`), then immediately stop billing and shut down **only your own** finished nodes independently (`auto_shutdown=True` or `octopus_shutdown_node`). If Octopus returns `advisory_conflict: true` (`status: "advisory_conflict"`), stop and ask the user — never pass `force=True` on foreign-owned nodes without explicit user approval. |

## Common Mistakes & Rationalization Counters

| Excuse / Trap | Reality & Fix |
| :--- | :--- |
| "User only pasted 1 SSH port for 3 instances; I'll queue 3×12h serially" | 36h serial wastes 24h and leaves 2 paid instances idle. Ask for all 3 SSH strings upfront and dispatch concurrently via `octopus_launch_parallel_jobs`. |
| "I'll `scp` the 20GB dataset from laptop to `/root` on each node" | Saturates laptop upload (`60GB`) and fills AutoDL's 30GB `/root` disk. Stage via WebDAV/cloud drive into `/root/autodl-tmp` (or shared `/root/autodl-fs`). |
| "User said '跑完再说' so I'll leave nodes up after `train.py`" | Crashed or early-finishing jobs burn hourly balance overnight. Chain artifact sync + per-node `auto_shutdown=True` (after saving off ephemeral `/root/autodl-tmp`). |
| "Foreground `octopus_exec` is simpler for training" | SSH drops kill foreground runs. Always use `octopus_launch_job` / `octopus_launch_parallel_jobs` or `octopus_slurm_submit`. |
