# Octopus Architecture & Domain Specification (`v1.0.0`)

**Octopus** (`octopus`) is a **tool-neutral** multi-cluster GPU/CPU compute orchestrator, real-time cost ledger, Slurm scheduler, Google Colab CU bridge, and WebDAV / Cloud Drive (`网盘`) staging engine. It runs anywhere — as a standalone browser console (`bin/octopus-web` on `http://127.0.0.1:27182`), as a standard stdio MCP server for Codex / GPT / Claude Code / Cursor / Gemini CLI, and as a native Google Antigravity plugin with an embedded Side-Pane MCP App.

## 1. Core Design Principles

1. **Zero Secret Leakage**: Passwords, SSH key passphrases, WebDAV tokens, and cloud-drive secrets are **never** stored in `nodes.json`, `storage.json`, or passed on CLI `argv`. Nodes store only `password_env_var` (referencing `~/.env`), and OpenSSH receives secrets out-of-band via ephemeral `0700` `SSH_ASKPASS` helper scripts (`SSH_ASKPASS_REQUIRE=force`).
2. **Cooperative Non-Mandatory Workspace Isolation (`public` vs `private`)**: Multiple concurrent AI agents can safely share one machine's `~/.octopus` directory. Sessions operating in `private` mode hide foreign nodes/jobs by default and stamp newly created nodes, jobs, and billing sessions with `owner_agent`, `workspace_id`, and `visibility="private"`. Destructive operations across agent boundaries return structured `advisory_conflict` warnings (`force=False`) while permitting user-approved cooperative override (`force=True`). Foreign or unclaimed `colab-cli` sessions are strictly immune to idle auto-shutdown sweeps.
3. **Multi-Client Coexistence & Re-Entrant File Locking**: All JSON registries and ledgers (`nodes.json`, `providers.json`, `storage.json`, `cost_ledger.json`, `jobs.json`, `.env`) coordinate cross-process writes via re-entrant `threading.RLock` + POSIX `fcntl.flock` locks (`octopus/filelock.py`) paired with `os.replace` atomic swaps. When multiple MCP instances run concurrently, `BridgeServer` binds `127.0.0.1:27182` on the primary instance and gracefully falls back to an ephemeral loopback port on secondary instances.
4. **Dual-Transport Standalone Web-UI & MCP App**: `ui/src/app.ts` compiles into a single self-contained `ui/dist/dashboard.html` with runtime transport detection — speaking JSON-RPC over `@modelcontextprotocol/ext-apps` inside Antigravity and `fetch('/api/v1/action')` / `fetch('/api/v1/dashboard')` (secured by same-port `HttpOnly; SameSite=Strict` session cookies, `X-Octopus-Token`, and strict `Host`/`Origin` DNS-rebinding & CSRF guards) in any standard browser.
5. **Multi-Instance Parallelism & Resilient Execution**: Command execution, GPU telemetry probes, and detached `tmux`/`nohup` ablation launches run concurrently across nodes via bounded `asyncio` fan-out, with direct cloud-to-node WebDAV/`rclone` data transfers and active vs. idle CNY/USD cost accounting.

## 2. Module Boundaries

| Module | Responsibility |
| :--- | :--- |
| `octopus/models.py` | Pure dataclasses (`ComputeNode`, `ProviderProfile`, `CostPolicy`, `LifecyclePolicy`, `GpuTelemetry`, `NodeTelemetry`, `CommandResult`, `RemoteJob`, `BillingSession`, `StorageProfile`, `SlurmJobSpec`, `SlurmJobStatus`) with backward-compatible ownership/visibility fields (`owner_agent`, `workspace_id`, `visibility`). |
| `octopus/workspace.py` | `WorkspaceContext` (`public` / `private`), visibility filtering, ownership stamping, non-mandatory `AdvisoryConflict` evaluation, and foreign Colab session immunity. |
| `octopus/filelock.py` | Cross-process + re-entrant in-process `FileLock` (`threading.RLock` + `fcntl.flock`) preventing multi-agent JSON corruption and intra-process deadlocks. |
| `octopus/providers.py` | Built-in & custom `ProviderProfile` registry (`providers.json`), wildcard `host_patterns` matching, and batch policy propagation. |
| `octopus/colab.py` | Native Google Colab (`colab-cli`) runtime adapter, Compute Unit (CU/hr) rate catalog (`T4`, `L4`, `A100`, `G4`, `H100`, `v5e`, `v6e`), and claimed vs. foreign session hygiene. |
| `octopus/ssh_parser.py` | Parse rental platform SSH strings (`AutoDL` / `RunPod` / `Vast.ai`), parse `~/.ssh/config` host blocks, detect provider & GPU hints, construct `ssh`/`scp`/`rsync` argv with `ControlMaster` & `ProxyJump`. |
| `octopus/registry.py` | Cross-process locked JSON store (`nodes.json`) for compute nodes, SSH config batch import, and workspace-aware node filtering. |
| `octopus/transport.py` | `SSHTransport` sync/async command runner + ephemeral `SSH_ASKPASS` secret injector reading `~/.env` + `run_parallel` multi-node fan-out + local SSH port-forward tunnel manager. |
| `octopus/telemetry.py` | Remote probe script builder & parser (`nvidia-smi` GPUs + compute PIDs, CPU, RAM, disk), idle GPU selector (`pick_idle_gpus`), and workspace-safe idle-burn lifecycle evaluator (`evaluate_idle_nodes`). |
| `octopus/cost.py` | Reference GPU & Colab CU pricing catalog (`CNY`, `USD`, `CU`), `CostLedger` (`cost_ledger.json`), pre-run `estimate_cost`, active vs. idle spend breakdown, budget alerts, and CSV/JSON export. |
| `octopus/jobs.py` | Detached remote job manager (`tmux` + `nohup` fallback), local `jobs.json` ownership tracking, `CUDA_VISIBLE_DEVICES` assignment, status polling, live log tailing, job termination, and post-job auto-shutdown hook wrapper. |
| `octopus/slurm.py` | University/Lab Slurm `#SBATCH` script generator and `sinfo`, `sbatch`, `squeue`, `scancel`, `sacct` output parsers + remote execution wrappers. |
| `octopus/sync.py` | Bidirectional `rsync` (with `tar`-over-`ssh` fallback) excluding `.git`, `__pycache__`, `.venv`, `node_modules`, etc. |
| `octopus/storage.py` | `StorageRegistry` (`storage.json`) + zero-dependency remote/local WebDAV client (`PROPFIND`, `MKCOL`, streaming `PUT`, resumable `GET`) + `rclone` cloud-drive (`网盘`) sync commands. |
| `octopus/bridge.py` & `octopus/web.py` | `127.0.0.1:27182` HTTP server (with ephemeral port fallback) serving both the Standalone Web-UI (`GET /`, `POST /api/v1/auth/session`, `GET /api/v1/dashboard`, `POST /api/v1/action`) and Browser Companion REST endpoints, plus `bin/octopus-web` CLI launcher. |
| `octopus/server.py` | FastMCP stdio server exposing 35+ structured tools (including `octopus_workspace_context` and unified SSH/Colab/Slurm orchestration) + MCP App UI resource `ui://octopus/dashboard.html`. |
| `ui/` | Dual-transport TypeScript/CSS dashboard (`@modelcontextprotocol/ext-apps` + standalone browser HTTP mode) bundled via `esbuild` into `ui/dist/dashboard.html`. |
| `scripts/verify_test_groups.py` & `tests/` | 3-group evolutionary CI test architecture (`tests/functional/`, `tests/performance/`, `tests/security/`) audited against `tests/suite_manifest.json` on every version update. |
