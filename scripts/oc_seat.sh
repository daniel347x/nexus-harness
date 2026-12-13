#!/usr/bin/env bash
# oc_seat.sh — SEAT BASES and SEATS from WSL: the conductor's (and a lead seat's) one script. Docs: the conductor's
# seats clause (StageConfiguration required_conductor_worker_clauses) · design [ap:8X6X8D] · handles only, nothing kept
# warm: Manager-Session-066; no registry, one handle → session map: Manager-Session-068; the manifest opens with the
# snapshot map, then the SkyView, and no worker clause is passed on the command line: Manager-Session-069 ([ap:QBMHEQ]).
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh dispatch --agent sol61-xhigh \
#        --socket "[ap:S]" --program "[ap:PROG]" --no-wait   # a program WORKER, fresh, top-level (never the subagent tool);
#        --lead = a fresh LEAD SEAT, no seat base; an anthropic/* agent (opus55…, fable51…, fable52…) runs on Claude Code on Max and prints cc-…
#   bash …/oc_seat.sh create --program "[ap:PROG]" \
#        --agent sol61-xhigh --role lead --manifest-ap "[ap:M]" --label NAME   # → sb-… : HOLD IT (OpenCode agents only)
#   bash …/oc_seat.sh fork --base sb-… --socket "[ap:S]" --no-wait            # a lead seat
#   bash …/oc_seat.sh fork --base sb-… --socket "[ap:T]" --parent-seat ses_… --no-wait   # a lead forking a helper
#   bash …/oc_seat.sh wait ses_… --max 540          # exit 0 done · 2 still running
#   bash …/oc_seat.sh resume ses_… --socket "[ap:S]"   # a FOLLOW-UP to an idle seat (context checked first; exit 3 = too full)
#   bash …/oc_seat.sh list --program "[ap:PROG]"
#   bash …/oc_seat.sh quick --agent quick-opus55-high --socket "[ap:S]" --no-wait   # a Claude Code quick worker on Max (or quick-fable51-‹level› / quick-fable52-‹level›):
#        prints cc-…, which wait / info / socket / resume / cancel / resolve and --parent-seat take (exit codes 4–8: oc_seat.py)
#
# An unknown handle is refused: run the same `create` again and use the new handle. Nothing is kept warm.
# Pass the bash tool an explicit timeout (≥ 600000 ms; create renders and warms, which may take a few minutes).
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
