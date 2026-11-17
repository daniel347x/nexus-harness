#!/usr/bin/env bash
# Run pytest with the MCP and allocator dependencies and private, short ext4 temp paths.
# Paths and pytest selectors are relative to the caller's working directory.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TEST_VENV="$HOME/.local/share/opencode-companion/test-venv"
export PYTHONDONTWRITEBYTECODE=1

if [ "${1:-}" = "--setup" ]; then
    shift
    "${OC_PY:-python3}" -m venv --system-site-packages "$TEST_VENV"
    "$TEST_VENV/bin/python" -m pip install -r "$SCRIPT_DIR/requirements-test.txt"
    [ "$#" -gt 0 ] || exit 0
fi

missing_dependencies() {
    "$1" - <<'PY'
import importlib

required = (
    ("pytest", "pytest"),
    ("fastmcp", "fastmcp"),
    ("mcp.shared.exceptions", "mcp"),
    ("yaml", "yaml"),
    ("jsonschema", "jsonschema"),
    ("highspy", "highspy"),
    ("numpy", "numpy"),
    ("ortools.linear_solver.pywraplp", "ortools"),
)
missing = []
for module, package in required:
    try:
        importlib.import_module(module)
    except Exception:
        missing.append(package)
print(" ".join(missing))
PY
}

PY="${OC_PY:-}"
if [ -n "$PY" ]; then
    missing="$(missing_dependencies "$PY")"
else
    fallback=""
    fallback_missing=""
    for candidate in "$TEST_VENV/bin/python" \
        /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python \
        python3; do
        if ! candidate_missing="$(missing_dependencies "$candidate" 2>/dev/null)"; then
            continue
        fi
        if [ -z "$candidate_missing" ]; then
            PY="$candidate"
            missing=""
            break
        fi
        case " $candidate_missing " in
            *" pytest "*) continue ;;
        esac
        if [ -z "$fallback" ]; then
            fallback="$candidate"
            fallback_missing="$candidate_missing"
        fi
    done
    if [ -z "$PY" ]; then
        PY="$fallback"
        missing="$fallback_missing"
    fi
    if [ -z "$PY" ]; then
        echo "No Python with pytest found. Run: bash \"$SCRIPT_DIR/run_tests.sh\" --setup" >&2
        exit 3
    fi
fi
if [ -n "$missing" ]; then
    echo "Missing test dependencies in $PY: $missing; affected tests will skip or fail. Run: bash \"$SCRIPT_DIR/run_tests.sh\" --setup" >&2
fi

mkdir -p /tmp/opencode
run="$(mktemp -d /tmp/opencode/oc-tests.XXXXXX)"
trap 'rm -rf -- "$run"' EXIT
mkdir "$run/tmp"
export TMPDIR="$run/tmp"
"$PY" -m pytest -q -rs -p no:cacheprovider --basetemp="$run/pytest" "$@"
