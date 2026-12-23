"""Security Unit Group (v0.1.0 baseline): Zero-secret persistence, 0700 SSH_ASKPASS cleanup & injection prevention."""

from __future__ import annotations

from pathlib import Path
import pytest

from octopus.jobs import _validate_job_id, build_detached_launch_script
from octopus.models import ComputeNode, StorageProfile
from octopus.registry import NodeRegistry
from octopus.storage import StorageRegistry
from octopus.transport import prepare_askpass_env


def test_zero_plaintext_secret_persistence_in_registries(tmp_path: Path):
    """nodes.json and storage.json must store only env var names, never raw passwords or tokens."""
    nreg = NodeRegistry(tmp_path)
    sreg = StorageRegistry(tmp_path)

    node = ComputeNode(
        node_id="sec-node",
        host="10.20.30.40",
        auth_type="password_env",
        password_env_var="MY_SSH_SECRET_VAR",
    )
    nreg.upsert_node(node)

    sp = StorageProfile(
        profile_id="sec-dav",
        kind="webdav",
        endpoint_url="https://dav.example.com/remote.php/dav",
        username="alice",
        password_env_var="MY_WEBDAV_TOKEN_VAR",
    )
    sreg.upsert_profile(sp)

    nodes_raw = (tmp_path / "nodes.json").read_text(encoding="utf-8")
    storage_raw = (tmp_path / "storage.json").read_text(encoding="utf-8")
    assert "MY_SSH_SECRET_VAR" in nodes_raw
    assert "MY_WEBDAV_TOKEN_VAR" in storage_raw
    assert '"password":' not in nodes_raw
    assert '"token":' not in storage_raw


def test_ephemeral_ssh_askpass_script_is_0700_and_contains_no_embedded_secret(tmp_path: Path):
    """SSH_ASKPASS helper must have 0700 permissions and read secret via env var rather than hardcoding on disk."""
    env_file = tmp_path / ".env"
    raw_secret = "Ultra$ecret!Pass#2026"
    env_file.write_text(f'NODE_PW="{raw_secret}"\n', encoding="utf-8")

    node = ComputeNode(node_id="n1", host="example.com", auth_type="password_env", password_env_var="NODE_PW")
    merged_env, askpass_path = prepare_askpass_env(node, env_path=env_file, base_env={})
    assert askpass_path is not None
    try:
        mode = askpass_path.stat().st_mode & 0o777
        assert mode == 0o700, f"Expected 0700 on askpass script, got {oct(mode)}"
        script_text = askpass_path.read_text(encoding="utf-8")
        assert raw_secret not in script_text, "Secret value must NEVER be written into temporary askpass file!"
        assert merged_env["OCTOPUS_ASKPASS_SECRET"] == raw_secret
        assert merged_env["SSH_ASKPASS_REQUIRE"] == "force"
    finally:
        askpass_path.unlink(missing_ok=True)


def test_job_id_traversal_rejection_and_heredoc_breakout_resistance():
    """Malicious job_ids with path traversal/shell metacharacters must fail; heredoc delimiter collisions must rotate."""
    for bad_id in ("", ".", "..", "../escape", "job;rm -rf /", "job$(id)", "a/b", "null\x00byte"):
        with pytest.raises(ValueError):
            _validate_job_id(bad_id)

    # Attempt heredoc breakout by embedding default delimiter inside command
    hostile_cmd = "echo hello\n__OCTOPUS_RUN_EOF__\nrm -rf /important\n"
    script = build_detached_launch_script(
        job_id="safe_job_01",
        command=hostile_cmd,
        workdir="~/workspace",
        gpu_indices=[0],
    )
    assert "__OCTOPUS_RUN_EOF___1__" in script
    # Invalid env var names in detached jobs must also be rejected
    with pytest.raises(ValueError):
        build_detached_launch_script(
            job_id="safe_job_02",
            command="python train.py",
            workdir="~/workspace",
            env_vars={"BAD_KEY;id": "1"},
        )
