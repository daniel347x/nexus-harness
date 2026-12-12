#!/usr/bin/env bash
# _published_source_prelude.sh — the ONE published-source prelude sourced by every production launcher shell.
#
# A launcher declares these immediately before sourcing this file (repo-relative when it names a path):
#   OPC_PRELUDE_SCRIPT=scripts/oc.sh          the entry source_entry.sh re-executes after rebinding
#   OPC_PRELUDE_REFRESH=0|1                   this invocation asks for a fetch of origin/main first
#   OPC_PRELUDE_SKIP=0|1                      this invocation is a --check/-h/--help fast path that never publishes
#   OPC_PRELUDE_EXTRA_REFRESH_REPO=<name>     optional second repository to refresh (the pane's restart)
#
# Decisions, in order:
#   • OPC_PRELUDE_SKIP=1 → continue in place; a fast path never pays for a published source.
#   • the tree's own .published-source.json says "mode": "published" and no refresh is asked → continue in place.
#   • anything else (no manifest, "checkout_local", or a requested refresh) → exec scripts/source_entry.sh,
#     which selects or materializes origin/main and re-executes the same entry with the same arguments.
#
# This file defines only _opc_* names, changes no shell options, and is sourced (never executed). A launcher
# guards the source with -f so a copy staged alone (fixtures, diagnostics) still runs; that fallback asks
# source_entry.sh --read-mode and rebinds only when the copy is not a published tree. Every real tree — a
# checkout or a materialized snapshot — carries this file beside its wrappers.
_opc_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)" || exit 1

if [ "${OPC_PRELUDE_SKIP:-0}" = "1" ]; then
  return 0
fi

if _opc_mode="$(/bin/bash "$_opc_dir/source_entry.sh" --read-mode)"; then
  :
else
  _opc_rc=$?
  echo "_published_source_prelude.sh: cannot read the published-source mode of $_opc_dir/.. (exit $_opc_rc)" >&2
  exit "$_opc_rc"
fi

if [ "$_opc_mode" = "published" ] && [ "${OPC_PRELUDE_REFRESH:-0}" != "1" ]; then
  return 0
fi

_opc_args=()
if [ "${OPC_PRELUDE_REFRESH:-0}" = "1" ]; then
  _opc_args+=(--refresh)
  if [ -n "${OPC_PRELUDE_EXTRA_REFRESH_REPO:-}" ]; then
    _opc_args+=(--refresh-repo "$OPC_PRELUDE_EXTRA_REFRESH_REPO")
  fi
fi

exec /bin/bash "$_opc_dir/source_entry.sh" ${_opc_args[@]+"${_opc_args[@]}"} \
  "${OPC_PRELUDE_SCRIPT:?OPC_PRELUDE_SCRIPT is required}" -- "$@"
