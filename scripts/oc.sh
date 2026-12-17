#!/usr/bin/env bash
# oc.sh — run any oc_* script from WSL: the Manager's one entry point (an OpenCode Manager's shell is WSL).
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh view "[ap:PROG]"
#   bash …/oc.sh sessions --to-dock
#   bash …/oc.sh steer "[ap:PROG]" --file steer.md --rules
#   bash …/oc.sh                      # lists the scripts
#
# ‹name› is the script without its oc_ prefix and .py (oc_view.py → view); the full file name works too.
# Workflowy-backed commands select the SDK-equipped Python without probing fastmcp at startup (_oc_wsl_env.sh);
# Python resolves the Windows daemon host and broker token lazily when a command calls Workflowy.
# Database/telemetry/search, read-only mem/seat commands and unambiguous peek-by-id reads need no Workflowy setup. Scripts keep YOUR working directory, so relative paths
# (--file steer.md) mean what you meant. On Windows, put wsl in front of this launcher.
#
# Short, uncomplicated one-line values may use --X TEXT. Words never go inside a command's
# quotes: anything longer than a short phrase, or carrying $, a backtick or a quote, goes
# through --X-file PATH, or --X-file - with a quoted heredoc (<<'EOF', text, EOF).
# Existing file-only spellings, such as steer --file, keep their names. One stdin source per command.
set -euo pipefail
_OC_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# This invocation's publication decision (the one shared prelude owns the route): a bound published snapshot
# runs in place; a checkout, a checkout_local manifest or a requested refresh re-enters through source_entry.sh.
_oc_cmd="${1:-}"; _oc_cmd="${_oc_cmd%.py}"; _oc_cmd="${_oc_cmd#oc_}"
OPC_PRELUDE_REFRESH=0
case "$_oc_cmd" in
  claude_restart)
    OPC_PRELUDE_REFRESH=1
    for _oc_a in "${@:2}"; do
      case "$_oc_a" in
        -h|--help|--status|--status=*|--operations|--recover|--recover=*) OPC_PRELUDE_REFRESH=0; break ;;
      esac
    done
    ;;
  restart)
    OPC_PRELUDE_REFRESH=1
    for _oc_a in "${@:2}"; do
      case "$_oc_a" in
        -h|--help) OPC_PRELUDE_REFRESH=0; break ;;
      esac
    done
    ;;
  engine)
    if [ "${2:-}" = "restart" ]; then
      OPC_PRELUDE_REFRESH=1
      for _oc_a in "${@:3}"; do
        case "$_oc_a" in
          -h|--help) OPC_PRELUDE_REFRESH=0; break ;;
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
        install) OPC_PRELUDE_REFRESH=1 ;;
      esac
    done
    [ "$_oc_help" -eq 0 ] || OPC_PRELUDE_REFRESH=0
    ;;
  memory_cap)
    _oc_help=0
    for _oc_a in "${@:2}"; do
      case "$_oc_a" in
        -h|--help) _oc_help=1; break ;;
        --install) OPC_PRELUDE_REFRESH=1 ;;
      esac
    done
    [ "$_oc_help" -eq 0 ] || OPC_PRELUDE_REFRESH=0
    ;;
esac
OPC_PRELUDE_SCRIPT=scripts/oc.sh
OPC_PRELUDE_SKIP=0
if [ -f "$_OC_HERE/_published_source_prelude.sh" ] && [ -f "$_OC_HERE/source_entry.sh" ]; then
  source "$_OC_HERE/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$_OC_HERE/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$_OC_HERE/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi

