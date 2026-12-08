#!/usr/bin/env bash
# oc.sh — run any oc_* script from WSL: the Manager's one entry point (an OpenCode Manager's shell is WSL).
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh view "[ap:PROG]"
#   bash …/oc.sh sessions --to-dock
#   bash …/oc.sh steer "[ap:PROG]" --file steer.md --rules
#   bash …/oc.sh                      # lists the scripts
#
# ‹name› is the script without its oc_ prefix and .py (oc_view.py → view); the full file name works too.
# Workflowy-backed commands pick a Python with fastmcp and use the Windows daemon setup (_oc_wsl_env.sh).
# Database/telemetry/search, read-only mem/seat commands and unambiguous peek-by-id reads need no Workflowy setup. Scripts keep YOUR working directory, so relative paths
# (--file steer.md) mean what you meant. On Windows, put wsl in front of this launcher.
#
# Short, uncomplicated one-line values may use --X TEXT. Words never go inside a command's
# quotes: anything longer than a short phrase, or carrying $, a backtick or a quote, goes
# through --X-file PATH, or --X-file - with a quoted heredoc (<<'EOF', text, EOF).
# Existing file-only spellings, such as steer --file, keep their names. One stdin source per command.
set -euo pipefail
_OC_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [ ! -f "$_OC_HERE/../.published-source.json" ]; then
  _oc_cmd="${1:-}"; _oc_cmd="${_oc_cmd%.py}"; _oc_cmd="${_oc_cmd#oc_}"
  _oc_refresh=0
  case "$_oc_cmd" in
    claude_restart)
      _oc_refresh=1
      for _oc_a in "${@:2}"; do
        case "$_oc_a" in
          -h|--help|--status|--status=*|--operations|--recover|--recover=*) _oc_refresh=0; break ;;
        esac
      done
      ;;
    restart)
      _oc_refresh=1
      for _oc_a in "${@:2}"; do
        case "$_oc_a" in
          -h|--help) _oc_refresh=0; break ;;
        esac
      done
      ;;
    engine)
      if [ "${2:-}" = "restart" ]; then
        _oc_refresh=1
        for _oc_a in "${@:3}"; do
          case "$_oc_a" in
            -h|--help) _oc_refresh=0; break ;;
          esac
        done
      fi
      ;;
    tripwire)
      _oc_skip=0
      _oc_help=0
      for _oc_a in "${@:2}"; do
        if [ "$_oc_skip" -eq 1 ]; then _oc_skip=0; continue; fi
        case "$_oc_a" in
          -h|--help) _oc_help=1; break ;;
          --config|--dest) _oc_skip=1 ;;
          --config=*|--dest=*|-*) ;;
          install) _oc_refresh=1 ;;
        esac
      done
      [ "$_oc_help" -eq 0 ] || _oc_refresh=0
      ;;
    memory_cap)
      _oc_help=0
      for _oc_a in "${@:2}"; do
        case "$_oc_a" in
          -h|--help) _oc_help=1; break ;;
          --install) _oc_refresh=1 ;;
        esac
      done
      [ "$_oc_help" -eq 0 ] || _oc_refresh=0
      ;;
  esac
  if [ "$_oc_refresh" -eq 1 ]; then
    exec /bin/bash "$_OC_HERE/source_entry.sh" --refresh scripts/oc.sh -- "$@"
  fi
  exec /bin/bash "$_OC_HERE/source_entry.sh" scripts/oc.sh -- "$@"
fi

if [ $# -lt 1 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
  echo "usage: bash $_OC_HERE/oc.sh ‹name› [args…]   (e.g. view, sessions, steer, launch, standing, preflight, seal, peek, search, session, shelves, seat)"
  echo "scripts:"; for f in "$_OC_HERE"/oc_*.py; do n="$(basename "$f" .py)"; echo "  ${n#oc_}"; done
  echo "  (freeze also answers as: unfreeze, frozen, pin, unpin, release)"
  echo "free text: use --X-file PATH, or --X-file - with a quoted heredoc; short uncomplicated argv values remain valid"
  echo "exceptions: self-fork title and note stay short, one line and single-quoted; caller proofs are unchanged"
  exit 2
fi

_OC_NAME="${1%.py}"; _OC_NAME="${_OC_NAME#oc_}"; shift
# The frozen state's commands share one script (MasterSpec [ap:NMAS6N] §7.1, §8.1): oc_freeze.py ‹command› …
case "$_OC_NAME" in
  freeze|unfreeze|frozen|pin|unpin|release) set -- "$_OC_NAME" "$@"; _OC_NAME=freeze ;;
