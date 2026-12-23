# Changelog

All notable changes to **Octopus** (`octopus-compute`) are documented in this file.
Every release is verified by `scripts/verify_test_groups.py` against `tests/suite_manifest.json`, appending new test unit groups across **`functional`**, **`performance`**, and **`security`**.

## [1.0.0] - 2026-12-22

### Added
- **Tool-Neutral Standalone Web Console (`#12`, `#9`)**:
  - Added `./bin/octopus-web` (`octopus/web.py`) and upgraded `BridgeServer` (`octopus/bridge.py`) to serve the full Octopus interactive dashboard directly in any browser at `http://127.0.0.1:27182/`, decoupling Octopus configuration from Google Antigravity so Codex/GPT, Claude Code, Cursor, and CLI users share a first-class visual console.
  - Upgraded `ui/src/app.ts` to a dual-transport architecture that auto-detects MCP App (`@modelcontextprotocol/ext-apps`) vs. standalone HTTP (`POST /api/v1/tools/call`, `/api/v1/workspace`, `/api/v1/mcp-config`) at runtime.
  - Added 1-click **Multi-Client MCP Config Generator** (`Codex / GPT`, `Claude Code`, `Cursor`, `Antigravity`, and CLI env exports) with `public` / `private` mode presets.
  - Hardened loopback Web-UI security with `HttpOnly; SameSite=Strict` session cookies (`/auth?token=...` bootstrap + `302` token-stripping redirect), strict `Host` allowlisting against DNS rebinding, and `Origin` validation against cross-site browser CSRF.
- **Cooperative Non-Mandatory Multi-Agent Identity Isolation (`#6`, `#7`, `#10`)**:
  - Added `WorkspaceContext` (`octopus/workspace.py`), CLI flags (`--workspace-mode public|private`, `--agent-id`, `--workspace-id`), env vars (`OCTOPUS_WORKSPACE_MODE`, `OCTOPUS_AGENT_ID`, `OCTOPUS_WORKSPACE_ID`), and live MCP tool `octopus_workspace_context`.
  - Extended `ComputeNode`, `RemoteJob`, and `BillingSession` (`octopus/models.py`) with backward-compatible `owner_agent_id`, `workspace_id`, and `visibility` (`public` / `private`) fields.
  - In `private` mode, `octopus_list_nodes`, `octopus_probe_gpus`, and `octopus_job_status` hide foreign private nodes/jobs by default (`include_public` / `include_foreign` opt-in).
  - Destructive cross-agent actions (`octopus_shutdown_node`, `octopus_remove_node`, `octopus_stop_job`, `auto_shutdown`, and cross-owner node overwrite) return structured `advisory_conflict` responses when `force=False` and allow cooperative takeover when `force=True` (with interactive Web-UI takeover confirmation banner).
  - Foreign-owned or unclaimed Google Colab (`colab-cli`) sessions are strictly excluded from idle auto-shutdown sweeps.
  - Updated Chrome/Edge MV3 Browser Companion (`browser-extension/`) with `public` / `private` visibility controls, workspace metadata display, and a 1-click **打开独立 Web 控制台** popup launcher.
- **Multi-Client Coexistence & File Locking (`#8`)**:
  - Added `octopus/filelock.py` combining per-path `threading.RLock` re-entrancy with cross-process `fcntl.flock` locks across `nodes.json`, `providers.json`, `storage.json`, `cost_ledger.json`, `jobs_index.json`, and `~/.env`.
  - Added graceful `EADDRINUSE` ephemeral loopback port fallback in `BridgeServer` when multiple MCP instances run simultaneously on one workstation.
- **Cloud GitHub Actions CI & 3-Group Evolutionary Test Suites (`#13`)**:
  - Partitioned all tests into `tests/functional/` (`122` tests), `tests/performance/` (`8` tests), and `tests/security/` (`13` tests), audited by `scripts/verify_test_groups.py` and `tests/suite_manifest.json` inside `.github/workflows/ci.yml`.

## [0.2.0] - 2026-12-16

### Added
- `ProviderProfile` template registry (`autodl`, `runpod`, `vastai`, `featurize`, `matpool`, `lambda`, `colab`, `slurm`, `custom`) with wildcard `host_patterns` and batch policy propagation (`octopus_provider_*`).
- Localhost `BridgeServer` (`127.0.0.1:27182`) + Chrome/Edge Manifest V3 Browser Companion (`browser-extension/`) with in-page Shadow-DOM enrollment drawer.
- Native Google Colab (`colab-cli`) runtime integration and Compute Unit (`CU/hr`) cost accounting (`octopus_colab_*`).

## [0.1.0] - 2026-12-13

### Added
- Initial FastMCP server + Side-Pane MCP App (`ui://octopus/dashboard.html`), OpenSSH `ControlMaster` + `0700` `SSH_ASKPASS` zero-leakage secret injection, live `nvidia-smi` telemetry, detached `tmux`/`nohup` job manager, Slurm (`sinfo`/`sbatch`/`squeue`/`scancel`/`sacct`) adapter, zero-dependency remote WebDAV & `rclone` transfers, and CNY/USD `CostLedger`.
