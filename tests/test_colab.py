"""Unit tests for native Google Colab (`colab_cli`) transport, sync, provider defaults, and shutdown."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

from octopus.colab import is_colab_cli_node, resolve_colab_session
from octopus.models import ComputeNode
from octopus.providers import BUILTIN_PROVIDERS, ProviderRegistry
from octopus.transport import SSHTransport


class _FakeColabProc:
    def __init__(self, stdout: bytes, stderr: bytes = b"", returncode: int = 0) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self.received_stdin: bytes | None = None

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        self.received_stdin = input
        return self._stdout, self._stderr


def test_colab_builtin_provider_and_session_resolution(tmp_path: Path) -> None:
    assert "colab" in BUILTIN_PROVIDERS
    reg = ProviderRegistry(tmp_path)
    prof = reg.get_provider("colab")
    assert prof.default_auth_type == "colab_cli"
    assert prof.default_workdir == "/content"
    assert prof.default_currency == "CU"
    assert reg.match_provider_for_host("colab-gpu-1.colab.local") == "colab"
    assert reg.match_provider_for_host("colab-gpu-2") == "colab"

    n1 = ComputeNode(node_id="colab-gpu-1", host="colab-gpu-1.colab.local", auth_type="colab_cli")
    assert is_colab_cli_node(n1)
    assert resolve_colab_session(n1) == "colab-gpu-1"

    n2 = ComputeNode(node_id="c2", host="colab://exp-sess-2", auth_type="key")
    assert is_colab_cli_node(n2)
    assert resolve_colab_session(n2) == "exp-sess-2"


def test_ssh_transport_routes_colab_cli_nodes_and_decodes_output(tmp_path: Path) -> None:
    captured_procs: list[_FakeColabProc] = []

    def fake_runner(*argv: Any, **kwargs: Any) -> _FakeColabProc:
        res_payload = {
            "ec": 0,
            "out": base64.b64encode(b"Tesla T4, 15360 MiB\n").decode("ascii"),
            "err": base64.b64encode(b"").decode("ascii"),
            "to": False,
        }
        line = ("__OCTOPUS_COLAB_RES__" + json.dumps(res_payload) + "\n").encode("utf-8")
        p = _FakeColabProc(stdout=line)
        captured_procs.append(p)
        return p

    transport = SSHTransport(tmp_path, subprocess_runner=fake_runner)
    node = ComputeNode(
        node_id="colab-gpu-1",
        host="colab-gpu-1.colab.local",
        provider="colab",
        auth_type="colab_cli",
        workdir="/content",
    )
    res = asyncio.run(transport.run(node, "nvidia-smi", env={"CUDA_VISIBLE_DEVICES": "0"}))
    assert res.exit_code == 0
    assert "Tesla T4" in res.stdout
    assert len(captured_procs) == 1
    assert captured_procs[0].received_stdin is not None
    sent = json.loads(captured_procs[0].received_stdin.decode("utf-8"))
    assert sent["session"] == "colab-gpu-1"
    assert sent["command"] == "nvidia-smi"
    assert sent["env"] == {"CUDA_VISIBLE_DEVICES": "0"}
