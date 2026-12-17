#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PLUGINS_DIR="${HOME}/.gemini/config/plugins"
TARGET_DIR="${PLUGINS_DIR}/octopus"
VENV="${REPO_ROOT}/.venv"

if [[ -e "$TARGET_DIR" && ! -L "$TARGET_DIR" ]]; then
  echo "Refusing to overwrite $TARGET_DIR. Move it aside before installing." >&2
  exit 1
fi

if ! command -v npm >/dev/null; then
  echo "Install Node.js and npm to build the Octopus dashboard." >&2
  exit 1
fi

if [[ ! -e "$VENV" ]]; then
  python="${PYTHON:-python3}"
  if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "Set PYTHON to a Python 3.11+ interpreter with venv support." >&2
    exit 1
  fi
  "$python" -m venv "$VENV"
fi
if [[ ! -f "$VENV/pyvenv.cfg" ]] || ! "$VENV/bin/python" -c \
  'import sys; sys.exit(sys.prefix == sys.base_prefix or sys.version_info < (3, 11))'; then
  echo "Expected a Python 3.11+ virtual environment at $VENV. Move it aside to reinstall." >&2
  exit 1
fi
"$VENV/bin/python" -m pip install --disable-pip-version-check -e "$REPO_ROOT"
"$VENV/bin/python" -I -c 'import octopus.server'
(
  cd "$REPO_ROOT/ui"
  npm ci --include=dev --ignore-scripts --no-audit --no-fund
  npm run build
  test -s dist/dashboard.html
)
chmod +x "${REPO_ROOT}/bin/octopus-mcp"

# Publish last. Rename a staged link on the same filesystem so a failed
# installation never unlinks the previous checkout.
"$VENV/bin/python" - "$REPO_ROOT" "$TARGET_DIR" <<'PY'
from pathlib import Path
import sys
import tempfile

root, target = map(Path, sys.argv[1:])
target.parent.mkdir(parents=True, exist_ok=True)
if target.is_symlink():
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / "octopus"
        staged.symlink_to(root)
        staged.replace(target)
else:
    target.symlink_to(root)
PY

echo "Installed Octopus plugin -> ${TARGET_DIR} (linked to ${REPO_ROOT})"
