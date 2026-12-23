# Octopus Cloud Compute & Cost Hygiene Guardrails

When operating remote SSH servers, GPU rental containers (AutoDL, RunPod, Vast.ai, Lambda), or university Slurm clusters through Octopus:

1. **Zero Secret Leakage**:
   - Never ask the user to paste SSH passwords, private keys, WebDAV passwords, or cloud-drive tokens into chat.
   - Store all secrets exclusively in `~/.env` via hidden terminal input (`read -s`), verify presence quietly (`grep -sq "^VAR_NAME=" ~/.env`), and pass only the variable name (`password_env_var`) to Octopus tools.
2. **Detached Execution for Long Tasks**:
   - Any remote training, benchmark, or data transfer expected to run longer than 2 minutes MUST be launched via `octopus_launch_job` / `octopus_launch_parallel_jobs` (`tmux`/`nohup`) or `octopus_slurm_submit` (`sbatch`), never via blocking foreground `octopus_exec`.
3. **Direct Cloud-to-Node Data Routing**:
   - For datasets or checkpoints larger than 500 MB, prefer `octopus_webdav_transfer` or `octopus_rclone_transfer` directly on the remote compute node rather than routing traffic through the local machine.
4. **Multi-Node Parallelism & Cost Hygiene**:
   - Fan out independent ablation runs concurrently across available nodes/GPUs using `octopus_launch_parallel_jobs` or `octopus_exec_parallel`.
   - Start or bind a billing session (`octopus_cost_start` or `start_billing=True`) when running paid GPU workloads, estimate cost beforehand (`octopus_cost_estimate`), and immediately stop billing or trigger the node's shutdown/release hook (`octopus_shutdown_node` or `auto_shutdown=True`) once artifacts are pulled back.
5. **Cooperative Multi-Agent Workspace Hygiene (`public` vs `private`)**:
   - When multiple AI agents or IDE sessions (e.g., Antigravity, GPT/Codex, Claude Code, Cursor) share the same host, declare your session's workspace mode explicitly via `octopus_workspace_context(workspace_mode="private", workspace_id="<project>", agent_id="<agent>")` (or `--workspace-mode private` / `OCTOPUS_WORKSPACE_MODE=private`) so your newly allocated nodes, jobs, and billing sessions stay isolated from sibling agents.
   - Respect non-mandatory `advisory_conflict` responses on foreign-claimed nodes, jobs, or unclaimed Colab sessions: **never** pass `force=True` to shut down, remove, overwrite, or stop another agent's node/job unless the user explicitly authorizes taking over that specific resource.
