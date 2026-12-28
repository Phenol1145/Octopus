"""Source plugin discovery. Listing metadata never imports third-party code."""

from __future__ import annotations

from functools import lru_cache
from importlib import metadata, util
from pathlib import Path
import re
import sys
from types import ModuleType

GROUP = "octopus.sources.v1"
OPTIONAL = ("colab", "compshare", "slurm")
_ROOT = Path(__file__).resolve().parent.parent


class SourceError(RuntimeError):
    """Public error describing a missing or broken source, without exposing plugin output."""


def _checkout(name: str) -> Path | None:
    # Only the original checkout, never cwd, is an implicit source of bundled adapters.
    if name in OPTIONAL and (_ROOT / "bin/octopus-mcp").is_file() and (_ROOT / "pyproject.toml").is_file():
        path = _ROOT / "sources" / name / f"octopus_source_{name}.py"
        if path.is_file():
            return path
    return None


def _entries():
    entries = {}
    for ep in metadata.entry_points(group=GROUP):
        if ep.name != "ssh" and re.fullmatch("[a-z][a-z0-9_-]{0,62}", ep.name):
            entries.setdefault(ep.name, []).append(ep)
    return entries


def list_sources() -> list[dict]:
    """Expose installation state separately from vendor credentials and access."""
    entries = _entries()
    result = [dict(name="ssh", installed=True, origin="core")]
    for name in sorted(set(OPTIONAL) | entries.keys()):
        count = len(entries.get(name, []))
        if _checkout(name):
            origin = "checkout"
        elif count == 1:
            origin = "package"
        else:
            origin = "conflict" if count else "missing"
        result.append(dict(name=name, installed=origin in ("package", "checkout"), origin=origin))
    return result


@lru_cache(maxsize=64)
def require(name: str) -> ModuleType:
    """Load only the selected adapter. A broken source must never fall back to SSH."""
    path = _checkout(name)
    points = [] if path else _entries().get(name, [])
    if not path and len(points) != 1:
        if points:
            raise SourceError(f"Multiple plugins registered for {name}. Resolve the conflict first.")
        if name in OPTIONAL:
            raise SourceError(f"Missing octopus-source-{name}. Install sources/{name} alongside octopus-cli.")
        raise SourceError("Source plugin not installed. See octopus-cli source list.")
    module_name = f"_octopus_checkout_{name}"
    try:
        if path:
            module = sys.modules.get(module_name)
            if module is None:
                spec = util.spec_from_file_location(module_name, path)
                module = util.module_from_spec(spec)
                sys.modules[spec.name] = module
                spec.loader.exec_module(module)
        else:
            module = points[0].load()
        methods = {
            "colab": ("run_colab_command", "sync_colab_files", "stop_colab_session"),
            "slurm": ("SlurmClient",),
            "compshare": (
                "status",
                "instances",
                "zones",
                "images",
                "capacity",
                "quote",
                "create",
                "stop",
                "ssh",
                "copy",
                "validate_instance_id",
            ),
        }
        if (
            module.SOURCE_API != 1
            or module.SOURCE_NAME != name
            or any(not callable(getattr(module, k, None)) for k in methods.get(name, ("run",)))
        ):
            raise ValueError("Incompatible source")
        return module
    except Exception:
        if path:
            sys.modules.pop(module_name, None)
        raise SourceError(
            f"Unable to load source {name}. Check the plugin version and dependencies."
        ) from None
