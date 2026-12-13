# Octopus Antigravity Plugin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build **Octopus**, a full-featured Antigravity plugin (`MCP Server + MCP App Side-Pane UI + Skills + Rules`) for multi-node SSH cloud compute orchestration, Slurm scheduling, WebDAV/cloud-drive staging, lifecycle hooks, and real-time GPU cost accounting.

**Architecture:** Modular Python 3.11+ core (`octopus/`) driven by strict TDD (`pytest`), exposed over stdio via `FastMCP` (`octopus/server.py`), paired with a single-file bundled `@modelcontextprotocol/ext-apps` dashboard (`ui/dist/dashboard.html`) served at `ui://octopus/dashboard.html` with `aux_pane` and `global` entrypoints, packaged as an auto-discoverable Antigravity plugin (`plugin.json`, `mcp_config.json`, `skills/`, `rules/AGENTS.md`).

**Tech Stack:** Python 3.11+ (`mcp` FastMCP, `asyncio`, `dataclasses`), OpenSSH (`ssh`, `scp`, `rsync`, `SSH_ASKPASS`), TypeScript + `@modelcontextprotocol/ext-apps` + `esbuild`, `pytest`.

**Spec:** `docs/ARCHITECTURE.md`

## Global Constraints

- Zero plaintext passwords or tokens in JSON state files, CLI `argv`, or agent chat context; secrets are referenced only by `*_env_var` names resolved from `~/.env` at execution time.
- Every Python module must follow strict RED-GREEN-REFACTOR TDD (`pytest`) with zero live remote network requirement during unit tests (injectable transport/runner protocol).
- Plugin name in `plugin.json` is `"octopus"`; MCP server entry in `mcp_config.json` is `"octopus"` (namespaced by Antigravity as `octopus_octopus`).
- MCP App HTML must be self-contained under 10 MiB (`text/html;profile=mcp-app`) and obey default CSP (`default-src 'none'`, inline JS/CSS only) plus host theme CSS variables.

---

### Task 1: Shared Domain Models (`octopus/models.py`)

**Files:**
- Create: `octopus/__init__.py`
- Create: `octopus/models.py`
- Test: `tests/test_models.py`

- [ ] **Step 1:** Write failing unit tests in `tests/test_models.py` verifying serialization round-trips (`to_dict()` / `from_dict()`), GPU idle calculation, and secret redaction safety on `ComputeNode`, `CostPolicy`, `LifecyclePolicy`, `GpuTelemetry`, `NodeTelemetry`, `CommandResult`, `RemoteJob`, `BillingSession`, `StorageProfile`, `SlurmJobSpec`, `SlurmJobStatus`.
- [ ] **Step 2:** Run `pytest tests/test_models.py -v` and confirm RED (`ModuleNotFoundError`).
- [ ] **Step 3:** Implement `octopus/__init__.py` and `octopus/models.py`.
- [ ] **Step 4:** Run `pytest tests/test_models.py -v` and confirm GREEN.

### Task 2: SSH Parser, Node Registry & Async Multi-Node Transport (`ssh_parser.py`, `registry.py`, `transport.py`)

**Files:**
- Create: `octopus/ssh_parser.py`
- Create: `octopus/registry.py`
- Create: `octopus/transport.py`
- Test: `tests/test_ssh_and_transport.py`

- [ ] **Step 1:** Write failing tests for parsing AutoDL/RunPod/Vast.ai SSH strings (`ssh -p 38122 root@connect.westb.seetacloud.com`, `-i`, `-J`), parsing `~/.ssh/config` host blocks, building `ssh` argv with `ControlMaster`/`BatchMode`/`ProxyJump`, `NodeRegistry` CRUD & JSON persistence, `SSH_ASKPASS` script generation from `~/.env`, `run_parallel` multi-node fan-out, and local SSH tunnel lifecycle.
- [ ] **Step 2:** Run `pytest tests/test_ssh_and_transport.py -v` (confirm RED).
- [ ] **Step 3:** Implement `ssh_parser.py`, `registry.py`, and `transport.py`.
- [ ] **Step 4:** Run `pytest tests/test_ssh_and_transport.py -v` (confirm GREEN).

### Task 3: GPU Telemetry Probe & Idle Lifecycle Engine (`telemetry.py`)

**Files:**
- Create: `octopus/telemetry.py`
- Test: `tests/test_telemetry.py`

- [ ] **Step 1:** Write failing tests for remote telemetry probe output parsing (`nvidia-smi` multi-GPU CSV, compute PIDs, CPU/RAM/disk fallback on CPU-only/login nodes), `pick_idle_gpus(telemetry, count, min_free_mib)`, and `evaluate_idle_lifecycle(node, telemetry, idle_since)` returning alert/shutdown action decisions.
- [ ] **Step 2:** Run `pytest tests/test_telemetry.py -v` (confirm RED).
- [ ] **Step 3:** Implement `octopus/telemetry.py`.
- [ ] **Step 4:** Run `pytest tests/test_telemetry.py -v` (confirm GREEN).

### Task 4: GPU Cost Accounting & Billing Ledger (`cost.py`)

