"""TDD tests for Octopus 3-group evolutionary test suite governance (functional / performance / security)."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from scripts.verify_test_groups import AuditError, verify_repository_test_groups

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_current_repository_passes_three_group_evolutionary_audit():
    report = verify_repository_test_groups(REPO_ROOT)
    assert set(report["groups"].keys()) == {"functional", "performance", "security"}
    for grp, info in report["groups"].items():
        assert info["file_count"] >= 2, f"Group {grp} must have >= 2 unit group files"
        assert info["test_count"] >= 5, f"Group {grp} must have >= 5 test functions"
    assert report["current_version_covered"] is True


def test_audit_rejects_orphan_root_test_and_missing_group_in_new_update(tmp_path: Path):
    # Setup minimal synthetic repo layout
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "octopus-compute"\nversion = "1.1.0"\n'
        '[tool.pytest.ini_options]\nmarkers = ["functional", "performance", "security"]\n',
        encoding="utf-8",
    )
    for grp in ("functional", "performance", "security"):
        d = tmp_path / "tests" / grp
        d.mkdir(parents=True)
        (d / "test_g01_base.py").write_text("def test_a(): assert True\ndef test_b(): assert True\n", encoding="utf-8")

    # Case 1: Orphan test file in tests/ root must be rejected
    orphan = tmp_path / "tests" / "test_orphan.py"
    orphan.write_text("def test_oops(): assert True\n", encoding="utf-8")
    (tmp_path / "tests" / "suite_manifest.json").write_text(
        json.dumps(
            {
                "generations": [
                    {
                        "version": "1.1.0",
                        "summary": "Update 1.1",
                        "unit_groups": {
                            "functional": ["tests/functional/test_g01_base.py"],
                            "performance": ["tests/performance/test_g01_base.py"],
                            "security": ["tests/security/test_g01_base.py"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(AuditError, match="Orphan test files"):
        verify_repository_test_groups(tmp_path)
    orphan.unlink()

    # Case 2: Update bumps version to 1.2.0 or omits 'security' unit group -> MUST fail
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "octopus-compute"\nversion = "1.2.0"\n'
        '[tool.pytest.ini_options]\nmarkers = ["functional", "performance", "security"]\n',
        encoding="utf-8",
    )
    with pytest.raises(AuditError, match="1.2.0"):
        verify_repository_test_groups(tmp_path)
