#!/usr/bin/env bash
# oc_map_refresh.sh — refresh a Cartographer map from its successful mark to main (Unit 4 4g, U4-P15/U4-P17).
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_map_refresh.sh "<REPO_FOLDER_UUID>" \
#        --mode folder [--no-probe] [--expect-symbol NAME] [--timeout 600] [--poll 15] [--dry-run] [--no-notify]
#
# Runs from WSL (where the conductor lives). Same plumbing as oc_seat.sh / oc_self_resume.sh:
#   • selects Python via _oc_wsl_env.sh ($OC_PY, else the companion ext4 venv, else python3)
#   • Python resolves the Workflowy MCP endpoint strictly via workflowy_endpoint.endpoint() in oc_common.WorkflowyHTTP
# then hands everything to oc_map_refresh.py. A repository-root --mode folder call resolves the node via the daemon,
# plans from its fixed mark file (~/.local/state/opencode-companion/map-refresh/<root>.json) to main at launch, and
# uses one folder job (or advances the mark without a job for a .nexusignore-excluded range).
# Every refusal (including cooldown_active) exits immediately without sleeping or re-reading.
# Actual folder jobs keep their persistent git-excluded probe and sentinel check (--no-probe requires --expect-symbol).
# The mark advances ONLY when the job reports status == "completed" and the sentinel resolves (match_count >= 1).
# Exit codes:
#   0 = completed and sentinel resolved (keyed Mail.send notice sent to I-3 calling session when present)
#   2 = usage / invalid arguments (including --no-probe without --expect-symbol)
#   3 = refused (cooldown_active, overlap_conflict, coherence_barrier_active, target resolution refusal)
#   4 = failed / cancelled / corrupt mark / malformed reply
#   5 = timeout (observation budget expired; mark unchanged — poll system.job.status, do not re-fire)
#   6 = unknown launch outcome (a refresh job may be running; check system.job.status; do not re-fire)
#   7 = completed_with_warnings (warnings printed; mark unchanged)
set -euo pipefail
_BOUND_SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
OPC_PRELUDE_SCRIPT=scripts/oc_map_refresh.sh
OPC_PRELUDE_REFRESH=0
OPC_PRELUDE_SKIP=0
if [ -f "$_BOUND_SCRIPTS/_published_source_prelude.sh" ]; then
  source "$_BOUND_SCRIPTS/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$_BOUND_SCRIPTS/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$_BOUND_SCRIPTS/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi
[ $# -ge 2 ] || { echo "usage: oc_map_refresh.sh \"<FOLDER uuid>\" --mode folder [--no-probe] [--expect-symbol NAME] [--timeout S] [--poll S] [--dry-run]" >&2; exit 2; }

source "$_BOUND_SCRIPTS/_oc_wsl_env.sh"
_oc_missing="${_OC_VENV_MISSING:-0}"
unset _OC_VENV_MISSING
if [ "$_oc_missing" = "1" ]; then
  if ! "$PY" -c 'import mcp' >/dev/null 2>&1 && ! "$PY" -c 'import fastmcp' >/dev/null 2>&1; then
    echo "oc_map_refresh.sh: companion venv is not built; run: oc.sh venv build" >&2
    exit 3
  fi
fi
unset _oc_missing
exec "$PY" -X utf8 "$_BOUND_SCRIPTS/oc_map_refresh.py" "$@"
