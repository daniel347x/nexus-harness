#!/usr/bin/env bash
# oc_self_resume.sh — a CONDUCTOR seats its own successor at the context threshold ([ap:Q7LJJB] · [ap:O3EZZY]).
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_self_resume.sh "[ap:PROG]" [--dry-run] [extra oc_launch flags]
#
# Runs from WSL (where the conductor lives). Wraps `oc_launch.py --self-resume`:
#   • selects Python via _oc_wsl_env.sh ($OC_PY, else the companion ext4 venv, else python3)
#   • Python resolves the Workflowy dial host and broker_token lazily in oc_view._dial_host() / _token()
#   • hands everything else to oc_launch: the newest bound registry row is the caller; it may be busy; authority, briefs
#     and model/variant default to that row's; a new row NNN+1 is written, the session created with the fixed title,
#     the fixed ignition sent ("Resuming from [ap:PROG] …"), the sid bound, and the caller's row marked stopped · handed off.
# Prints oc_launch's LAUNCHED block. Exit 0 = the successor is running. A non-zero exit does NOT prove nothing launched:
# a successor can already exist after creation, ignition or binding (including an unfinished predecessor archival), so
# reconcile it through oc_launch's existing recovery path before printing the paste line for the human ([ap:Q7LJJB]).
set -euo pipefail
_BOUND_SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
OPC_PRELUDE_SCRIPT=scripts/oc_self_resume.sh
OPC_PRELUDE_REFRESH=0
OPC_PRELUDE_SKIP=0
if [ -f "$_BOUND_SCRIPTS/_published_source_prelude.sh" ]; then
  source "$_BOUND_SCRIPTS/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$_BOUND_SCRIPTS/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$_BOUND_SCRIPTS/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi
[ $# -ge 1 ] || { echo "usage: oc_self_resume.sh \"[ap:PROG]\" [--dry-run] [oc_launch flags]" >&2; exit 2; }

source "$_BOUND_SCRIPTS/_oc_wsl_env.sh"
_oc_missing="${_OC_VENV_MISSING:-0}"
unset _OC_VENV_MISSING
if [ "$_oc_missing" = "1" ]; then
  if ! "$PY" -c 'import mcp' >/dev/null 2>&1 && ! "$PY" -c 'import fastmcp' >/dev/null 2>&1; then
    echo "oc_self_resume.sh: companion venv is not built; run: oc.sh venv build" >&2
    exit 3
  fi
fi
unset _oc_missing
exec "$PY" -X utf8 "$_BOUND_SCRIPTS/oc_launch.py" "$1" --self-resume "${@:2}"