**Files:**
- Create: `octopus/cost.py`
- Test: `tests/test_cost.py`

- [ ] **Step 1:** Write failing tests for GPU preset pricing lookup (`RTX 4090`, `A100-80G`, `H100-80G`, `H20`, `L40S`, CNY/USD), `estimate_cost`, `CostLedger` session start/stop/heartbeat (accumulating active vs. idle seconds), `per_instance` vs. `per_gpu` + stopped storage cost math, budget alert detection, project/node aggregation, and CSV/JSON ledger export.
- [ ] **Step 2:** Run `pytest tests/test_cost.py -v` (confirm RED).
- [ ] **Step 3:** Implement `octopus/cost.py`.
- [ ] **Step 4:** Run `pytest tests/test_cost.py -v` (confirm GREEN).

### Task 5: Detached Background Jobs & Slurm Cluster Orchestration (`jobs.py`, `slurm.py`)

**Files:**
- Create: `octopus/jobs.py`
- Create: `octopus/slurm.py`
- Test: `tests/test_jobs_and_slurm.py`

- [ ] **Step 1:** Write failing tests for remote runner script generation (`tmux` primary + `nohup` fallback, `CUDA_VISIBLE_DEVICES`, exit-code file, optional `auto_shutdown` trigger), job registry persistence, status polling, log tailing, job termination, `#SBATCH` script generation, and `sinfo`/`sbatch`/`squeue`/`sacct` output parsing.
- [ ] **Step 2:** Run `pytest tests/test_jobs_and_slurm.py -v` (confirm RED).
- [ ] **Step 3:** Implement `octopus/jobs.py` and `octopus/slurm.py`.
- [ ] **Step 4:** Run `pytest tests/test_jobs_and_slurm.py -v` (confirm GREEN).

### Task 6: Incremental Rsync Sync & WebDAV / Cloud-Drive Bridge (`sync.py`, `storage.py`)

**Files:**
- Create: `octopus/sync.py`
- Create: `octopus/storage.py`
- Test: `tests/test_sync_and_storage.py`

- [ ] **Step 1:** Write failing tests for `rsync` push/pull command construction with custom port/jump/excludes, `tar`-over-`ssh` fallback when `rsync` is missing on remote, `StorageRegistry` persistence (redacting env var values), remote zero-dependency WebDAV command builders (`list`, `mkdir`, `upload`, `download` reading credentials securely via stdin/env without CLI leak), and `rclone` cloud-drive sync command generation.
- [ ] **Step 2:** Run `pytest tests/test_sync_and_storage.py -v` (confirm RED).
- [ ] **Step 3:** Implement `octopus/sync.py` and `octopus/storage.py`.
- [ ] **Step 4:** Run `pytest tests/test_sync_and_storage.py -v` (confirm GREEN).

### Task 7: FastMCP Server & Interactive MCP App Side-Pane UI (`server.py`, `ui/`)

**Files:**
- Create: `ui/package.json`
- Create: `ui/build.mjs`
- Create: `ui/src/styles.css`
- Create: `ui/src/app.ts`
- Create: `octopus/server.py`
- Create: `bin/octopus-mcp`
- Test: `tests/test_server_mcp.py`

- [ ] **Step 1:** Bundle `ui/dist/dashboard.html` using `@modelcontextprotocol/ext-apps` and `esbuild`, implementing live host theme sync, Nodes/GPU fleet cards, Detached Jobs & Parallel Run monitor, Cost & Billing Ledger (active vs. idle burn, budget progress, CSV export), Slurm Queue view, and Storage/Tunnel controls.
- [ ] **Step 2:** Write failing tests in `tests/test_server_mcp.py` testing FastMCP tool registration, `ui://octopus/dashboard.html` resource MIME (`text/html;profile=mcp-app`), `aux_pane`/`global` metadata on `octopus_dashboard`, and end-to-end tool invocations against an isolated temp `PLUGIN_DATA` directory.
- [ ] **Step 3:** Implement `octopus/server.py` and `bin/octopus-mcp`, and verify `pytest tests/test_server_mcp.py -v` passes GREEN.

### Task 8: Plugin Manifest, Logo, Disciplined Skills, Install & GitHub Showcase README

**Files:**
- Create: `assets/logo.png`
- Create: `plugin.json`
- Create: `mcp_config.json`
- Create: `rules/AGENTS.md`
- Create: `skills/octopus-compute/SKILL.md`
- Create: `skills/octopus-credentials/SKILL.md`
- Create: `scripts/install.sh`
- Create: `README.md`

- [ ] **Step 1:** Generate square transparent high-contrast `assets/logo.png` via `image-generator`.
- [ ] **Step 2:** Run baseline subagent pressure test (RED) before writing `octopus-compute` and `octopus-credentials` skills, author concise skills + `rules/AGENTS.md`, and verify compliance with subagent (GREEN).
- [ ] **Step 3:** Write `plugin.json`, `mcp_config.json`, `scripts/install.sh`, install to `~/.gemini/config/plugins/octopus`, author `README.md` following `github-readme` checklist (zero broken links, real test count), and commit cleanly to Git `main`.