esac
_OC_SCRIPT="$_OC_HERE/oc_${_OC_NAME}.py"
[ -f "$_OC_SCRIPT" ] || { echo "oc.sh: no script oc_${_OC_NAME}.py in $_OC_HERE (run oc.sh with no arguments for the list)" >&2; exit 2; }

# Recognise only complete, known peek options with exactly one --sid and no positional program.
# Unrecognised or ambiguous arguments keep the ordinary setup and argparse's existing behaviour.
_OC_FAST_PEEK=0
if [ "$_OC_NAME" = "peek" ] && (
  sid_count=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --sid)
        [ "$#" -ge 2 ] && [ -n "$2" ] && [[ "$2" != -* ]] || exit 1
        sid_count=$((sid_count + 1)); shift 2 ;;
      --sid=*)
        [ -n "${1#--sid=}" ] && [[ "${1#--sid=}" != -* ]] || exit 1
        sid_count=$((sid_count + 1)); shift ;;
      --index|--original|--regex|--full) shift ;;
      --worker|--grep|--at|--before|--after|--turns|--since|--tools|--crop)
        [ "$#" -ge 2 ] && [[ "$2" != -* ]] || exit 1
        shift 2 ;;
      --worker=*|--grep=*|--at=*|--before=*|--after=*|--turns=*|--since=*|--tools=*|--crop=*) shift ;;
      *) exit 1 ;;
    esac
  done
  [ "$sid_count" -eq 1 ]
); then
  _OC_FAST_PEEK=1
fi

# Keep the archive timer supervisor and its local notice reader available even when the archive launcher fails.
_OC_ARCHIVE_LOCAL=0
if [ "$_OC_NAME" = "archive_schedule" ] && [ "${1:-}" != "--deliver" ] && [ "${1:-}" != "--deliver-size" ]; then _OC_ARCHIVE_LOCAL=1; fi
# The size reader needs the shared SDK-equipped interpreter for the existing
# cache reader's imports, but no Workflowy environment, token or connection.
if [ "$_OC_NAME" = "wfsize" ]; then
  _OC_SIZE_PY="${OC_PY:-/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python}"
  [ -x "$_OC_SIZE_PY" ] || _OC_SIZE_PY=python3
  exec "$_OC_SIZE_PY" -X utf8 "$_OC_SCRIPT" "$@"
fi
_OC_MEMORY_LOCAL=0
# Only delivery needs the full Manager and Workflowy environment.
if [ "$_OC_NAME" = "memory_cap" ]; then
  _OC_MEMORY_LOCAL=1
  for _oc_arg; do [ "$_oc_arg" != "--deliver" ] || _OC_MEMORY_LOCAL=0; done
fi

# Read-only memory commands need no Workflowy credentials or fastmcp probe;
# search uses numpy for meaning vectors (same shared venv as wfsize, without sourcing _oc_wsl_env.sh).
_OC_FAST_MEM=0
_OC_FAST_MEM_VECTORS=0
if [ "$_OC_NAME" = "mem" ]; then
  if [ "$#" -eq 0 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    _OC_FAST_MEM=1
  elif [ "$#" -eq 2 ] && [[ "$1" != -* ]] && { [ "$2" = "-h" ] || [ "$2" = "--help" ]; }; then
    _OC_FAST_MEM=1
  else
    case "$1" in
      status|show|walk|verify) _OC_FAST_MEM=1 ;;
      search)
        _OC_FAST_MEM=1
        _OC_FAST_MEM_VECTORS=1
        ;;
    esac
  fi
fi

