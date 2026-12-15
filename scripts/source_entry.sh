#!/usr/bin/env bash
# source_entry.sh — thin Bash entry seam binding production launchers to published origin/main.
#
# Usage:
#   bash scripts/source_entry.sh --prepare
#   bash scripts/source_entry.sh --read-mode      # this tree's published-source mode (published|checkout_local)
#   bash scripts/source_entry.sh [--refresh] [--refresh-repo workflowy-nexus-mcp-tools] [--python-isolated] <relative_entry> [-- args...]
set -euo pipefail

_DEFAULT_RUNTIME_ROOT="/var/lib/opencode-companion/runtime"
_DEFAULT_NEXUS_REPO="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools"

_RUNTIME_ROOT="$_DEFAULT_RUNTIME_ROOT"
_NEXUS_REPO="$_DEFAULT_NEXUS_REPO"
_PREPARE=0
_READ_MODE=0
_REFRESH=0
_REFRESH_REPO=""
_PYTHON_ISOLATED=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --prepare)
      _PREPARE=1
      shift
      ;;
    --read-mode)
      _READ_MODE=1
      shift
      ;;
    --refresh)
      _REFRESH=1
      shift
      ;;
    --refresh-repo)
      if [ "$#" -lt 2 ]; then
        echo "source_entry.sh: --refresh-repo requires a repository name" >&2
        exit 2
      fi
      _REFRESH_REPO="$2"
      shift 2
      ;;
    --python-isolated)
      _PYTHON_ISOLATED=1
      shift
      ;;
    --)
      shift
      break
      ;;
    -*)
      echo "source_entry.sh: unknown option: $1" >&2
      exit 2
      ;;
    *)
      break
      ;;
  esac
done

# This tree's explicit published-source mode, read without Python on valid canonical schema-1 manifests and
# validated fail-closed via Python on any non-canonical or malformed manifest.
_SE_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
_SE_ROOT="$(cd -- "$_SE_HERE/.." && pwd -P)"

_fast_read_mode() {
  local raw="" rest="" key="" val="" mode=""
  local seen_schema=0 seen_repo=0 seen_remote=0 seen_branch=0
  local seen_commit=0 seen_tree=0 seen_root=0 seen_checkout=0 seen_mode=0
  local ws=$' \t\r\n'
  # Read the whole file without forks; exit 0 means a NUL byte was encountered -> delegate to Python.
  if IFS= read -r -d '' raw < "$_MODE_MANIFEST"; then
    return 1
  fi
  [ -n "$raw" ] || return 1
  if [[ ! "$raw" =~ ^[${ws}]*\{(.*)\}[${ws}]*$ ]]; then
    return 1
  fi
  rest="${BASH_REMATCH[1]}"
  while :; do
    if [[ "$rest" =~ ^[${ws}]+(.*)$ ]]; then rest="${BASH_REMATCH[1]}"; fi
    if [[ "$rest" =~ ^\"(schema)\"[${ws}]*:[${ws}]*(1)([${ws},].*|[${ws}]*)$ ]]; then
      key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"; rest="${BASH_REMATCH[3]}"
      [ "$seen_schema" -eq 0 ] || return 1
      seen_schema=1
    elif [[ "$rest" =~ ^\"(repository|remote|branch|commit|tree|root|checkout|mode)\"[${ws}]*:[${ws}]*\"([^\"\\[:cntrl:]]+)\"(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"; rest="${BASH_REMATCH[3]}"
      case "$key" in
        repository) [ "$seen_repo" -eq 0 ] || return 1; seen_repo=1 ;;
        remote) [ "$seen_remote" -eq 0 ] && [ "$val" = "origin" ] || return 1; seen_remote=1 ;;
        branch) [ "$seen_branch" -eq 0 ] && [ "$val" = "main" ] || return 1; seen_branch=1 ;;
        commit) [ "$seen_commit" -eq 0 ] && [[ "$val" =~ ^[0-9a-f]{40}$ ]] || return 1; seen_commit=1 ;;
        tree) [ "$seen_tree" -eq 0 ] && [[ "$val" =~ ^[0-9a-f]{40}$ ]] || return 1; seen_tree=1 ;;
        root) [ "$seen_root" -eq 0 ] && [ "$val" = "$_SE_ROOT" ] || return 1; seen_root=1 ;;
        checkout) [ "$seen_checkout" -eq 0 ] || return 1; seen_checkout=1 ;;
        mode)
          [ "$seen_mode" -eq 0 ] || return 1
          case "$val" in
            published|checkout_local) mode="$val"; seen_mode=1 ;;
            *) return 1 ;;
          esac
          ;;
      esac
    else
      return 1
    fi
    if [[ "$rest" =~ ^[${ws}]*,(.*)$ ]]; then
      rest="${BASH_REMATCH[1]}"
      continue
    fi
    if [[ "$rest" =~ ^[${ws}]*$ ]]; then
      break
    fi
    return 1
  done
  [ "$seen_schema" -eq 1 ] && [ "$seen_repo" -eq 1 ] && [ "$seen_remote" -eq 1 ] && \
  [ "$seen_branch" -eq 1 ] && [ "$seen_commit" -eq 1 ] && [ "$seen_tree" -eq 1 ] && \
  [ "$seen_root" -eq 1 ] && [ "$seen_checkout" -eq 1 ] || return 1
  printf '%s\n' "${mode:-published}"
  return 0
}

