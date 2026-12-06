#!/usr/bin/env bash
# source_entry.sh — thin Bash entry seam binding production launchers to published origin/main.
#
# Usage:
#   bash scripts/source_entry.sh --prepare
#   bash scripts/source_entry.sh [--refresh] [--refresh-repo workflowy-nexus-mcp-tools] [--python-isolated] <relative_entry> [-- args...]
set -euo pipefail

_DEFAULT_RUNTIME_ROOT="/var/lib/opencode-companion/runtime"
_DEFAULT_NEXUS_REPO="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools"

_RUNTIME_ROOT="$_DEFAULT_RUNTIME_ROOT"
_NEXUS_REPO="$_DEFAULT_NEXUS_REPO"
_PREPARE=0
_REFRESH=0
_REFRESH_REPO=""
_PYTHON_ISOLATED=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --prepare)
      _PREPARE=1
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
    --_runtime-root)
      if [ "$#" -lt 2 ]; then
        echo "source_entry.sh: --_runtime-root requires a path" >&2
        exit 2
      fi
      _RUNTIME_ROOT="$2"
      shift 2
      ;;
    --_nexus-repo)
      if [ "$#" -lt 2 ]; then
        echo "source_entry.sh: --_nexus-repo requires a path" >&2
        exit 2
      fi
      _NEXUS_REPO="$2"
      shift 2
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

_SE_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
_INVOKED_REPO="$(cd -- "$_SE_HERE/.." && pwd)"
_COMMON="$(git -C "$_INVOKED_REPO" rev-parse --path-format=absolute --git-common-dir)" || {
  echo "source_entry.sh: cannot resolve canonical Git repository from $_INVOKED_REPO" >&2
  exit 1
}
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
      --root "$_RUNTIME_ROOT" >/dev/null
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

unset PYTHONPATH AGY_SCRIPTS

if [ "$_PYTHON_ISOLATED" -eq 1 ]; then
  exec /usr/bin/python3 -I "$_TARGET/$_ENTRY" "$@"
fi
exec /bin/bash "$_TARGET/$_ENTRY" "$@"
