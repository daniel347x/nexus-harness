#!/usr/bin/env bash
# Run pytest with the script-side MCP dependencies and private, short ext4 temp paths.
# Paths and pytest selectors are relative to the caller's working directory.
set -euo pipefail

PY=""
for candidate in "${OC_PY:-}" \
    /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python \
    python3; do
    [ -n "$candidate" ] || continue
    if "$candidate" -c 'import pytest, fastmcp, yaml; from mcp.shared.exceptions import MCPError' >/dev/null 2>&1; then
        PY="$candidate"
        break
    fi
done
if [ -z "$PY" ]; then
    echo "No Python with the test dependencies found. Install scripts/requirements-test.txt in a WSL venv and set OC_PY to its Python." >&2
    exit 3
fi

mkdir -p /tmp/opencode
run="$(mktemp -d /tmp/opencode/oc-tests.XXXXXX)"
trap 'rm -rf -- "$run"' EXIT
mkdir "$run/tmp"
export TMPDIR="$run/tmp" PYTHONDONTWRITEBYTECODE=1
"$PY" -m pytest -q -p no:cacheprovider --basetemp="$run/pytest" "$@"
