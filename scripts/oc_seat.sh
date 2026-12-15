#!/usr/bin/env bash
# oc_seat.sh — thin WSL wrapper that invokes scripts/oc_seat.py with the launcher receipt transport flag.
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh dispatch --agent sol61-xhigh \
#        --socket "[ap:S]" --program "[ap:PROG]" --no-wait
#   bash …/oc_seat.sh create --program "[ap:PROG]" --agent sol61-xhigh --role lead --manifest-ap "[ap:M]"
#   bash …/oc_seat.sh fork --base <session-id> --socket "[ap:S]" --no-wait
#   bash …/oc_seat.sh fork --self --return "[ap:OUTPUT]" --note "..." [--before <msgID>] [--override-context]
#   bash …/oc_seat.sh quick --agent quick-opus55-high --socket "[ap:S]" --no-wait
#   bash …/oc_seat.sh quick --fork-self --title "..." [--before <msgID>] [--override-context]
#   bash …/oc_seat.sh resume <session-id> --model <provider/model> --variant <level> [--follow-up]
#   bash …/oc_seat.sh state|info|cancel|close|list|socket|forks|resolve|report …
set -euo pipefail
_BOUND_SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
OPC_PRELUDE_SCRIPT=scripts/oc_seat.sh
OPC_PRELUDE_REFRESH=0
OPC_PRELUDE_SKIP=0
if [ -f "$_BOUND_SCRIPTS/_published_source_prelude.sh" ]; then
  source "$_BOUND_SCRIPTS/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$_BOUND_SCRIPTS/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$_BOUND_SCRIPTS/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi
# Contract C v2: --receipt-file PATH is a launcher-level transport flag, never a producer argument.
_oc_receipt_file=""
_oc_kept=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --) _oc_kept+=("$@"); break ;;
    --receipt-file)
      if [ "$#" -lt 2 ] || [ -z "$2" ]; then echo "oc_seat.sh: --receipt-file needs a path" >&2; exit 2; fi
      _oc_receipt_file="$2"; shift 2 ;;
    --receipt-file=*)
      _oc_receipt_file="${1#--receipt-file=}"
      if [ -z "$_oc_receipt_file" ]; then echo "oc_seat.sh: --receipt-file needs a path" >&2; exit 2; fi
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
source "$_BOUND_SCRIPTS/_oc_wsl_env.sh"
exec "$PY" -X utf8 "$_BOUND_SCRIPTS/oc_seat.py" "$@"
