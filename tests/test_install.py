"""Exercise the shell installer and launcher without contacting package registries."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.fixture
def checkout(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "plugin checkout"
    for name in ("scripts/install.sh", "bin/octopus-mcp", "pyproject.toml"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, repo / name)
    (repo / "ui").mkdir()
    (repo / "octopus").mkdir()
    (repo / "octopus/__init__.py").touch()
    (repo / "octopus/server.py").write_text(
        "import sys, mcp.server.fastmcp\nif __name__ == '__main__': print(sys.prefix)\n"
    )

    # Only replace external package managers. Use the real venv, link and launcher.
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "pip.py").write_text(
        """import sys, sysconfig
from pathlib import Path
assert sys.argv[1] == "install" and sys.prefix != sys.base_prefix
site = Path(sysconfig.get_path("purelib"))
source = Path(sys.argv[-1])
assert (source / "pyproject.toml").is_file()
(site / "octopus.pth").write_text(str(source))
package = site / "mcp/server"
package.mkdir(parents=True, exist_ok=True)
broken = (source / "broken-sdk").exists()
(package / "fastmcp.py").write_text("raise ImportError" if broken else "")
"""
    )
    npm = tools / "npm"
    npm.write_text(
        """#!/bin/sh
set -eu
case "$1" in
    ci) mkdir -p node_modules ;;
    run) test "$2" = build && test -d node_modules || exit 1
         test ! -f fail-build
         mkdir -p dist
         echo dashboard > dist/dashboard.html ;;
    *) exit 1 ;;
esac
"""
    )
    npm.chmod(0o755)
    home = tmp_path / "home"
    target = home / ".gemini/config/plugins/octopus"
    target.parent.mkdir(parents=True)
    env = {
        "HOME": str(home), "PATH": f"{tools}:{os.environ['PATH']}",
        "PYTHON": sys.executable, "PYTHONPATH": str(tools), "PIP_NO_INDEX": "1",
    }
    return repo, target, env


@pytest.mark.parametrize("directory", [True, False])
def test_install_never_replaces_real_user_data(checkout, directory):
    repo, target, env = checkout
    if directory:
        target.mkdir()
    data = target / "settings" if directory else target
    data.write_text("keep")
    result = subprocess.run([repo / "scripts/install.sh"], env=env)
    assert result.returncode != 0
    assert data.read_text() == "keep"


def test_install_preserves_previous_link_on_setup_failure_then_retries(checkout, tmp_path):
    repo, target, env = checkout
    previous = tmp_path / "previous"
    previous.mkdir()
    target.symlink_to(previous)
    install = [repo / "scripts/install.sh"]
    for fail in (repo / "broken-sdk", repo / "ui/fail-build"):
        fail.touch()
        assert subprocess.run(install, env=env).returncode != 0
        assert target.resolve() == previous
        fail.unlink()
    for _ in range(2):
        subprocess.run(install, env=env, check=True)
        assert target.resolve() == repo
        assert (target / "ui/dist/dashboard.html").stat().st_size > 0
        prefix = subprocess.check_output([target / "bin/octopus-mcp"], cwd=tmp_path, env=env, text=True)
        assert Path(prefix.strip()).resolve() == repo / ".venv"
