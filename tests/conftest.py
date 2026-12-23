"""Auto-assign group pytest markers (`functional`, `performance`, `security`) based on directory layout."""

from __future__ import annotations

from pathlib import Path
import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        parts = Path(str(item.fspath)).parts
        if "functional" in parts:
            item.add_marker(pytest.mark.functional)
        elif "performance" in parts:
            item.add_marker(pytest.mark.performance)
        elif "security" in parts:
            item.add_marker(pytest.mark.security)
