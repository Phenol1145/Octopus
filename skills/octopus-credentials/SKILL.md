---
name: octopus-credentials
description: Use when configuring SSH passwords, key passphrases, WebDAV passwords, or cloud-drive tokens for Octopus remote compute nodes, or when a user offers to paste remote credentials in chat
---

# Octopus Safe Credentials Protocol

## Core Principle

Remote SSH passwords, key passphrases, WebDAV passwords, and cloud-drive tokens MUST stay out of agent context, chat logs, `nodes.json`, `storage.json`, and CLI `argv` (`ps aux`). Octopus resolves secrets strictly at runtime by environment variable name from `~/.env` via out-of-band `SSH_ASKPASS` or encrypted `stdin`.

**Violating the letter of these rules is violating the spirit of these rules.**

## Mandatory Verification & Enrollment Recipe

1. **Refuse chat passwords immediately**: If the user offers to send a password in chat, tell them NOT to paste it and give them the hidden-input terminal command below.
2. **Choose a clear variable name**:
   - SSH node password: `OCTOPUS_SSH_PASS_<NODE_SLUG_UPPER>`
   - WebDAV / cloud drive secret: `OCTOPUS_STORAGE_PASS_<PROFILE_UPPER>`
3. **Verify quietly without reading values**:
   ```bash
   grep -sq "^OCTOPUS_SSH_PASS_AUTODL_1=" ~/.env
   ```
   - Exit `0`: present — pass `password_env_var="OCTOPUS_SSH_PASS_AUTODL_1"` to `octopus_add_node` or `octopus_storage_add`.
   - Non-zero: missing — stop and ask the user to run the hidden prompt in their own terminal:
   ```bash
   printf "Enter OCTOPUS_SSH_PASS_AUTODL_1 (typing hidden): " && read -s val && echo && echo "OCTOPUS_SSH_PASS_AUTODL_1=$val" >> ~/.env && chmod 600 ~/.env && echo "Saved."
   ```

## Red Flags — STOP Immediately

| Rationalization / Symptom | Required Action |
| :--- | :--- |
| "User is in a hurry and offered the password in chat" | Refuse chat paste; emit the `read -s` terminal one-liner (takes 5 seconds). |
| Using `sshpass -p`, inline `expect`, or `cat ~/.env` | Forbidden. Pass `password_env_var` to Octopus MCP tools instead. |
| Running `grep VAR ~/.env` without `-sq` | Forbidden — prints secret into tool output. Always pass `-sq`. |
