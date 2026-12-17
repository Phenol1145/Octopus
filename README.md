<div align="center">

<img src="assets/logo.png" alt="Octopus Logo" width="136" />

# Octopus

**Multi-Tentacle SSH Cloud Compute, GPU Telemetry, Slurm, Cloud-Drive & Cost Accounting Plugin for Antigravity**

[![version](https://img.shields.io/badge/version-0.2.0-0ea5e9)](pyproject.toml)
[![Octopus tests](https://github.com/Phenol1145/Octopus/actions/workflows/test.yml/badge.svg)](https://github.com/Phenol1145/Octopus/actions/workflows/test.yml)
[![python](https://img.shields.io/badge/python-3.11%2B-3b82f6)](pyproject.toml)
[![mcp-app](https://img.shields.io/badge/MCP%20App-SEP--1865-8b5cf6)](ui/)
[![chrome-mv3](https://img.shields.io/badge/Browser%20Companion-Manifest%20V3-f59e0b)](browser-extension/)
[![license](https://img.shields.io/badge/license-MIT-64748b)](LICENSE)

[Quick Start](#-quick-start) · [What Octopus Can Do](#what-octopus-can-do) · [Browser Companion](#browser-companion-extension) · [Architecture](#architecture) · [Documentation](#documentation) · [License](#license)

</div>

---

## What is Octopus?

**Octopus** (`octopus`) turns Google Antigravity into a multi-cluster cloud GPU orchestrator with built-in **real-time cost accounting**, **zero-leakage credential safety**, **direct WebDAV / cloud-drive staging**, and a **Chrome / Edge Manifest V3 Browser Companion** that auto-detects SSH & pricing info directly inside cloud GPU consoles (AutoDL, RunPod, Vast.ai, Featurize, Matpool, Lambda).

| Capability | Raw Terminal / Naive Agent | Octopus (`octopus`) |
| :--- | :--- | :--- |
| **Console Onboarding** | Copy SSH string, copy password, switch apps, configure manually | **In-page `"🐙 导入 Octopus"` button + Shadow-DOM drawer** syncs directly via `127.0.0.1` |
| **Password & Token Safety** | Risk of plaintext passwords in chat context, `nodes.json`, or `sshpass -p` (`ps aux`) | **Zero context leakage**: secrets live only in `~/.env` (`0600`), injected via `0700` `SSH_ASKPASS` / `stdin` |
| **Long Training Jobs** | Foreground SSH dies on disconnect or bare `nohup` loses exit codes | **Resilient `tmux` + `nohup` wrapper** (`~/.octopus/jobs/<id>/`) with `CUDA_VISIBLE_DEVICES` & exit-code tracking |
| **Multi-Node Ablations** | Serial `for` loop across nodes | **`asyncio` bounded parallel fan-out** (`octopus_launch_parallel_jobs` / `octopus_exec_parallel`) |
| **20 GB+ Dataset Staging** | Slow `N ×` residential laptop `scp` uploads | **Direct Cloud-to-Node** zero-dependency WebDAV (`PROPFIND`/`PUT`/`GET`) & `rclone` (`网盘`) transfers |
| **Cost & Idle GPU Burn** | Forgotten instances burn balance overnight | **CNY/USD Cost Ledger** splitting active vs. idle GPU waste, budget alerts & post-job `auto_shutdown` hooks |

```text
  ┌───────────────────────────────────────────────────────────┐
  │   Cloud Console Webpages (AutoDL / RunPod / Vast.ai ...)  │
  │   [Browser Extension MV3] ──► Shadow-DOM In-Page Drawer   │
  └──────────────────────────────┬────────────────────────────┘
                                 │ X-Octopus-Token (127.0.0.1:27182)
                                 ▼
  ┌───────────────────────────────────────────────────────────┐
  │            Antigravity IDE  ×  Octopus Plugin             │
  │  • Side-Pane MCP App UI (ui://octopus/dashboard.html)     │
  │  • FastMCP Server (25+ tools) + BridgeServer + CostLedger │
  │  • Skills (octopus-compute / octopus-credentials) + Rules │
  └───┬──────────────┬──────────────┬──────────────┬──────────┘
      │              │              │              │
      ▼              ▼              ▼              ▼
 [Direct SSH]  [GPU Rentals]  [Slurm Login]  [WebDAV / 网盘]
 ~/.ssh/config AutoDL/RunPod  sinfo/sbatch   Jianguoyun/AList
 ProxyJump/Mux Vast.ai/Lambda squeue/sacct   rclone/S3/OSS
```

---

## ✨ Quick Start

### 1. Install the Antigravity Plugin

Use Python 3.11+ with `venv`, Node.js 22+ and npm. Set `PYTHON` to select a Python interpreter for the first install.

```bash
git clone https://github.com/Phenol1145/Octopus.git
cd Octopus
./scripts/install.sh
```

The installer creates or reuses the checkout’s `.venv`, installs the Python package, checks that the server imports, then runs `npm ci` and builds the dashboard. Only after these steps succeed does it link the checkout at `~/.gemini/config/plugins/octopus`. An existing regular file or directory there is preserved and installation stops. Keep the checkout in place.

Open **Octopus Compute** from the Side Pane `+` menu or invoke `octopus_dashboard`. Before upgrading, review any nodes with `auto_shutdown_on_idle` already enabled. The running MCP server now actively monitors those nodes.

### 2. Install & Pair the Browser Companion (Chrome / Edge / Arc / Brave)

1. Open `chrome://extensions`, toggle **Developer mode**, click **Load unpacked**, and select [`browser-extension/`](browser-extension/).
2. Copy your local pairing token from the **Octopus Compute** side-pane (`工具` → `显示配对码`) or run the CLI locally with the **same data directory** used by the host. Set `PLUGIN_DATA` to that directory first. Keep the code out of chat.
   ```bash
   ./bin/octopus-mcp --data-dir "${PLUGIN_DATA:?Set PLUGIN_DATA to the host data directory}" --print-bridge-token
   ```
3. Visit your **AutoDL / RunPod / Vast.ai / Featurize** instance console — Octopus automatically highlights detected SSH instances with **`🐙 导入 Octopus`**. Click it to set password, hourly price, budget cap, and start billing **without leaving the webpage**.

---

## What Octopus Can Do

| Domain | MCP Tools | Highlights |
| :--- | :--- | :--- |
| **Interactive Side-Pane UI** | `octopus_dashboard` | Provider-grouped collapsible fleet cards, dynamic per-provider forms, GPU VRAM/utilization bars, job logs, CNY/USD burn rate & CSV export (`aux_pane` & `global`) |
| **Provider Templates** | `octopus_provider_list`, `octopus_provider_upsert`, `octopus_provider_remove`, `octopus_provider_apply` | Built-in (`autodl`, `runpod`, `vastai`, `featurize`, `matpool`, `lambda`, `slurm`, `custom`) + custom providers (`host_patterns`, shared ProxyJump/SSH keys, `provider_budget_limit` & batch sync) |
| **Node Pool & SSH Config** | `octopus_add_node`, `octopus_import_ssh_config`, `octopus_list_nodes`, `octopus_remove_node`, `octopus_bridge_info` | Auto-inherits matched `ProviderProfile` defaults; parses rental SSH strings, `~/.ssh/config`, `ProxyJump`, `ControlMaster` multiplexing |
| **GPU Probe & Lifecycle** | `octopus_probe_gpus`, `octopus_shutdown_node` | Single-roundtrip `nvidia-smi` + CPU/RAM/disk probe, automatic idle GPU picker (`pick_idle_gpus`), idle-burn alerts & shutdown hooks |
| **Parallel Exec & Tunnels** | `octopus_exec`, `octopus_exec_parallel`, `octopus_tunnel` | Broadcast or per-node command fan-out; detached local port forwarding (`localhost:6006 -> remote:6006`) for TensorBoard/Jupyter |
| **Detached Background Jobs** | `octopus_launch_job`, `octopus_launch_parallel_jobs`, `octopus_job_status`, `octopus_job_logs`, `octopus_stop_job` | `tmux` primary + `nohup` container fallback, `CUDA_VISIBLE_DEVICES` binding, exit-code capture, optional post-run `auto_shutdown` |
| **Slurm Cluster Scheduling** | `octopus_slurm_partitions`, `octopus_slurm_submit`, `octopus_slurm_queue`, `octopus_slurm_cancel`, `octopus_slurm_accounting` | Generates `#SBATCH` scripts (`--gres=gpu:...`), parses `sinfo`, `sbatch`, `squeue`, `scancel`, and `sacct` `AllocTRES` GPU allocations |
| **Rsync & WebDAV / 网盘** | `octopus_sync`, `octopus_storage_add`, `octopus_storage_list`, `octopus_webdav_list`, `octopus_webdav_transfer`, `octopus_rclone_transfer` | Incremental `rsync` (with `tar`-over-`ssh` fallback); zero-dependency remote WebDAV streaming & `rclone` cloud-drive transfers |
| **Cost Accounting Ledger** | `octopus_cost_estimate`, `octopus_cost_start`, `octopus_cost_stop`, `octopus_cost_summary`, `octopus_cost_export` | Reference rates for `RTX 4090`, `A100`, `H100`, `H20`, `L40S`, etc.; tracks active vs. idle cost, stopped-storage fees, budget alerts & CSV/JSON export |

---

## Monitor training jobs

Octopus opens on **任务**. The first view uses the saved job list while status checks run. Active and unreachable jobs appear above the three most recent finished jobs. Expand the history for older runs.

- While the monitor is visible it checks running and unknown detached jobs every 10 seconds after the previous update. An open log follows the last 80 lines. Pause updates with **暂停** or switch views. Returning to the monitor resumes automatic updates unless paused.
- If a node is unreachable, its job remains visible with an unknown status. A failed refresh keeps the last snapshot and retries after 20 seconds. Reading metrics never runs idle or shutdown actions.
- **新建任务** opens a separate form for a direct SSH node. Choose a node, enter a command, optionally select GPU IDs, then select **立即运行** to launch a remote job and return to monitoring. **新建节点** opens a separate setup page and preserves the task draft. Slurm submissions and queue queries continue to use the Slurm tools.

### Live metrics for direct SSH jobs

Switch between **利用率**, **显存**, **Loss** and **费用** to inspect the last ten minutes of samples collected in the open panel. Select a GPU row to isolate its curve and select it again to restore all cards. Hover, tap or use the arrow keys on a plot to inspect a sample. Gaps indicate missing data or a pause. Closing the panel clears its history.

- Octopus runs one read-only `nvidia-smi` query per active node per poll over SSH. Utilization and memory describe the whole physical GPU, including other processes. Jobs without an explicit GPU list show every visible card on the node. No additional port or daemon is required.
- The server reads up to 80 lines and 64 KiB from each active job's stdout. It recognizes common step, epoch, tqdm and loss fields. For predictable results, periodically print a flushed line such as `{"step": 6060, "total_steps": 10000, "loss": 0.5476}` from rank zero. Unknown totals and unavailable readings stay blank. Only the log you open is sent to the panel.
- Costs use local billing sessions during the run. Shared or unassigned sessions show the node's charges for that interval (**节点同期费用**). When no session covers the job, a configured rate and known billable quantity may provide an estimate (**预估费用**). Check the provider invoice for actual charges.

### Manage GPU jobs from ChatGPT

The ChatGPT MCP server lets the model list direct nodes, inspect each GPU, query job status and summarize charges. The read-only dashboard is a separate view of the same data. In local management mode, ChatGPT can also request a training run or stop a specific job. The server does not register arbitrary shell commands, instance provisioning, credential access, raw log downloads or shutdown tools. It never starts the lifecycle manager or the browser bridge.

Build the UI and package the server using Python 3.11+ and Node 22. The zipapp needs the Python environment's MCP dependency. Keep both at stable paths.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
npm ci --prefix ui
npm run build --prefix ui
.venv/bin/python scripts/build_chatgpt.py dist/Octopus-ChatGPT.pyz
codex mcp add octopus -- "$PWD/.venv/bin/python" -I "$PWD/dist/Octopus-ChatGPT.pyz" --data-dir "/absolute/path/to/octopus-data" --manage
```

Use your existing directory containing `jobs.json` and `nodes.json`. Omit `--manage` to disable writes. To try synthetic four-GPU data without reading local records or contacting nodes, replace both `--data-dir ...` and `--manage` with `--demo`. In [ChatGPT desktop MCP settings](https://learn.chatgpt.com/docs/extend/mcp), restart the server if needed. In a new local conversation try “用 Octopus 列出节点并按卡比较可用显存” or “打开 Octopus 训练监控面板”. Use `codex mcp remove octopus` to unregister it.

| Tool | Scope |
|---|---|
| `octopus_list_nodes`, `octopus_cost_summary` | Read the local registry and ledger. Colab compute units (CU) stay separate from currency totals. |
| `octopus_probe_gpus`, `octopus_job_status` | Query existing direct nodes. Unknown status does not establish availability. |
| `octopus_launch_job` | Start a Python script already present under the configured working directory. Pass individual arguments and explicit GPU indices. Multiple GPUs use torchrun. Only run trusted scripts and keep secrets out of arguments. |
| `octopus_stop_job` | Check the job and process identity, request termination and verify status. Stopping a job leaves the instance running. |
| `octopus_dashboard`, `octopus_monitor_refresh` | Open the read-only widget and refresh it while visible. |

Every launch or stop requests an MCP confirmation form. The operation requires an accepted form with its confirmation field checked. Unsupported clients, cancellations and declines leave the job untouched. ChatGPT receives per-process aliases, configured rates, device measurements, job status, timestamps and cost estimates. Original identifiers, logs, addresses, credentials and saved launch commands stay local. A rate estimate is not a provider invoice.

Ordinary SSH targets require verified host keys. Avoid provisioning hooks in SSH configuration. For Colab, configure `provider=colab` with the existing session name as `ssh_config_alias` and install a Colab CLI supporting `colab ssh -s NAME -- CMD`. The connector uses existing-session command mode only. The usual Colab SSH proxy can allocate a missing runtime even during a status check, so the connector never falls back to it.

Desktop registration uses stdio and is shared with the local Codex host. ChatGPT web requires separate setup. For private read-only testing, `--http` serves Streamable HTTP on `http://127.0.0.1:8787/mcp` and rejects `--manage`. This listener has no application authentication. Use a trusted machine and an access-controlled [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels). Never publish this endpoint or the full management server on the public internet.

## Shutdown and billing

- **Local tracking** estimates cost. Stopping a tracking session leaves the cloud instance running. Check your provider console for actual charges and release status.
- **Manual shutdown** runs the configured remote command and any local release hook. Failed, timed-out or missing actions leave tracking unchanged. A successful command only confirms that the command returned zero. Use `octopus_cost_stop` for a ledger-only change.
- **Idle shutdown** is opt-in for direct GPU nodes. The MCP server probes eligible nodes on startup and waits 30 seconds between monitoring cycles. Closing the server stops monitoring. Missing GPU data, a changed GPU set, a gap over two minutes or active Octopus work resets the idle window. Slurm login nodes are excluded. A failed attempt requires attention. Check the provider before retrying. Successful idle shutdown switches to the configured storage rate if one exists.
- **Post-job shutdown** runs remotely, even if the client disconnects. The finishing job must succeed and request `auto_shutdown`. Unfinished Octopus jobs in the same remote home, pending batch peers and uncertain job records block the command. A detached command cannot update the local ledger while disconnected. Verify release before closing its tracking session.
- Use automatic shutdown only on dedicated nodes. Other accounts and work started outside Octopus may be invisible. Wait for checkpoint transfers to finish before enabling post-job shutdown.

## Browser Companion Extension

Located in [`browser-extension/`](browser-extension/), the Manifest V3 companion eliminates context-switching between cloud consoles and Antigravity:

- **Automatic DOM Sniffing**: Recognizes SSH commands, GPU models/counts (`RTX 4090 * 1`, `2 * A800-80GB`), and hourly prices (`￥2.48/时`, `$2.89/hr`) on AutoDL, RunPod, Vast.ai, Featurize, Matpool, and Lambda (plus on-demand active-tab scanning on any webpage from the popup).
- **Shadow-DOM In-Page Drawer**: Isolated styles (`attachShadow`) let you configure `node_id`, password, `/root/autodl-tmp` workdir, budget cap, idle auto-shutdown, and billing session start/stop right inside the provider tab.
- **MV3 Service-Worker Loopback Security**: All requests route through `background.js` -> `http://127.0.0.1:27182` authenticated via constant-time `X-Octopus-Token` verification. Passwords go straight to local `~/.env` (`0600`) and never enter `nodes.json` or LLM prompts.

---

## Architecture

```text
Octopus/
├── plugin.json                  # Antigravity plugin manifest
├── mcp_config.json              # Launches bin/octopus-mcp with ${PLUGIN_DATA}
├── bin/octopus-mcp              # FastMCP stdio launcher
├── assets/logo.png              # 512x512 transparent plugin icon
├── octopus/                     # Python 3.11+ core engine
│   ├── models.py                # Shared dataclasses (ComputeNode, ProviderProfile, CostPolicy, ...)
│   ├── providers.py             # Built-in & custom ProviderProfile registry, host_patterns & batch propagation
│   ├── ssh_parser.py            # Rental SSH string & ~/.ssh/config parser
│   ├── registry.py              # Atomic nodes.json registry
│   ├── transport.py             # Async SSH runner, 0700 SSH_ASKPASS, parallel fan-out & tunnels
│   ├── telemetry.py             # nvidia-smi probe parser, idle GPU picker & lifecycle evaluator
│   ├── lifecycle.py             # Idle monitoring, guarded shutdown and billing transitions
│   ├── cost.py                  # GPU price catalog, CNY/USD CostLedger, active/idle split & CSV export
│   ├── jobs.py                  # Detached tmux/nohup job manager & parallel ablation launcher
│   ├── slurm.py                 # #SBATCH generator & sinfo/sbatch/squeue/scancel/sacct client
│   ├── sync.py                  # Incremental rsync with tar-over-SSH fallback
│   ├── storage.py               # Zero-dependency stdin-auth WebDAV worker & rclone cloud-drive bridge
│   ├── bridge.py                # 127.0.0.1:27182 X-Octopus-Token HTTP bridge for Browser Companion
│   └── server.py                # FastMCP server + MCP App ui://octopus/dashboard.html resource
├── ui/                          # @modelcontextprotocol/ext-apps TypeScript Side-Pane UI
│   ├── src/app.ts               # Interactive fleet, jobs, cost calculator & storage views
│   └── dist/dashboard.html      # Self-contained single-file bundle
├── browser-extension/           # Chrome / Edge / Arc Manifest V3 extension
│   ├── manifest.json
│   ├── popup.html
│   └── src/                     # detector.mjs, background.js, content_entry.mjs -> content.js, popup.js
├── skills/                      # Disciplined agent workflows
│   ├── octopus-compute/SKILL.md
│   └── octopus-credentials/SKILL.md
├── rules/AGENTS.md              # Always-on security, parallelism & cost-hygiene guardrails
└── tests/                       # Python regression tests (Node tests in ui/tests/ and browser-extension/tests/)
```

---

## Design Philosophy

| Principle | Engineering Implementation |
| :--- | :--- |
| **1. Zero Secret Leakage** | Secrets never touch `nodes.json`, `storage.json`, `ps aux` CLI arguments, or LLM context; OpenSSH uses ephemeral `0700` `SSH_ASKPASS` helpers and remote WebDAV reads JSON credentials from encrypted `stdin`. |
| **2. Multi-Instance Parallelism First** | Fleet telemetry probes, shell commands, and multi-node ablation runs execute concurrently with bounded `asyncio.Semaphore` fan-out. |
| **3. Container-Resilient Fallbacks** | Minimal Docker GPU containers often lack `tmux` or `rsync`; Octopus transparently falls back to `nohup` + PID/exit-code wrappers and `tar -czf -` over SSH. |
| **4. Cloud-to-Node Data Gravity** | Multi-GB datasets and checkpoints stream directly between remote GPU nodes and WebDAV / `rclone` cloud drives rather than hairpinning through laptop Wi-Fi. |
| **5. Cost Accountability by Default** | Active compute spend and idle GPU waste are tracked separately per node and per project, paired with budget alerts and immediate post-job shutdown hooks. |

---

## Development

```bash
# Prepare a development checkout without linking it to Antigravity
python3 -m venv .venv
.venv/bin/python -m pip install -e . pytest
npm ci --prefix ui --include=dev --ignore-scripts
npm run build --prefix ui

# Run the service, dashboard and extension tests
.venv/bin/python -m pytest -ra
node --test ui/tests/*.test.mjs browser-extension/tests/*.test.mjs

# Rebuild Browser Companion content script bundle
node browser-extension/build.mjs
```

---

## Documentation

| Document | Description |
| :--- | :--- |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Domain specification, security model, and module boundaries |
| [docs/plans/2026-12-13-octopus-plugin.md](docs/plans/2026-12-13-octopus-plugin.md) | Step-by-step TDD implementation plan |
| [skills/octopus-compute/SKILL.md](skills/octopus-compute/SKILL.md) | Agent orchestration workflow for SSH, Slurm, WebDAV & cost hygiene |
| [skills/octopus-credentials/SKILL.md](skills/octopus-credentials/SKILL.md) | Safe `~/.env` credential verification & enrollment protocol |

---

## Roadmap

- ✅ Multi-node OpenSSH / AutoDL / RunPod / Vast.ai registry & `ControlMaster` transport
- ✅ Live `nvidia-smi` GPU telemetry, idle GPU selection & idle-burn lifecycle hooks
- ✅ Detached `tmux` / `nohup` job manager & parallel multi-node ablation launcher
- ✅ University Slurm (`sinfo` / `sbatch` / `squeue` / `scancel` / `sacct`) integration
- ✅ Zero-dependency remote WebDAV & `rclone` cloud-drive (`网盘`) direct transfer
- ✅ Multi-currency (`CNY` / `USD`) Cost Accounting Ledger & interactive Side-Pane MCP App
- ✅ Chrome / Edge Manifest V3 Browser Companion with in-page Shadow-DOM configuration drawer
- 🚧 Cloud provider native billing API reconciliation (RunPod GraphQL / Vast.ai REST / AutoDL API)
- 🚧 Automatic spot-instance preemption checkpoint recovery across heterogeneous providers

---

## License

Released under the [MIT License](LICENSE).
