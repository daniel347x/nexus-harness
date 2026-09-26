#!/usr/bin/env bash
# oc_seat.sh — SEAT BASES and SEATS from WSL: the conductor's (and a lead seat's) one script. Docs: the conductor's
# seats clause (StageConfiguration required_conductor_worker_clauses) · design [ap:8X6X8D] · handles only, nothing kept
# warm: Manager-Session-066.
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh create --program "[ap:PROG]" \
#        --agent opus55 --init-clauses "[ap:A]" "[ap:B]" … --manifest-ap "[ap:M]" --label NAME   # → prints sb-… : HOLD IT
#   bash …/oc_seat.sh run --base sb-… --socket "[ap:S]" --no-helpers --no-wait
#   bash …/oc_seat.sh run --base sb-… --socket "[ap:S]" --helper-agent ds41-flash --helper-init-clauses "[ap:A]" … --no-wait
#   bash …/oc_seat.sh wait ses_… --max 540          # exit 0 done · 2 still running
#   bash …/oc_seat.sh spawn --parent-seat ses_… --agent ds41-flash --title NAME   # → a helper socket; write its ## Task
#   bash …/oc_seat.sh spawn --fire --socket "[ap:H]" [--no-wait]                   # → the helper runs
#   bash …/oc_seat.sh list --program "[ap:PROG]"
#
# An unknown handle is refused: run the same `create` again and use the new handle. Nothing is kept warm.
# Pass the bash tool an explicit timeout (≥ 600000 ms; create renders and warms, which may take a few minutes).
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/_oc_wsl_env.sh"
exec "$PY" -X utf8 scripts/oc_seat.py "$@"