if [ $# -lt 1 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
  echo "usage: bash $_OC_HERE/oc.sh ‹name› [args…]   (e.g. view, sessions, steer, launch, standing, preflight, seal, peek, search, session, shelves, seat)"
  echo "scripts:"; for f in "$_OC_HERE"/oc_*.py; do n="$(basename "$f" .py)"; echo "  ${n#oc_}"; done
  echo "  (freeze also answers as: unfreeze, frozen, pin, unpin, release)"
  echo "  (ring also answers as: checkin)"
  echo "free text: use --X-file PATH, or --X-file - with a quoted heredoc; short uncomplicated argv values remain valid"
  echo "exceptions: self-fork title and note stay short, one line and single-quoted; caller proofs are unchanged"
  exit 2
fi

_OC_NAME="${1%.py}"; _OC_NAME="${_OC_NAME#oc_}"; shift
# Locked O22 check-in has one name: oc.sh checkin (no second oc.sh ring checkin alias).
if [ "$_OC_NAME" = "ring" ] && [ "${1:-}" = "checkin" ]; then
  echo "oc.sh: use 'oc.sh checkin' (not 'oc.sh ring checkin')" >&2
  exit 2
fi
# The frozen state's commands share one script (MasterSpec [ap:NMAS6N] §7.1, §8.1): oc_freeze.py ‹command› …
# O22 check-in shares oc_ring.py (07-s7:40, 11-s11:59): oc_ring.py checkin …
case "$_OC_NAME" in
  freeze|unfreeze|frozen|pin|unpin|release) set -- "$_OC_NAME" "$@"; _OC_NAME=freeze ;;
  checkin) set -- checkin "$@"; _OC_NAME=ring ;;
esac
# Contract C v2: --receipt-file PATH is a launcher-level transport flag, never a producer argument.
# Extract it here (after the shared prelude, so a source_entry.sh re-exec still sees it), pair
# OC_RECEIPT_FILE with this process as OC_RECEIPT_PID=$$ for ordinary emit_receipt callers, and forward
# the rest of the line unchanged. Without the flag both variables are unset: an inherited launcher
# destination never leaks into a child command, and emit_receipt ignores a destination paired with
# another process's PID.
_oc_receipt_file=""
_oc_kept=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --) _oc_kept+=("$@"); break ;;
    --receipt-file)
      if [ "$#" -lt 2 ] || [ -z "$2" ]; then echo "oc.sh: --receipt-file needs a path" >&2; exit 2; fi
      _oc_receipt_file="$2"; shift 2 ;;
    --receipt-file=*)
      _oc_receipt_file="${1#--receipt-file=}"
      if [ -z "$_oc_receipt_file" ]; then echo "oc.sh: --receipt-file needs a path" >&2; exit 2; fi
      shift ;;
    *) _oc_kept+=("$1"); shift ;;
  esac
done
set -- ${_oc_kept[@]+"${_oc_kept[@]}"}
if [ -n "$_oc_receipt_file" ]; then
  export OC_RECEIPT_FILE="$_oc_receipt_file" OC_RECEIPT_PID="$$"
else
  unset OC_RECEIPT_FILE OC_RECEIPT_PID
fi
_OC_SCRIPT="$_OC_HERE/oc_${_OC_NAME}.py"
if [ "$_OC_NAME" = "source" ]; then
  _OC_SCRIPT="$_OC_HERE/published_source.py"
fi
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
_OC_MEMORY_LOCAL=0
# Only delivery needs the full Manager and Workflowy environment.
if [ "$_OC_NAME" = "memory_cap" ]; then
  _OC_MEMORY_LOCAL=1
  for _oc_arg; do [ "$_oc_arg" != "--deliver" ] || _OC_MEMORY_LOCAL=0; done
fi

# Read-only memory commands (except search, which needs numpy via _oc_wsl_env.sh)
# need only system python3 and no Workflowy credentials.
_OC_FAST_MEM=0
if [ "$_OC_NAME" = "mem" ]; then
  if [ "$#" -eq 0 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    _OC_FAST_MEM=1
  elif [ "$#" -eq 2 ] && [[ "$1" != -* ]] && { [ "$2" = "-h" ] || [ "$2" = "--help" ]; }; then
    _OC_FAST_MEM=1
  else
    case "$1" in
      status|show|walk|verify) _OC_FAST_MEM=1 ;;
    esac
  fi
fi

# Read-only seat queries and help (`info`, `state`, `-h`/`--help`) need no Workflowy SDK or fastmcp probe.
# Start/fork/resume/report/control subcommands keep the full environment.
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
    -h|--help|info|state) exit 0 ;;
    *)
      [ "$#" -eq 2 ] && [[ "$1" != -* ]] && { [ "$2" = "-h" ] || [ "$2" = "--help" ]; } && exit 0
      exit 1 ;;
  esac
); then
  _OC_FAST_SEAT=1
