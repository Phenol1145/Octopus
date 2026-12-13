#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PLUGINS_DIR="${HOME}/.gemini/config/plugins"
TARGET_DIR="${PLUGINS_DIR}/octopus"

mkdir -p "${PLUGINS_DIR}"

if [[ -L "${TARGET_DIR}" || -e "${TARGET_DIR}" ]]; then
  rm -rf "${TARGET_DIR}"
fi

ln -s "${REPO_ROOT}" "${TARGET_DIR}"
chmod +x "${REPO_ROOT}/bin/octopus-mcp"

echo "Installed Octopus plugin -> ${TARGET_DIR} (linked to ${REPO_ROOT})"
