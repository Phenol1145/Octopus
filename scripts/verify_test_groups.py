#!/usr/bin/env python3
"""Evolutionary 3-group test suite auditor for Octopus CI.

Enforces:
1. Tests are strictly partitioned into 3 groups: `tests/functional/`, `tests/performance/`, `tests/security/`.
2. Zero orphan `test_*.py` files sit directly in `tests/`.
3. `pyproject.toml` registers the `functional`, `performance`, and `security` pytest markers.
4. `tests/suite_manifest.json` records every release/update generation (including the current
   `project.version` in `pyproject.toml`), and EVERY generation appends at least one real,
   non-empty test unit group file into EACH of the 3 groups (`functional`, `performance`, `security`).
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
import sys
import tomllib
from typing import Any

REQUIRED_GROUPS = ("functional", "performance", "security")


class AuditError(RuntimeError):
    """Raised when the repository violates Octopus 3-group test governance."""


def _count_test_functions(py_file: Path) -> int:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            count += 1
    return count


def verify_repository_test_groups(repo_root: str | Path) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.exists():
        raise AuditError(f"Missing pyproject.toml at {pyproject_path}")

    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    version = str(pyproject.get("project", {}).get("version", "")).strip()
    if not version:
        raise AuditError("Missing [project].version in pyproject.toml")

    raw_markers = pyproject.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("markers", [])
    declared_markers = {re.split(r"[:\s]", str(m).strip(), maxsplit=1)[0] for m in raw_markers}
    missing_markers = set(REQUIRED_GROUPS) - declared_markers
    if missing_markers:
        raise AuditError(f"pyproject.toml missing required pytest markers: {sorted(missing_markers)}")

    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        raise AuditError(f"Missing tests directory: {tests_dir}")

    orphans = sorted(p.name for p in tests_dir.glob("test_*.py"))
    if orphans:
        raise AuditError(
            f"Orphan test files found in tests/ root (must live under functional/performance/security): {orphans}"
        )

    group_stats: dict[str, dict[str, Any]] = {}
    for grp in REQUIRED_GROUPS:
        gdir = tests_dir / grp
        if not gdir.is_dir():
            raise AuditError(f"Missing required test group directory: tests/{grp}/")
        files = sorted(gdir.glob("test_*.py"))
        if not files:
            raise AuditError(f"Test group directory tests/{grp}/ has zero test_*.py files")
        file_counts = {f.relative_to(root).as_posix(): _count_test_functions(f) for f in files}
        empty_files = [k for k, c in file_counts.items() if c == 0]
        if empty_files:
            raise AuditError(f"Empty test unit files with 0 test_* functions: {empty_files}")
        group_stats[grp] = {
            "file_count": len(files),
            "test_count": sum(file_counts.values()),
            "files": file_counts,
        }

    manifest_path = tests_dir / "suite_manifest.json"
    if not manifest_path.exists():
        raise AuditError("Missing tests/suite_manifest.json evolutionary test ledger")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    generations = manifest.get("generations")
    if not isinstance(generations, list) or not generations:
        raise AuditError("tests/suite_manifest.json must contain a non-empty 'generations' list")

    seen_versions: set[str] = set()
    seen_files_per_group: dict[str, set[str]] = {g: set() for g in REQUIRED_GROUPS}

    for idx, gen in enumerate(generations):
        g_ver = str(gen.get("version", "")).strip()
        if not g_ver:
            raise AuditError(f"Generation index {idx} missing 'version'")
        if g_ver in seen_versions:
            raise AuditError(f"Duplicate generation version '{g_ver}' in suite_manifest.json")
        seen_versions.add(g_ver)

        ug = gen.get("unit_groups")
        if not isinstance(ug, dict):
            raise AuditError(f"Generation '{g_ver}' missing 'unit_groups' mapping")

        for grp in REQUIRED_GROUPS:
            paths = ug.get(grp)
            if not isinstance(paths, list) or not paths:
                raise AuditError(
                    f"Generation '{g_ver}' failed evolutionary rule: must append >= 1 unit group in '{grp}'"
                )
            for rel_p in paths:
                norm_p = str(rel_p).strip()
                expected_prefix = f"tests/{grp}/"
                if not norm_p.startswith(expected_prefix):
                    raise AuditError(f"Generation '{g_ver}' path '{norm_p}' must start with '{expected_prefix}'")
                if norm_p in seen_files_per_group[grp]:
                    raise AuditError(
                        f"Generation '{g_ver}' reused old unit file '{norm_p}' instead of appending a new unit group"
                    )
                full_p = root / norm_p
                if not full_p.is_file():
                    raise AuditError(f"Generation '{g_ver}' references non-existent file '{norm_p}'")
                if _count_test_functions(full_p) < 2:
                    raise AuditError(f"Unit group '{norm_p}' in generation '{g_ver}' must define >= 2 test cases")
                seen_files_per_group[grp].add(norm_p)

    if version not in seen_versions:
        raise AuditError(
            f"Current package version '{version}' has no registered 3-group test generation in tests/suite_manifest.json! "
            "Every update MUST append new test unit groups to functional, performance, and security."
        )

    return {
        "package_version": version,
        "generations_verified": len(generations),
        "current_version_covered": True,
        "groups": group_stats,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Octopus 3-group evolutionary test suites")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args(argv)
    try:
        report = verify_repository_test_groups(args.repo_root)
    except AuditError as exc:
        print(f"[AUDIT FAILED] {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
