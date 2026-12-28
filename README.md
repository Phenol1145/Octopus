<div align="center">

<img src="assets/logo.png" alt="Octopus Logo" width="136" />

# Octopus (`v1.1.0`)

**Tool-Neutral Multi-Tentacle SSH / Colab / Slurm / CompShare Cloud Compute Orchestrator, Standalone Web Console, Cooperative Multi-Agent Workspace Isolation & Cost Accounting Engine**

[![CI](https://github.com/Phenol1145/Octopus/actions/workflows/ci.yml/badge.svg)](https://github.com/Phenol1145/Octopus/actions/workflows/ci.yml)
[![version](https://img.shields.io/badge/version-1.1.0-0ea5e9)](pyproject.toml)
[![tests](https://img.shields.io/badge/tests-3%20groups-10b981)](tests/)
[![python](https://img.shields.io/badge/python-3.11%2B-3b82f6)](pyproject.toml)
[![web-ui](https://img.shields.io/badge/Web--UI-127.0.0.1%3A27182-14b8a6)](octopus/web.py)
[![mcp-app](https://img.shields.io/badge/MCP%20App-SEP--1865-8b5cf6)](ui/)
[![chrome-mv3](https://img.shields.io/badge/Browser%20Companion-Manifest%20V3-f59e0b)](browser-extension/)
[![license](https://img.shields.io/badge/license-MIT-64748b)](LICENSE)

[CLI & source plugins](docs/CLI.md) · [Quick Start](#-quick-start) · [Standalone Web-UI & Multi-Agent Isolation](#-standalone-web-ui--cooperative-workspaces) · [What Octopus Can Do](#what-octopus-can-do) · [Browser Companion](#browser-companion-extension) · [3-Group CI Governance](#-3-group-ci--evolutionary-test-governance) · [Architecture](#architecture) · [License](#license)

</div>

---

## octopus-cli

Install the core with Python 3.11+ in a virtual environment. SSH is built in.
Add only the source packages you use, in the same environment as the CLI.

```sh
git clone https://github.com/Phenol1145/Octopus.git
cd Octopus
python -m pip install .
python -m pip install ./sources/compshare
octopus-cli source list
octopus-cli node list
```

[CLI guide and plugin API](docs/CLI.md) covers independent CompShare (优云智算), Colab and
Slurm installs, credentials, job previews, GPU checks, file transfers and local costs.
The checkout launchers continue to load the three adapters from this repository.

## What is Octopus?

**Octopus** (`octopus`) is a **host-neutral** multi-cluster cloud GPU orchestrator that works across **Codex / GPT, Claude Code, Cursor, Gemini CLI, standalone browsers, and Google Antigravity**. It combines **standalone & embedded Web-UI management**, **cooperative `public` / `private` multi-agent workspace isolation**, **real-time CNY/USD/CU cost accounting**, **zero-leakage credential safety**, **direct WebDAV / cloud-drive staging**, and a **Chrome / Edge Manifest V3 Browser Companion**.

| Capability | Raw Terminal / Single-Host Plugin | Octopus `v1.1.0` |
| :--- | :--- | :--- |
| **Tool-Neutral Configuration** | Locked inside one IDE or manual JSON editing | **Standalone Web Console (`./bin/octopus-web --open`)** on `127.0.0.1:27182` + 1-click MCP config generator for Codex/Claude/Cursor/Antigravity + embedded MCP App |
| **Multi-Agent Coexistence** | Concurrent GPT & Antigravity agents overwrite `nodes.json` or kill each other's GPUs | **Cooperative `public` / `private` workspaces** (`octopus_workspace_context`), non-mandatory `advisory_conflict` guards, foreign Colab immunity & re-entrant `flock` locking |
| **Console Onboarding** | Copy SSH string, copy password, switch apps, configure manually | **In-page `"🐙 导入 Octopus"` button + Shadow-DOM drawer** with `public` / `private` workspace selector |
| **Password & Token Safety** | Risk of plaintext passwords in chat context, `nodes.json`, or `sshpass -p` (`ps aux`) | **Zero context leakage**: secrets live only in `~/.env` (`0600`), injected via `0700` `SSH_ASKPASS` / `stdin` |
| **Long Training Jobs** | Foreground SSH dies on disconnect or bare `nohup` loses exit codes | **Resilient `tmux` + `nohup` wrapper** (`~/.octopus/jobs/<id>/`) with `CUDA_VISIBLE_DEVICES` & exit-code tracking |
| **Multi-Node Ablations** | Serial `for` loop across nodes | **`asyncio` bounded parallel fan-out** (`octopus_launch_parallel_jobs` / `octopus_exec_parallel`) |
| **20 GB+ Dataset Staging** | Slow `N ×` residential laptop `scp` uploads | **Direct Cloud-to-Node** zero-dependency WebDAV (`PROPFIND`/`PUT`/`GET`) & `rclone` (`网盘`) transfers |
| **Cost & Idle GPU Burn** | Forgotten instances burn balance overnight | **CNY / USD / Colab CU Cost Ledger** splitting active vs. idle GPU waste, budget alerts & post-job `auto_shutdown` hooks |

```text
  ┌─────────────────────────────────────────────────────────────────────────┐
  │  Any Browser (Standalone Web-UI)     Cloud Consoles (AutoDL/RunPod/...) │
  │  http://127.0.0.1:27182/?token=...   [Browser Extension MV3 Drawer]     │
  └──────────────────┬─────────────────────────────────┬────────────────────┘
                     │ HttpOnly Cookie + CSRF Guard    │ X-Octopus-Token
                     ▼                                 ▼
  ┌─────────────────────────────────────────────────────────────────────────┐
  │                 Octopus Core Engine (~/.octopus + flock)                │
  │  • Dual-Transport UI (Standalone HTTP REST  +  MCP App SEP-1865)        │
  │  • Cooperative Isolation: public pool vs private (agent_id/workspace)   │
  │  • Works with: Codex/GPT · Claude Code · Cursor · CLI · Antigravity     │
  └───┬──────────────┬──────────────┬──────────────┬──────────────┬─────────┘
      │              │              │              │              │
      ▼              ▼              ▼              ▼              ▼
 [Direct SSH]  [GPU Rentals]  [Google Colab] [Slurm Login]  [WebDAV / 网盘]
 ~/.ssh/config AutoDL/RunPod  G4/H100/A100   sinfo/sbatch   Jianguoyun/AList
 ProxyJump/Mux Vast.ai/Lambda T4/L4/TPU CU   squeue/sacct   rclone/S3/OSS
```

---

## ✨ Quick Start

### Option A: Tool-Neutral Standalone Web Console (Any Agent / CLI / Browser)

Launch the standalone Octopus Web Console without opening any specific IDE:

```bash
git clone https://github.com/Phenol1145/Octopus.git
cd Octopus
./bin/octopus-web --open
```

This starts the local loopback console at `http://127.0.0.1:27182` (protected by `HttpOnly; SameSite=Strict` cookie + `Host`/`Origin` DNS-rebinding & CSRF checks). Inside the Web Console, open the **MCP 接入配置 (Config Generator)** drawer to copy ready-to-paste `public` or `private` MCP configs for **Codex / GPT**, **Claude Code**, **Cursor**, **Antigravity**, or raw CLI.

### Option B: Install as a Google Antigravity Plugin (30 seconds)

```bash
./scripts/install.sh
```

`install.sh` links Octopus into `~/.gemini/config/plugins/octopus`. Open the **Octopus Compute** panel from the Antigravity Side Pane `+` menu or invoke `octopus_dashboard` in chat.

### Option C: Pair the Browser Companion (Chrome / Edge / Arc / Brave)

1. Open `chrome://extensions`, toggle **Developer mode**, click **Load unpacked**, and select [`browser-extension/`](browser-extension/).
2. Copy your local pairing token from the Web Console or run `./bin/octopus-mcp --print-bridge-token`.
3. Visit your **AutoDL / RunPod / Vast.ai / Featurize** console — click **`🐙 导入 Octopus`** to choose `public` or `private` visibility, set password/price/budget, and enroll in one click.

---

## 🤝 Standalone Web-UI & Cooperative Workspaces

When two or more AI agents run side-by-side on the same machine (for example, **GPT/Codex** running experiments on `colab-gpu-2` while **Antigravity** launches a separate `Crystal-Gen` training node):

1. **Declare `public` or `private` Workspace Mode** (non-mandatory, cooperative by design):
   - **CLI / MCP Config**: `./bin/octopus-mcp --workspace-mode private --agent-id antigravity --workspace-id crystal-gen` (or `OCTOPUS_WORKSPACE_MODE=private`).
   - **Runtime Tool / Web-UI**: Call `octopus_workspace_context(workspace_mode="private", workspace_id="crystal-gen")` or toggle the **Workspace Bar** at the top of the Web-UI.
2. **Default Visibility Filtering with Opt-In Discovery**:
   - In `private` mode, `octopus_list_nodes`, `octopus_probe_gpus`, `octopus_dashboard`, `octopus_exec_parallel`, and `octopus_job_status` scope strictly to your workspace's private resources by default (`include_public=True` or `include_foreign=True` lets you inspect shared/sibling resources explicitly).
   - Newly added nodes, launched jobs, Colab sessions, and billing sessions are automatically stamped with `owner_agent`, `workspace_id`, and `visibility`.
3. **Advisory Conflict Guards & Foreign Colab Immunity**:
   - Destructive actions (`octopus_shutdown_node`, `octopus_remove_node`, `octopus_stop_job`, `auto_shutdown`, or overwriting an existing node ID) targeting another agent's resource return `{ "ok": false, "status": "advisory_conflict", "advisory_conflict": true, ... }` when `force=False`. With explicit user consent, passing `force=True` (or clicking **强制接管并继续** in the Web-UI banner) overrides cooperatively.
   - Unclaimed or foreign-owned `colab-cli` runtimes are automatically excluded from idle auto-shutdown sweeps.

---

## What Octopus Can Do

| Domain | MCP Tools | Highlights |
| :--- | :--- | :--- |
| **Workspace & Standalone UI** | `octopus_workspace_context`, `octopus_dashboard`, `octopus_bridge_info` | Switch `public` / `private` mode live; dual-transport UI works identically in `http://127.0.0.1:27182` browser tabs and Antigravity MCP side-panes |
| **Google Colab Runtimes** | `octopus_add_node(provider="colab")`, `octopus_probe_gpus`, `octopus_sync`, `octopus_launch_job`, `octopus_shutdown_node` | Unified `colab-cli` GPU/TPU session transport (`G4`, `H100`, `A100`, `L4`, `T4`, `v5e/v6e`), CU/hr burn tracking & foreign session protection |
| **Provider Templates** | `octopus_provider_list`, `octopus_provider_upsert`, `octopus_provider_remove`, `octopus_provider_apply` | Built-in (`autodl`, `runpod`, `vastai`, `featurize`, `matpool`, `lambda`, `colab`, `slurm`, `custom`) + custom providers (`host_patterns`, shared ProxyJump/SSH keys, `provider_budget_limit`) |
| **Node Pool & SSH Config** | `octopus_add_node`, `octopus_import_ssh_config`, `octopus_list_nodes`, `octopus_remove_node` | Auto-stamps workspace ownership & inherits `ProviderProfile` defaults; parses rental SSH strings, `~/.ssh/config`, `ProxyJump`, `ControlMaster` |
| **GPU Probe & Lifecycle** | `octopus_probe_gpus`, `octopus_shutdown_node` | Single-roundtrip `nvidia-smi` + CPU/RAM/disk probe, automatic idle GPU picker (`pick_idle_gpus`), workspace-safe idle-burn alerts & shutdown hooks |
| **Parallel Exec & Tunnels** | `octopus_exec`, `octopus_exec_parallel`, `octopus_tunnel` | Broadcast or per-node command fan-out; detached local port forwarding (`localhost:6006 -> remote:6006`) for TensorBoard/Jupyter |
| **Detached Background Jobs** | `octopus_launch_job`, `octopus_launch_parallel_jobs`, `octopus_job_status`, `octopus_job_logs`, `octopus_stop_job` | `tmux` primary + `nohup` container fallback, `jobs.json` ownership tracking, `CUDA_VISIBLE_DEVICES` binding, exit-code capture & `auto_shutdown` |
| **Slurm Cluster Scheduling** | `octopus_slurm_partitions`, `octopus_slurm_submit`, `octopus_slurm_queue`, `octopus_slurm_cancel`, `octopus_slurm_accounting` | Generates `#SBATCH` scripts (`--gres=gpu:...`), parses `sinfo`, `sbatch`, `squeue`, `scancel`, and `sacct` `AllocTRES` GPU allocations |
| **Rsync & WebDAV / 网盘** | `octopus_sync`, `octopus_storage_add`, `octopus_storage_list`, `octopus_webdav_list`, `octopus_webdav_transfer`, `octopus_rclone_transfer` | Incremental `rsync` (with `tar`-over-`ssh` fallback); zero-dependency remote WebDAV streaming & `rclone` cloud-drive transfers |
| **Cost Accounting Ledger** | `octopus_cost_estimate`, `octopus_cost_start`, `octopus_cost_stop`, `octopus_cost_summary`, `octopus_cost_export` | Reference rates for `RTX 4090`, `A100`, `H100`, `H20`, `L40S`, and Colab `CU/hr`; tracks active vs. idle cost, budget alerts & CSV/JSON export |

---

## 🧪 3-Group CI & Evolutionary Test Governance

Octopus runs an automated multi-job **GitHub Actions CI pipeline** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) partitioned into three mandatory test suites:

1. **Functional Suite (`pytest -m functional`)**: End-to-end MCP tool behavior, SSH/Slurm/Colab orchestration, WebDAV staging, `flock` concurrency, cooperative `public`/`private` workspace isolation, Standalone Web-UI routes, and MV3 detector tests (`node --test`).
2. **Performance Suite (`pytest -m performance`)**: Bounded `asyncio` fleet fan-out speedups, high-contention multi-process `flock` atomic write throughput, `ProviderProfile` wildcard matching latency, and concurrent `/api/v1/action` & `/api/v1/dashboard` HTTP burst budgets.
3. **Security Suite (`pytest -m security`)**: Zero-secret persistence (`0600 ~/.env`, `0700 SSH_ASKPASS` cleanup), shell/dotenv injection prevention, loopback-only binding, `Host` DNS-rebinding & `Origin` CSRF rejection, constant-time token/cookie verification, and cross-agent cooperative isolation boundaries.

> **Evolutionary Governance Gate ([`scripts/verify_test_groups.py`](scripts/verify_test_groups.py) + [`tests/suite_manifest.json`](tests/suite_manifest.json))**: Every version bump MUST append at least one new test unit module (`>= 2` tests per file) to **all three** groups (`functional`, `performance`, and `security`), or the CI `Gate` job blocks the build.

```bash
# Audit 3-group evolutionary manifest coverage
python3 scripts/verify_test_groups.py

# Run each test group locally (143 Python tests + 14 Node MV3 tests)
python3 -m pytest -m functional -v
python3 -m pytest -m performance -v
python3 -m pytest -m security -v
node --test browser-extension/tests/detector.test.mjs
```

---

## Browser Companion Extension

Located in [`browser-extension/`](browser-extension/), the Manifest V3 companion eliminates context-switching between cloud consoles and your agents:

- **Automatic DOM Sniffing**: Recognizes SSH commands, GPU models/counts (`RTX 4090 * 1`, `2 * A800-80GB`), and hourly prices (`￥2.48/时`, `$2.89/hr`) on AutoDL, RunPod, Vast.ai, Featurize, Matpool, and Lambda.
- **Shadow-DOM In-Page Drawer + Workspace Tagging**: Configure `node_id`, `public` vs `private` workspace visibility, password, `/root/autodl-tmp` workdir, budget cap, and billing session right inside the provider tab, or click **打开独立 Web 控制台** from the extension popup.
- **MV3 Service-Worker Loopback Security**: Routes through `background.js` -> `http://127.0.0.1:27182` authenticated via constant-time `X-Octopus-Token`. Passwords go straight to `~/.env` (`0600`) and never enter `nodes.json` or LLM prompts.

---

## Architecture

```text
Octopus/
├── .github/workflows/ci.yml     # Cloud CI: Evolutionary Gate + Functional + Performance + Security
├── bin/
│   ├── octopus-mcp              # FastMCP stdio server (--workspace-mode public|private)
│   └── octopus-web              # Tool-neutral standalone Web-UI launcher (http://127.0.0.1:27182)
├── plugin.json & mcp_config.json# Antigravity plugin & stdio MCP manifests
├── octopus/                     # Python 3.11+ core engine
│   ├── models.py                # Shared dataclasses + ownership/visibility metadata
│   ├── workspace.py             # Cooperative public/private WorkspaceContext & AdvisoryConflict
│   ├── filelock.py              # Re-entrant RLock + cross-process fcntl.flock coordinator
│   ├── providers.py             # Built-in & custom ProviderProfile registry & batch propagation
│   ├── colab.py                 # Google Colab CU runtime manager & foreign session immunity
│   ├── ssh_parser.py            # Rental SSH string & ~/.ssh/config parser
│   ├── registry.py              # Flock-guarded atomic nodes.json registry
│   ├── transport.py             # Async SSH runner, 0700 SSH_ASKPASS, parallel fan-out & tunnels
│   ├── telemetry.py             # nvidia-smi probe parser, idle GPU picker & lifecycle evaluator
│   ├── cost.py                  # CNY/USD/CU CostLedger, active/idle split & CSV export
│   ├── jobs.py                  # Detached tmux/nohup job manager & jobs.json ownership ledger
│   ├── slurm.py                 # #SBATCH generator & sinfo/sbatch/squeue/scancel/sacct client
│   ├── sync.py                  # Incremental rsync with tar-over-SSH fallback
│   ├── storage.py               # Zero-dependency stdin-auth WebDAV worker & rclone bridge
│   ├── bridge.py & web.py       # Standalone Web-UI + REST tool gateway + port fallback
│   └── server.py                # FastMCP server + MCP App ui://octopus/dashboard.html resource
├── ui/                          # Dual-transport TypeScript UI (Standalone HTTP + MCP App)
├── browser-extension/           # Chrome / Edge / Arc Manifest V3 extension
├── scripts/verify_test_groups.py# Enforces 3-group test suite growth on every version update
└── tests/
    ├── suite_manifest.json      # Versioned ledger of functional / performance / security unit groups
    ├── functional/              # 123 functional & E2E tests
    ├── performance/             # 8 concurrency, throughput & latency budget tests
    └── security/                # 13 secret-hygiene, CSRF/DNS-rebinding & isolation tests
```

---

## Documentation

| Document | Description |
| :--- | :--- |
| [CHANGELOG.md](CHANGELOG.md) | Release history (`v1.1.0`, `v1.0.0`, `v0.2.0`, `v0.1.0`) and milestone breakdown |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Domain specification, security model, cooperative isolation & module boundaries |
| [skills/octopus-compute/SKILL.md](skills/octopus-compute/SKILL.md) | Agent orchestration workflow for SSH, Colab, Slurm, WebDAV & workspace hygiene |
| [skills/octopus-credentials/SKILL.md](skills/octopus-credentials/SKILL.md) | Safe `~/.env` credential verification & enrollment protocol |

---

## License

Released under the [MIT License](LICENSE).
