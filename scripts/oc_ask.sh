#!/usr/bin/env bash
# oc_ask.sh — ONE SEAT on a warm base package, callable from WSL by a CONDUCTOR (or anyone). Docs: [ap:MCC7MG].
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_ask.sh \
#        --package NAME --agent opus55 --policy policies/single_answer.txt --delta task.md \
#        [--program "[ap:PROG]"] [--parent "$MY_SID"] [--answer-to "[ap:X]"] [--title "…"] [--no-wait]
#
# Prints per-turn cache read/write/cost, the HIT/MISS verdict, and the seat's final answer (or the AP it was
# captured into). Blocking: a seat can run for minutes — pass an explicit bash `timeout` (e.g. 1800000 ms) when you
# call this from a tool, or use --no-wait and read the session later with oc_peek --sid.
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/_oc_wsl_env.sh"
exec "$PY" -X utf8 scripts/oc_ask.py "$@"
