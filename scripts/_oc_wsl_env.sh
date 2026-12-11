#!/usr/bin/env bash
# _oc_wsl_env.sh — the ONE interpreter selector for opencode-companion CLI scripts
# (sourced by oc.sh · oc_seat.sh · oc_measure.sh · oc_map_refresh.sh · oc_self_resume.sh · replay_box/box.sh).
#   • selects PY by executability without Python probes:
#       1. $OC_PY (explicit override)
#       2. realpath of ~/.local/share/opencode-companion/venv + /bin/python (so the interpreter's
#          own path names the immutable versioned build folder it runs from)
#       3. python3 (fallback; sets shell-local _OC_VENV_MISSING=1 so callers can print the
#          `oc.sh venv build` repair line on missing-package failure)
#   • Python resolves WORKFLOWY_MCP_HTTP_DIAL_HOST and broker_token lazily in
#     oc_view._dial_host() / oc_view._token() only when a command actually calls Workflowy.
#   • exports PY and cds to the canonical repo root (skipped when _OC_KEEP_PWD=1, e.g. oc.sh).
# Exit codes: 3 no Python interpreter found.
set -euo pipefail
_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

PY=""
_OC_VENV_MISSING=0

if [ -n "${OC_PY:-}" ]; then
  case "$OC_PY" in
    */*)
      if [ -f "$OC_PY" ] && [ -x "$OC_PY" ]; then PY="$OC_PY"; fi
      ;;
    *)
      if command -v "$OC_PY" >/dev/null 2>&1; then PY="$OC_PY"; fi
      ;;
  esac
fi

if [ -z "$PY" ]; then
  _OC_VENV_LINK="$HOME/.local/share/opencode-companion/venv"
  if [ -e "$_OC_VENV_LINK" ]; then
    _OC_VENV_REAL="$(readlink -f "$_OC_VENV_LINK" 2>/dev/null || true)"
    if [ -n "$_OC_VENV_REAL" ] && [ -f "$_OC_VENV_REAL/bin/python" ] && [ -x "$_OC_VENV_REAL/bin/python" ]; then
      PY="$_OC_VENV_REAL/bin/python"
    fi
  fi
  unset _OC_VENV_LINK _OC_VENV_REAL
fi

if [ -z "$PY" ]; then
  if command -v python3 >/dev/null 2>&1; then
    PY="python3"
    _OC_VENV_MISSING=1
  fi
fi

[ -n "$PY" ] || { echo "no Python interpreter found (set OC_PY or run: oc.sh venv build)" >&2; exit 3; }
export PY

if [ "${_OC_KEEP_PWD:-0}" != "1" ]; then
  if [ -f "$_HERE/../.published-source.json" ]; then
    # One field, read with pure shell text matching: this selector runs before any interpreter is chosen, and
    # validation belongs to the shared reader (published_source.py / --read-mode), not to this launcher probe.
    _OC_CHECKOUT="$(sed -n 's/.*"checkout"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$_HERE/../.published-source.json" 2>/dev/null | head -n 1)"
    if [ -n "$_OC_CHECKOUT" ]; then
      cd "$_OC_CHECKOUT"
    else
      cd "$_HERE/.."
    fi
  else
    cd "$_HERE/.."
  fi
fi
