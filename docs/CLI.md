# Octopus CLI and source plugins

The Python 3.11+ client targets Linux, macOS and Windows. Compute hosts run Linux with a POSIX shell.
Use the same environment for the Octopus core and its source plugins. The vendor CLIs can live in
their own environments. No installation command creates a cloud instance.

## Install only the sources you use

From a checkout, in an activated Python virtual environment, install the core and
any of the following optional packages. Run each command independently.

```sh
python -m pip install .
python -m pip install ./sources/compshare
python -m pip install ./sources/colab
python -m pip install ./sources/slurm
octopus-cli source list
octopus-cli source check compshare
```

To install directly from GitHub into a dedicated tool environment, this example selects CompShare.

```sh
uv tool install --with "git+https://github.com/Phenol1145/Octopus.git#subdirectory=sources/compshare" "git+https://github.com/Phenol1145/Octopus.git"
```

Repeat `--with` for each additional source on that command. Pin every URL to the same trusted commit
for reproducible deployments. In a pip environment, remove a plugin with
`python -m pip uninstall octopus-source-compshare`. Reinstall the same package to recover access.
Restart any long-running MCP host after changing installed plugins.

| Source | Runtime dependency | Purpose |
| --- | --- | --- |
| ssh | OpenSSH client and local SSH configuration | Direct hosts, lab machines and SSH-based rental profiles |
| compshare | [CompShare CLI](https://compshare.cn/docs/mcp-guide/cli), JSON schema v1, tested with 0.5.12 | Account inventory, quotes, create, stop, commands and single-file transfer |
| colab | Authenticated `google-colab-cli` and its Python interpreter | Existing named runtimes, jobs and file transfer |
| slurm | OpenSSH and a login host with the Slurm commands | Partitions, queue, batch submission and cancellation |

For Colab, set `OCTOPUS_COLAB_PYTHON` to the Python executable that can import `colab_cli` if detection fails.
On Windows use OpenSSH keys or aliases. POSIX password helpers, rsync and shell-based transports
may need WSL. The platform CI matrix tests package installation and local operations without cloud credentials.

`source list` reports local plugin metadata without importing the adapters. `source check` loads one
plugin to verify API compatibility. `providers` lists node templates, including templates for sources that
are currently absent. Uninstalling a plugin preserves the inventory, saved jobs and billing records.
A source checkout (including editable installation) loads the bundled connectors directly from its
own `sources/` directory for compatibility. Use a regular wheel install for independent removal.

## Shared registry

Set `OCTOPUS_DATA_DIR` or pass `--data-dir PATH` before the command to share state with an MCP server.
The default is `~/.octopus`. A client with only the legacy Antigravity node registry uses
`~/.gemini/antigravity/plugin_data/octopus`. Workspace flags are `--agent-id`, `--workspace-id`
and `--workspace-mode public|private`. Workspace ownership is cooperative. System account permissions
control access to the files and vendor accounts.

```sh
octopus-cli providers
octopus-cli node add lab ssh gpu-host
octopus-cli node add cluster slurm login-alias
octopus-cli node add notebook colab existing-session
octopus-cli node add cs compshare cpod-example
octopus-cli --json node list
octopus-cli gpu lab cs
octopus-cli gpu --all
octopus-cli cost
```

Replace the sample targets with existing aliases or IDs. Registration only writes local metadata.
For a direct hostname instead of an SSH config alias, use `--user USER` and optionally `--port PORT`.
The CLI does not overwrite an existing name. `--json` produces compact JSON. Keep global options before
the subcommand. `gpu --all` probes visible direct nodes in parallel. Nodes whose plugins are missing appear under
`skipped`. An explicit probe of such a node returns an error. A Slurm login host has separate queue and partition commands.

## CompShare / 优云智算

Install and configure the official CLI locally. Obtain a **cloud PublicKey and PrivateKey**
from [账户中心 → API 密钥](https://console.compshare.cn/uaccount/api_manage).
Use the interactive prompt. Keep the key pair out of CLI arguments, MCP inputs, logs and the repository.

```sh
uv tool install compshare-cli
compshare config --name default --activate
compshare --json config path
octopus-cli compshare status
octopus-cli compshare zones
octopus-cli compshare instances
```

`status` checks local configuration only. `zones` exercises read access. The vendor CLI resolves credentials.
The default profile file on macOS is `~/.config/compshare/config.json`. Prefer the path reported by the CLI.
The following examples use placeholder identifiers. Select a region, zone, platform image and GPU from current inventory.

```sh
octopus-cli compshare images --region REGION --zone ZONE
octopus-cli compshare capacity --region REGION --zone ZONE --gpu GPU --image IMAGE
octopus-cli compshare quote --region REGION --zone ZONE --gpu GPU --image IMAGE --count 2 --cpu 32 --memory-gib 128
octopus-cli compshare create --node train1 --region REGION --zone ZONE --gpu GPU --image IMAGE --count 2 --cpu 32 --memory-gib 128 --max-price 5.00
octopus-cli compshare stop train1
```

The last two commands are previews. Add `--yes` to authorize the specific operation.
Creation rechecks inventory and the Postpay price for **one instance**. `--count` means GPUs on that instance.
`--max-price` caps the hourly quote in CNY, with at most two decimal places. It does not cap lifetime spending.
The default disk is 100 GiB. Creation returns the ID before boot completes. Check `instances` for Running,
then probe the GPUs. A missing final price breakdown uses the preview as an estimate.
A timeout leaves an unresolved purchase marker. **Check inventory before retrying.** If an instance exists,
register it with `node add` if needed. Remove a matching `.purchase-NAME.pending` or stale `.operation-*.busy`
file from the data directory only after checking the cloud and confirming the original process has exited.

Shutdown refuses local running or unknown jobs. It closes compute billing only after verifying
the same instance reached Stopped. Check for work started outside Octopus before confirming.
Disks and images can still incur charges. No delete action is provided.
The account-wide discovery and quote tools are available in MCP under `octopus_compshare_*`.
For CompShare purchases and power-off use the CLI. The historical generic shutdown hook is disabled.

## Train and transfer

```sh
octopus-cli sync push cs train.py /workspace/train.py
octopus-cli job submit cs --gpus 0 -- python /workspace/train.py --steps 100
octopus-cli job list
octopus-cli job status JOB_ID
octopus-cli job logs JOB_ID --lines 50
octopus-cli job stop JOB_ID
octopus-cli sync pull cs result.json /workspace/result.json
octopus-cli slurm partitions cluster
octopus-cli slurm queue cluster
octopus-cli slurm submit cluster --partition gpu --gpus 2 --time 00:30:00 -- python train.py
octopus-cli slurm cancel cluster 12345
```

Add `--yes` before the standalone `--` to execute a submission. For example,
`octopus-cli job submit cs --gpus 0 --yes -- python /workspace/train.py`.
Sync, job stop and Slurm cancel also need `--yes` to act. Local paths precede remote paths in both directions.
CompShare accepts one file under `/workspace` per transfer, with a new local destination for downloads.
Job commands and logs can be stored or displayed. Never embed secrets in them.
Direct submission probes the selected GPUs and checks for conflicting local jobs. Refresh a stale
running job with `job status` before reusing a GPU. A finished process does not turn off a rented instance.
Cost totals are local estimates grouped by currency. Consult the provider for actual billing.

## Add a source

Publish a trusted Python distribution with an entry point pointing to a **module**. The core does
not scan the current directory or install packages based on registry entries. Plugins run as local code
with the permissions of the CLI. Do not install untrusted plugins.

```toml
[project.entry-points."octopus.sources.v1"]
labcloud = "octopus_source_labcloud"
```

```python
from octopus.models import CommandResult

SOURCE_API = 1
SOURCE_NAME = "labcloud"

async def run(node, command, *, timeout, env, stdin_data) -> CommandResult:
    # Resolve node.host using the local vendor client. Return the selected node ID.
    raise NotImplementedError
```

The transport receives the remote command as one string. Resolve credentials locally and suppress them
in responses. An optional `async def sync(node, local_path, remote_path, *, direction, timeout, dry_run)`
returns a dictionary with a boolean `ok` field. A missing sync hook fails closed.
Use a unique lowercase source name. Register a direct host with
`octopus-cli node add demo labcloud endpoint-id`. Duplicate entry points or incompatible APIs are rejected.
The three official packages additionally implement their provider-specific APIs.