if [ "$_READ_MODE" -eq 1 ]; then
  _MODE_MANIFEST="$_SE_ROOT/.published-source.json"
  if [ ! -e "$_MODE_MANIFEST" ] && [ ! -L "$_MODE_MANIFEST" ]; then
    printf '%s\n' checkout_local
    exit 0
  fi
  if [ ! -f "$_MODE_MANIFEST" ] || [ ! -r "$_MODE_MANIFEST" ]; then
    echo "source_entry.sh: unreadable published-source manifest: $_MODE_MANIFEST" >&2
    exit 2
  fi
  if _fast_read_mode; then
    exit 0
  fi
  /usr/bin/python3 -I - "$_SE_HERE" "$_SE_ROOT" <<'PY'
import json
from pathlib import Path
import sys

scripts_dir, repo_root_raw = sys.argv[1], sys.argv[2]
repo_root = Path(repo_root_raw).resolve()
manifest_path = repo_root / ".published-source.json"
sys.path.insert(0, scripts_dir)
try:
    import published_source as ps
except Exception as exc:
    print(f"source_entry.sh: cannot load published_source to validate {manifest_path}: {exc}", file=sys.stderr)
    raise SystemExit(2)
try:
    raw_data = json.loads(manifest_path.read_text(encoding="utf-8"))
except (OSError, ValueError) as exc:
    print(f"source_entry.sh: invalid published-source manifest at {manifest_path}: {exc}", file=sys.stderr)
    raise SystemExit(2)
if not isinstance(raw_data, dict) or type(raw_data.get("schema")) is not int or raw_data.get("schema") != ps.SCHEMA_VERSION:
    print(f"source_entry.sh: invalid schema in published-source manifest: {manifest_path}", file=sys.stderr)
    raise SystemExit(2)
try:
    ident = ps._read_manifest(repo_root, strict=True)
except ps.SourceError as exc:
    print(f"source_entry.sh: {exc}", file=sys.stderr)
    raise SystemExit(2)
if not isinstance(ident, dict):
    print(f"source_entry.sh: invalid published-source manifest: {manifest_path}", file=sys.stderr)
    raise SystemExit(2)
mode = ident.get("mode")
if not isinstance(mode, str) or mode not in ps.VALID_MODES:
    print(f"source_entry.sh: invalid published-source mode {mode!r} in {manifest_path}", file=sys.stderr)
    raise SystemExit(2)
print(mode)
PY
  exit $?
fi

# One-time user-owned runtime-store directory setup, handled before any Git lookup or materialization.
if [ "$_PREPARE" -eq 1 ]; then
  _OWNER_USER="$(id -un)"
  _OWNER_GROUP="$(id -gn)"
  if [ ! -d "$_RUNTIME_ROOT/blobs" ]; then
    if mkdir -p "$_RUNTIME_ROOT/blobs" 2>/dev/null; then
      chmod 0755 "$_RUNTIME_ROOT" "$_RUNTIME_ROOT/blobs" 2>/dev/null || true
    else
      sudo -n install -d -m 0755 "$(dirname -- "$_RUNTIME_ROOT")"
      sudo -n install -d -m 0755 -o "$_OWNER_USER" -g "$_OWNER_GROUP" "$_RUNTIME_ROOT" "$_RUNTIME_ROOT/blobs"
    fi
  elif [ ! -w "$_RUNTIME_ROOT" ] || [ ! -w "$_RUNTIME_ROOT/blobs" ]; then
    sudo -n chown "$_OWNER_USER:$_OWNER_GROUP" "$_RUNTIME_ROOT" "$_RUNTIME_ROOT/blobs"
    sudo -n chmod 0755 "$_RUNTIME_ROOT" "$_RUNTIME_ROOT/blobs"
  fi
  exit 0
fi

if [ "$#" -lt 1 ]; then
  echo "usage: source_entry.sh [--refresh] [--refresh-repo NAME] [--python-isolated] <relative_entry> [-- args...]" >&2
  exit 2
fi
_ENTRY="$1"
shift
if [ "$#" -gt 0 ] && [ "$1" = "--" ]; then
  shift
fi

case "$_ENTRY" in
  /*|*../*|..|*/..)
    echo "source_entry.sh: entry path must be repository-relative: $_ENTRY" >&2
    exit 2
    ;;
esac

