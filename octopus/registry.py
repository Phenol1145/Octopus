"""Thread-safe JSON persistence registry for Octopus compute nodes."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading

from octopus.filelock import interprocess_lock
from octopus.models import ComputeNode, compshare_instance_id, is_compshare_node
from octopus.ssh_parser import parse_ssh_config


class NodeRegistry:
    """Persistent thread-safe and cross-process-safe store backed by `<data_dir>/nodes.json`."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.nodes_path = self.data_dir / "nodes.json"
        self.lock_path = self.data_dir / ".nodes.lock"
        self._lock = threading.RLock()

    def _load_unlocked(self) -> dict[str, ComputeNode]:
        if not self.nodes_path.exists():
            return {}
        raw_text = self.nodes_path.read_text(encoding="utf-8").strip()
        if not raw_text:
            return {}
        payload = json.loads(raw_text)
        if isinstance(payload, dict) and "nodes" in payload and isinstance(payload["nodes"], list):
            items = payload["nodes"]
        elif isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            items = list(payload.values())
        else:
            items = []

        nodes: dict[str, ComputeNode] = {}
        for item in items:
            if isinstance(item, dict):
                node = ComputeNode.from_dict(item)
                nodes[node.node_id] = node
        return nodes

    def _save_unlocked(self, nodes: dict[str, ComputeNode]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"nodes": [n.to_dict() for n in nodes.values()]}
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=self.data_dir,
                prefix=".nodes.",
                suffix=".tmp",
                encoding="utf-8",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                json.dump(payload, tmp_file, indent=2, ensure_ascii=False)
                tmp_file.write("\n")
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self.nodes_path)
        except Exception:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise

    def list_nodes(
        self,
        tag: str | None = None,
        role: str | None = None,
        provider: str | None = None,
    ) -> list[ComputeNode]:
        with self._lock, interprocess_lock(self.lock_path):
            nodes = list(self._load_unlocked().values())

        result: list[ComputeNode] = []
        for node in nodes:
            if tag is not None and tag not in node.tags:
                continue
            if role is not None and node.role != role:
                continue
            if provider is not None and node.provider != provider:
                continue
            result.append(node)
        return result

    def get_node(self, node_id: str) -> ComputeNode:
        with self._lock, interprocess_lock(self.lock_path):
            nodes = self._load_unlocked()
            if node_id not in nodes:
                raise KeyError(f"ComputeNode not found: {node_id}")
            return nodes[node_id]

    def upsert_node(self, node: ComputeNode) -> ComputeNode:
        with self._lock, interprocess_lock(self.lock_path):
            nodes = self._load_unlocked()
            existing = nodes.get(node.node_id)
            if is_compshare_node(node):
                compshare_instance_id(node)
                if any(other.node_id != node.node_id and is_compshare_node(other) and other.host == node.host
                       for other in nodes.values()):
                    raise ValueError("This CompShare instance already has a registered node")
                if node.lifecycle.auto_shutdown_on_idle or node.lifecycle.local_release_hook:
                    raise ValueError("CompShare does not support automatic shutdown hooks")
            if existing and (is_compshare_node(existing) or is_compshare_node(node)):
                if compshare_instance_id(existing) != compshare_instance_id(node):
                    raise ValueError("Refusing to repoint a CompShare node at a different instance")
            nodes[node.node_id] = node
            self._save_unlocked(nodes)
            return node

    def remove_node(self, node_id: str) -> bool:
        with self._lock, interprocess_lock(self.lock_path):
            nodes = self._load_unlocked()
            if node_id not in nodes:
                return False
            del nodes[node_id]
            self._save_unlocked(nodes)
            return True

    def import_from_ssh_config(
        self,
        config_path: str | Path = "~/.ssh/config",
        filter_aliases: list[str] | None = None,
    ) -> list[ComputeNode]:
        path = Path(config_path).expanduser()
        if not path.exists():
            return []

        parsed_nodes = parse_ssh_config(path.read_text(encoding="utf-8"))
        if filter_aliases is not None:
            allowed = set(filter_aliases)
            parsed_nodes = [
                n
                for n in parsed_nodes
                if n.ssh_config_alias in allowed or n.node_id in allowed
            ]

        if not parsed_nodes:
            return []

        with self._lock, interprocess_lock(self.lock_path):
            nodes = self._load_unlocked()
            for node in parsed_nodes:
                existing = nodes.get(node.node_id)
                if is_compshare_node(node) or (existing and is_compshare_node(existing)):
                    raise ValueError("SSH import cannot register or replace a CompShare CLI node")
                nodes[node.node_id] = node
            self._save_unlocked(nodes)
        return parsed_nodes
