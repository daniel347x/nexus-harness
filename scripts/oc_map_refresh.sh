#!/usr/bin/env bash
# oc_map_refresh.sh — refresh the map from its successful mark to main (P4 [ap:4DPUFC] rev 2.8, C11).
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_map_refresh.sh "<REPO_FOLDER_UUID>" \
#        --mode folder [--no-probe] [--expect-symbol NAME] [--timeout 600] [--poll 15] [--dry-run]
#
# Runs from WSL (where the conductor lives). Same plumbing as oc_seat.sh / oc_self_resume.sh:
#   • selects Python via _oc_wsl_env.sh ($OC_PY, else the companion ext4 venv, else python3)
#   • Python resolves the Workflowy dial host and broker_token lazily in oc_view._dial_host() / _token()
# then hands everything to oc_map_refresh.py. A repository-root --mode folder call plans from its successful
# refreshed_through mark to main at launch. Every mapped change uses one folder job; the live C11.2 daemon
# skips unchanged files. A .nexusignore-excluded range advances the mark with no daemon call.
# A cooldown refusal waits retry_after and re-reads the mark; another call's coverage exits 0.
# No timer, daemon or pending record is added.
# Actual folder jobs keep their persistent git-excluded probe and sentinel check. Every job keeps its keyed
# launch and summary-only status polling. Explicit subfolder calls do not advance the root mark.
# One final summary line includes mode, folder_refreshes and refreshed_through for the Conductor's record.
# Exit 0 = the slice and the resolver are current (read the line; a WARNING line is acceptable and is recorded).
# Non-zero = read the message: 2 usage · 3 refused (overlap / barrier, a cooldown without retry_after, or an explicit
# targeted call's cooldown) · 4 failed ·
# 5 timeout (the job is still running detached — poll system.job.status; do NOT launch again).
# Give the bash tool ~12 minutes so the script's own 10-minute cap fires first.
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
