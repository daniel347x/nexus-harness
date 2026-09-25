#!/usr/bin/env bash
# oc_seat.sh — SEAT BASES and SEATS from WSL: the conductor's (and a lead seat's) one script. Docs: the conductor
# clause [ap:H7FOFB] · the lead-seat clause [ap:1ZGEO8] · the helper clause [ap:FQBBE9] · design [ap:8X6X8D] · plan [ap:OS5834].
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh ensure --program "[ap:PROG]" \
#        --agent opus55 --manifest-ap "[ap:M]" --label NAME [--rebuild]
#   bash …/oc_seat.sh run --base sb-… --socket "[ap:S]" --no-wait
#   bash …/oc_seat.sh wait ses_… --max 540          # exit 0 done · 2 still running
#   bash …/oc_seat.sh spawn --parent-seat ses_… --agent ds41-flash --title NAME   # → a helper socket; write its ## Task
#   bash …/oc_seat.sh spawn --fire --socket "[ap:H]" [--no-wait]                   # → the helper runs
#   bash …/oc_seat.sh release --base sb-…  ·  list --program "[ap:PROG]"
#
# Pass the bash tool an explicit timeout (≥ 600000 ms; ensure may take a few minutes the first time).
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/_oc_wsl_env.sh"
exec "$PY" -X utf8 scripts/oc_seat.py "$@"