# Read-only seat queries, help, and non-Neon/non-socket/non-fork seat waits need no Workflowy SDK or fastmcp probe.
# Neon waits (agy-*) and wait --socket/--fork can read Workflowy via Workflowy(lightweight=True) (mcp/fastmcp),
# and start/fork/resume/report/control subcommands keep the full environment.
_OC_FAST_SEAT=0
if [ "$_OC_NAME" = "seat" ] && (
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --session)
        [ "$#" -ge 2 ] && [ -n "$2" ] && [[ "$2" != -* ]] || exit 1
        shift 2 ;;
      --session=*)
        [ -n "${1#--session=}" ] && [[ "${1#--session=}" != -* ]] || exit 1
        shift ;;
      *) break ;;
    esac
  done
  [ "$#" -eq 0 ] && exit 0
  case "$1" in
    -h|--help|info|state|socket|list|forks|fork-reads) exit 0 ;;
    wait)
      shift
      if [ "$#" -eq 1 ] && { [ "$1" = "-h" ] || [ "$1" = "--help" ]; }; then
        exit 0
      fi
      sid=""
      while [ "$#" -gt 0 ]; do
        case "$1" in
          -h|--help) exit 0 ;;
          --max|--tail)
            [ "$#" -ge 2 ] || exit 1
            shift 2 ;;
          --max=*|--tail=*) shift ;;
          --keep-others|--force|--all) shift ;;
          --socket|--socket=*|--fork|--forklift|--doorbell|--doorbell=*|-*) exit 1 ;;
          *)
            [ -z "$sid" ] || exit 1
            sid="$1"
            shift ;;
        esac
      done
      [ -n "$sid" ] || exit 1
      _sid="${sid,,}"
      while [[ "$_sid" == [[:space:]]* || "$_sid" == \"* || "$_sid" == \'* || "$_sid" == \`* ]]; do
        _sid="${_sid#?}"
      done
      case "$_sid" in
        agy-*) exit 1 ;;
      esac
      exit 0 ;;
    *)
      [ "$#" -eq 2 ] && [[ "$1" != -* ]] && { [ "$2" = "-h" ] || [ "$2" = "--help" ]; } && exit 0
      exit 1 ;;
  esac
); then
  _OC_FAST_SEAT=1
fi

# These commands use only stdlib/local modules and do not need Workflowy credentials or the fastmcp probe.
# backup and tripwire are among them on purpose: both must run when the daemon, the venvs or ~/.config are gone.
# delete_guard too: its switch must work, and a refused agent's `wait` must answer, whatever else is down.
# net_sysctl is a setup step: it must run on a machine with nothing else installed yet.
# vitals runs every minute: its stdlib Workflowy client finds the token and daemon itself, without the fastmcp probe.
if [ "$_OC_NAME" = "qrun" ] || [ "$_OC_NAME" = "telemetry" ] || [ "$_OC_NAME" = "search" ] || [ "$_OC_NAME" = "usage_db" ] || [ "$_OC_NAME" = "allocator" ] || [ "$_OC_NAME" = "prose_probe" ] || [ "$_OC_NAME" = "backup" ] || [ "$_OC_NAME" = "tripwire" ] || [ "$_OC_NAME" = "delete_guard" ] || [ "$_OC_NAME" = "net_sysctl" ] || [ "$_OC_NAME" = "vitals" ] || [ "$_OC_NAME" = "neon_switch" ] || [ "$_OC_FAST_PEEK" -eq 1 ] || [ "$_OC_FAST_MEM" -eq 1 ] || [ "$_OC_FAST_SEAT" -eq 1 ] || [ "$_OC_ARCHIVE_LOCAL" -eq 1 ] || [ "$_OC_MEMORY_LOCAL" -eq 1 ]; then
  _OC_FAST_PY="${OC_PY:-python3}"
  if [ "$_OC_NAME" = "allocator" ] && [ -z "${OC_PY:-}" ] && [ -x "$HOME/.local/share/opencode-companion/allocator-venv/bin/python" ]; then
    _OC_FAST_PY="$HOME/.local/share/opencode-companion/allocator-venv/bin/python"
  elif [ "$_OC_FAST_MEM_VECTORS" -eq 1 ] && [ -z "${OC_PY:-}" ] && [ -x "/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python" ]; then
    _OC_FAST_PY="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python"
  fi
  exec "$_OC_FAST_PY" -X utf8 "$_OC_SCRIPT" "$@"
fi

_OC_CALLER_PWD="$PWD"
source "$_OC_HERE/_oc_wsl_env.sh"   # sets PY and the Workflowy variables; it also cds to the repo root
cd "$_OC_CALLER_PWD"
exec "$PY" -X utf8 "$_OC_SCRIPT" "$@"
