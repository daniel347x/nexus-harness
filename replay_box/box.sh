#!/usr/bin/env bash
# The sealed replay box's one launcher (the A/B replay of the transcription study; plan [ap:H3GWHC]).
#   bash replay_box/box.sh preserve                  copy the study's conversations into the kit (read-only)
#   bash replay_box/box.sh kit build|check           build or recheck the replay kit
#   bash replay_box/box.sh prove ...                 the box's proofs (negative tests, first-request diff)
#   bash replay_box/box.sh option1 --arm A --run N   one Option-1 replay (add --dry for a dry run)
#   bash replay_box/box.sh option2 --from RUN        the chained Option-2 replay of the Conductor's close
#   bash replay_box/box.sh option3 --arm A --run N   one replay from the job's launch (add --dry for a dry run)
#   bash replay_box/box.sh models kit|capture|diff|run|gather|sandbox ...   the model A/B at the 11:42 cut (models.py)
#   bash replay_box/box.sh login                     Dan's one sign-in: the box's own ChatGPT login
#   bash replay_box/box.sh refresher                 the one refresher of that login (keep it running during runs)
# It picks a Python that has the MCP SDK (the stub needs it), as scripts/run_tests.sh does.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
PY="${REPLAY_PY:-}"
if [[ -z "$PY" ]]; then
    SEL_PY="$(
        _OC_KEEP_PWD=1
        source "$REPO/scripts/_oc_wsl_env.sh" >/dev/null 2>&1 || exit 1
        printf '%s\n' "$PY"
    )" || SEL_PY=""
    for candidate in "$HOME/.local/share/opencode-companion/test-venv/bin/python" \
        "$SEL_PY"; do
        [[ -n "$candidate" ]] || continue
        if "$candidate" -c 'import mcp, uvicorn, starlette' >/dev/null 2>&1; then PY="$candidate"; break; fi
    done
fi
[[ -n "$PY" ]] || { echo "box.sh: no Python with mcp, uvicorn and starlette (run: oc.sh venv build or run_tests.sh --setup)" >&2; exit 2; }
export REPLAY_PY="$PY"
verb="${1:-}"; shift || true
case "$verb" in
    preserve) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.preserve "$@" ;;
    kit) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.kit "$@" ;;
    prove) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.prove "$@" ;;
    option1) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.option1 "$@" ;;
    option2) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.option2 "$@" ;;
    option3) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.option3 "$@" ;;
    models) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.models "$@" ;;
    login) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.login "$@" ;;
    refresher) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.login refresher "$@" ;;
    inside) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.inside "$@" ;;
    stub) exec env PYTHONPATH="$REPO:$REPO/scripts" "$PY" -m replay_box.stub "$@" ;;
    *) sed -n '2,12p' "$0"; exit 2 ;;
esac
