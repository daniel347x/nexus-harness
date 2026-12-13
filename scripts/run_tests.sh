#!/usr/bin/env bash
# Run pytest at idle I/O priority with the MCP and allocator dependencies and private, short ext4 temp paths.
# Paths and pytest selectors are relative to the caller's working directory.
# --parallel N (opt-in): N pytest-xdist workers sharing tests by work stealing, then the exclusive group alone.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TEST_VENV="$HOME/.local/share/opencode-companion/test-venv"
export PYTHONDONTWRITEBYTECODE=1
# Clear inherited host script paths so worktree runs (including pytest-xdist workers)
# import the checkout under test rather than the primary checkout; tests may still set either locally.
unset PYTHONPATH AGY_SCRIPTS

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
export OC_TEST_ISOLATION=1
export OC_ENGINE_DIR="$run/engine-isolated"
mkdir "$run/tmp"
export TMPDIR="$run/tmp"
# The runner already passes -q; a caller's extra -q would give pytest -qq, which drops the
# final "N failed, N passed in X s" line. Drop any caller -q/--quiet (one warning) instead.
# --parallel N (opt-in) is the runner's own flag, never passed to pytest.
quiet=""
parallel=""
args=()
while [ "$#" -gt 0 ]; do
    case "$1" in
        -q|--quiet) quiet=1 ;;
        --parallel)
            if [ "$#" -lt 2 ]; then parallel="none"; else parallel="$2"; shift; fi
            ;;
        --parallel=*) parallel="${1#--parallel=}"; [ -n "$parallel" ] || parallel="none" ;;
        *) args+=("$1") ;;
    esac
    shift
done
if [ -n "$quiet" ]; then
    echo "run_tests.sh: dropping caller -q/--quiet; the runner already passes -q to pytest" >&2
fi
if [ -z "$parallel" ]; then
    ionice -c 3 "$PY" -m pytest -q -rs -p no:cacheprovider --basetemp="$run/pytest" "${args[@]}"
    exit 0
fi

# Parallel mode: pass 1 runs everything not marked `exclusive` in N pytest-xdist workers (--dist worksteal: a
# worker that frees pulls the next pending test, so one long file no longer pins a worker), each with its own
# basetemp (xdist) and TMPDIR (conftest.py); pass 2 then runs the
# exclusive group (conftest.EXCLUSIVE: timing guards, performance budgets, real-process proofs) alone and
# serially. A caller's -m expression narrows both passes. Exit: the first pass's failure, else the second's; 5 (no
# tests collected) only when neither pass collected anything.
case "$parallel" in
    *[!0-9]*) parallel=0 ;;
esac
if [ "$parallel" -lt 2 ]; then
    echo "run_tests.sh: --parallel needs a worker count of 2 or more, e.g. --parallel 4" >&2
    exit 2
fi
markexpr=""
junitxml=""
rest=()
i=0
while [ "$i" -lt "${#args[@]}" ]; do
    arg="${args[$i]}"
    case "$arg" in
        -m) i=$((i + 1)); markexpr="${args[$i]:-}" ;;
        -m*) markexpr="${arg#-m}" ;;
        --junitxml|--junit-xml) i=$((i + 1)); junitxml="${args[$i]:-}" ;;
        --junitxml=*|--junit-xml=*) junitxml="${arg#*=}" ;;
        -n|-n*|--numprocesses|--numprocesses=*|--dist|--dist=*)
            echo "run_tests.sh: --parallel sets the worker count and distribution itself; drop $arg" >&2
            exit 2
            ;;
        *) rest+=("$arg") ;;
    esac
    i=$((i + 1))
done
xdist_missing="$("$PY" - <<'PY' 2>/dev/null || echo "pytest-xdist"
import importlib

try:
    importlib.import_module("xdist")
except Exception:
    print("pytest-xdist")
PY
)"
if [ -n "$xdist_missing" ]; then
    echo "run_tests.sh: --parallel needs pytest-xdist in $PY (pinned in requirements-test.txt). Run: bash \"$SCRIPT_DIR/run_tests.sh\" --setup" >&2
    exit 3
fi
parallel_expr="not exclusive"
exclusive_expr="exclusive"
if [ -n "$markexpr" ]; then
    parallel_expr="($markexpr) and not exclusive"
    exclusive_expr="($markexpr) and exclusive"
fi
started=$SECONDS
first=0
parallel_junit=()
exclusive_junit=()
if [ -n "$junitxml" ]; then
    parallel_junit=(--junitxml="$run/junit-parallel.xml")
    exclusive_junit=(--junitxml="$run/junit-exclusive.xml")
fi
ionice -c 3 "$PY" -m pytest -q -rs -p no:cacheprovider --basetemp="$run/pytest" -n "$parallel" --dist worksteal \
    -m "$parallel_expr" "${parallel_junit[@]}" "${rest[@]}" || first=$?
first_s=$((SECONDS - started))
echo "run_tests.sh --parallel $parallel: parallel pass exit $first in ${first_s} s; the exclusive group runs alone next" >&2
started=$SECONDS
second=0
ionice -c 3 "$PY" -m pytest -q -rs -p no:cacheprovider --basetemp="$run/pytest-exclusive" -m "$exclusive_expr" "${exclusive_junit[@]}" "${rest[@]}" \
    || second=$?
second_s=$((SECONDS - started))
if [ -n "$junitxml" ]; then
    "$PY" - "$junitxml" "$run/junit-parallel.xml" "$run/junit-exclusive.xml" <<'PY'
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

combined = ET.Element("testsuites")
for source in map(Path, sys.argv[2:]):
    if source.exists():
        root = ET.parse(source).getroot()
        combined.extend([root] if root.tag == "testsuite" else root.findall("testsuite"))
destination = Path(sys.argv[1])
destination.parent.mkdir(parents=True, exist_ok=True)
ET.ElementTree(combined).write(destination, encoding="utf-8", xml_declaration=True)
PY
fi
code=0
if [ "$first" -ne 0 ] && [ "$first" -ne 5 ]; then
    code=$first
elif [ "$second" -ne 0 ] && [ "$second" -ne 5 ]; then
    code=$second
elif [ "$first" -eq 5 ] && [ "$second" -eq 5 ]; then
    code=5
fi
echo "run_tests.sh --parallel $parallel: parallel pass exit $first (${first_s} s) · exclusive pass exit $second (${second_s} s) · exit $code" >&2
exit "$code"
