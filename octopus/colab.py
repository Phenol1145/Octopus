"""Recognize saved Colab nodes even when the runtime plugin is absent."""
from octopus.models import ComputeNode
from octopus.sources import require


def is_colab_cli_node(node: ComputeNode) -> bool:
    """Return True if `node` should be operated through `colab-cli` rather than OpenSSH."""
    # Legacy proxy aliases can allocate a paid runtime on an SSH connection.
    # Only the named-session transport is suitable for automated probes.
    return (node.auth_type == "colab_cli" or node.provider == "colab"
            or node.host.lower().startswith("colab://") or node.host.lower().endswith(".colab.local"))


def resolve_colab_session(node: ComputeNode) -> str:
    """Resolve the `colab-cli` session name from a `ComputeNode`."""
    host = (node.host or "").strip()
    if host.lower().startswith("colab://"):
        sess = host[len("colab://") :].strip().strip("/")
        if sess:
            return sess
    if node.ssh_config_alias:
        return node.ssh_config_alias.strip()
    if host.lower().endswith(".colab.local"):
        base = host[: -len(".colab.local")].strip()
        if base:
            return base
    if host:
        return host
    return node.node_id


async def run_colab_command(*args, **kwargs):
    return await require("colab").run_colab_command(*args, **kwargs)


async def sync_colab_files(*args, **kwargs):
    return await require("colab").sync_colab_files(*args, **kwargs)


def stop_colab_session(*args, **kwargs):
    return require("colab").stop_colab_session(*args, **kwargs)