fi

# These commands use only stdlib/local modules and do not need Workflowy credentials or the companion venv.
# backup and tripwire are among them on purpose: both must run when the daemon, the venvs or ~/.config are gone.
# delete_guard too: its switch must work, and a refused agent's `wait` must answer, whatever else is down.
# net_sysctl is a setup step: it must run on a machine with nothing else installed yet.
# venv builds and inspects the companion venv itself, so it must run on system python3 with no venv present.
# vitals runs every minute: its stdlib Workflowy client finds the token and daemon itself.
# source (published_source.py) is stdlib-only and prunes runtime trees/worktrees without needing the venv.
# engine_retention (oc_engine_retention.py) is stdlib-only and drops aged message bodies without needing the venv.
if [ "$_OC_NAME" = "qrun" ] || [ "$_OC_NAME" = "telemetry" ] || [ "$_OC_NAME" = "native" ] || [ "$_OC_NAME" = "search" ] || [ "$_OC_NAME" = "usage_db" ] || [ "$_OC_NAME" = "allocator" ] || [ "$_OC_NAME" = "prose_probe" ] || [ "$_OC_NAME" = "backup" ] || [ "$_OC_NAME" = "tripwire" ] || [ "$_OC_NAME" = "delete_guard" ] || [ "$_OC_NAME" = "net_sysctl" ] || [ "$_OC_NAME" = "venv" ] || [ "$_OC_NAME" = "vitals" ] || [ "$_OC_NAME" = "neon_switch" ] || [ "$_OC_NAME" = "source" ] || [ "$_OC_NAME" = "engine_retention" ] || [ "$_OC_FAST_PEEK" -eq 1 ] || [ "$_OC_FAST_MEM" -eq 1 ] || [ "$_OC_FAST_SEAT" -eq 1 ] || [ "$_OC_ARCHIVE_LOCAL" -eq 1 ] || [ "$_OC_MEMORY_LOCAL" -eq 1 ]; then
  _OC_FAST_PY="${OC_PY:-python3}"
  if [ "$_OC_NAME" = "allocator" ] && [ -z "${OC_PY:-}" ] && [ -x "$HOME/.local/share/opencode-companion/allocator-venv/bin/python" ]; then
    _OC_FAST_PY="$HOME/.local/share/opencode-companion/allocator-venv/bin/python"
  fi
  # W5-B.6: the CLI-only stale-build seam. An unhandled StaleBuildError becomes one stderr line and exit 75;
  # every other exception and explicit SystemExit is unchanged. No sys.excepthook is installed anywhere.
  exec "$_OC_FAST_PY" -X utf8 "$_OC_HERE/_oc_cli_run.py" "$_OC_SCRIPT" "$@"
fi

_OC_CALLER_PWD="$PWD"
_OC_KEEP_PWD=1
source "$_OC_HERE/_oc_wsl_env.sh"   # sets PY without probes or unused repo-root cd
_OC_MISSING="${_OC_VENV_MISSING:-0}"
unset _OC_KEEP_PWD _OC_VENV_MISSING
cd "$_OC_CALLER_PWD"
if [ "$_OC_MISSING" = "1" ]; then
  unset _OC_MISSING
  set +e
  (
    # This branch runs Python as a child instead of exec'ing it, so the paired receipt owner is the
    # subshell's PID, which the exec below turns into the Python process itself (via the exit-75 CLI wrapper).
    if [ -n "${OC_RECEIPT_FILE:-}" ]; then export OC_RECEIPT_PID="$BASHPID"; fi
    exec "$PY" -X utf8 "$_OC_HERE/_oc_cli_run.py" "$_OC_SCRIPT" "$@"
  )
  _oc_rc=$?
  set -e
  if [ "$_oc_rc" -ne 0 ] && [ "$_oc_rc" -ne 75 ]; then
    echo "oc.sh: companion venv is not built; run: oc.sh venv build" >&2
  fi
  exit "$_oc_rc"
fi
unset _OC_MISSING
exec "$PY" -X utf8 "$_OC_HERE/_oc_cli_run.py" "$_OC_SCRIPT" "$@"