_INVOKED_REPO="$_SE_ROOT"
_COMMON="$(git -C "$_INVOKED_REPO" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
if [ -z "$_COMMON" ] && [ -f "$_INVOKED_REPO/.published-source.json" ]; then
  _MANIFEST_CHECKOUT="$(/usr/bin/python3 -I - "$_SE_HERE" "$_INVOKED_REPO" <<'PY' 2>/dev/null || true
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from published_source import identity_from_file

repo_root = Path(sys.argv[2]).resolve()
ident = identity_from_file(repo_root)
if (
    isinstance(ident, dict)
    and isinstance(ident.get("root"), str)
    and Path(ident["root"]).resolve() == repo_root
    and isinstance(ident.get("checkout"), str)
    and ident["checkout"]
):
    print(ident["checkout"])
PY
)"
  if [ -n "$_MANIFEST_CHECKOUT" ] && [ -d "$_MANIFEST_CHECKOUT" ]; then
    _COMMON="$(git -C "$_MANIFEST_CHECKOUT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  fi
fi
if [ -z "$_COMMON" ]; then
  echo "source_entry.sh: cannot resolve canonical Git repository from $_INVOKED_REPO" >&2
  exit 1
fi
_CANONICAL="$(dirname -- "$_COMMON")"

if [ "$_REFRESH" -eq 1 ]; then
  git -C "$_CANONICAL" fetch --quiet origin main || {
    echo "source_entry.sh: git fetch origin main failed in $_CANONICAL; aborting without checkout fallback" >&2
    exit 1
  }
fi

_COMMIT="$(git -C "$_CANONICAL" rev-parse --verify "refs/remotes/origin/main^{commit}")" || {
  echo "source_entry.sh: refs/remotes/origin/main unavailable in $_CANONICAL" >&2
  exit 1
}
if [[ ! "$_COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
  echo "source_entry.sh: unexpected commit SHA: $_COMMIT" >&2
  exit 1
fi

_TARGET="$_RUNTIME_ROOT/opencode-companion/$_COMMIT"
if [ ! -f "$_TARGET/.published-source.json" ]; then
  git -C "$_CANONICAL" show "$_COMMIT:scripts/published_source.py" | \
    /usr/bin/python3 -I - materialize \
      --repo "$_CANONICAL" \
      --name opencode-companion \
      --commit "$_COMMIT" \
      --root "$_RUNTIME_ROOT" \
      --process-module-fd 3 \
      3< <(git -C "$_CANONICAL" show "$_COMMIT:scripts/engine/state/process.py") >/dev/null
fi

if [ -n "$_REFRESH_REPO" ]; then
  if [ "$_REFRESH_REPO" != "workflowy-nexus-mcp-tools" ]; then
    echo "source_entry.sh: unsupported --refresh-repo target: $_REFRESH_REPO" >&2
    exit 2
  fi
  git -C "$_NEXUS_REPO" fetch --quiet origin main || {
    echo "source_entry.sh: git fetch origin main failed in $_NEXUS_REPO; aborting without checkout fallback" >&2
    exit 1
  }
  _NEXUS_COMMIT="$(git -C "$_NEXUS_REPO" rev-parse --verify "refs/remotes/origin/main^{commit}")" || {
    echo "source_entry.sh: refs/remotes/origin/main unavailable in $_NEXUS_REPO" >&2
    exit 1
  }
  if [[ ! "$_NEXUS_COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
    echo "source_entry.sh: unexpected NEXUS commit SHA: $_NEXUS_COMMIT" >&2
    exit 1
  fi
  _NEXUS_TARGET="$_RUNTIME_ROOT/workflowy-nexus-mcp-tools/$_NEXUS_COMMIT"
  if [ ! -f "$_NEXUS_TARGET/.published-source.json" ]; then
    /usr/bin/python3 -I "$_TARGET/scripts/published_source.py" materialize \
      --repo "$_NEXUS_REPO" \
      --name workflowy-nexus-mcp-tools \
      --commit "$_NEXUS_COMMIT" \
      --root "$_RUNTIME_ROOT" >/dev/null
  fi
  export OPC_TARGET_NEXUS_COMMIT="$_NEXUS_COMMIT"
fi

if [ ! -f "$_TARGET/$_ENTRY" ]; then
  echo "source_entry.sh: bound entry missing in snapshot $_COMMIT: $_ENTRY" >&2
  exit 1
fi

unset PYTHONPATH AGY_SCRIPTS OPC_SOURCE_ENTERED_ROOT

if [ "$_PYTHON_ISOLATED" -eq 1 ]; then
  exec /usr/bin/python3 -I "$_TARGET/$_ENTRY" "$@"
fi
_TARGET_REAL="$(cd -- "$_TARGET" && pwd -P)"
export OPC_SOURCE_ENTERED_ROOT="$_TARGET_REAL"
exec /bin/bash "$_TARGET/$_ENTRY" "$@"
