#!/usr/bin/env bash
# Run pytest with the MCP and allocator dependencies and private, short ext4 temp paths.
# Paths and pytest selectors are relative to the caller's working directory.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TEST_VENV="$HOME/.local/share/opencode-companion/test-venv"
export PYTHONDONTWRITEBYTECODE=1

if [ "${1:-}" = "--setup" ]; then
    shift
    # Build in a temporary folder beside the target, then rename into place: a call that starts
    # while the build runs keeps using the launcher's other candidates and never sees a
    # half-built venv (building in place leaves a long window where the venv exists with only
    # part of requirements-test.txt installed).
    venv_dir="$(dirname -- "$TEST_VENV")"
    mkdir -p "$venv_dir"
    build="$(mktemp -d "$venv_dir/test-venv.build.XXXXXX")"
    trap 'rm -rf -- "$build"' EXIT
    "${OC_PY:-python3}" -m venv --system-site-packages "$build"
    "$build/bin/python" -m pip install -r "$SCRIPT_DIR/requirements-test.txt"
    trap - EXIT
    old=""
    if [ -e "$TEST_VENV" ]; then
        old="$(mktemp -d "$venv_dir/test-venv.old.XXXXXX")"
        rmdir "$old"
        mv "$TEST_VENV" "$old"
    fi
    mv "$build" "$TEST_VENV"
    [ -z "$old" ] || rm -rf -- "$old"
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
# The runner already passes -q; a caller's extra -q would give pytest -qq, which drops the
# final "N failed, N passed in X s" line. Drop any caller -q/--quiet (one warning) instead.
quiet=""
args=()
for arg in "$@"; do
    case "$arg" in
        -q|--quiet) quiet=1 ;;
        *) args+=("$arg") ;;
    esac
done
if [ -n "$quiet" ]; then
    echo "run_tests.sh: dropping caller -q/--quiet; the runner already passes -q to pytest" >&2
fi
"$PY" -m pytest -q -rs -p no:cacheprovider --basetemp="$run/pytest" "${args[@]}"
