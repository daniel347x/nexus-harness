#!/usr/bin/env bash
# The before-main rig run (contract rev 1 [ap:HHYXMF] §11, "Before anything reaches main"; test hot list item 4):
# every rig budget, B1-B10 and W1, at full scale on one host commit, one run at a time, in each rows x sync mode;
# then crash and powercut, and the in-process cost proofs (B5's steps at 500,000 records, B8's clock passes).
#
#   bash scripts/claude_rig/before_main.sh /abs/out [REF]     # in the background: about 3 hours for the defaults
#
# REF (default origin/host-architecture; fetch first) is resolved once to a commit: every run measures that commit's
# host (CLAUDE_RIG_HOST_REF=<sha>), so a branch that moves during the run changes nothing. Each run is one call of the
# companion's test launcher; its receipt is <out>/<run>-<rows>-<sync>/<run>.json and .md (commit, tree and the
# machine's load inside) beside its log. <out>/summary.md gets one row per run as it ends: when, the exit, the
# machine's load, the overlap note and the run's budgets; after the rows, each b10 (and reader) run's B3-B5 at the
# host, phase by phase (the door's phases too: run, or "no door on this host"), gathered in <out>/at-host.md as
# each ends.
#
# Narrow it with MODES (rows/sync pairs, default "inline/inline file/inline inline/group file/group"), RUNS (default
# "w1 full b10": W1; B1-B7 and B9 under the whole load; B10), DURABILITY (default "crash/inline crash/group
# powercut/group": a powercut cuts exactly only on a host whose Syncer runs, group sync) and COST=0 (skip the cost
# proofs); an empty MODES, RUNS or DURABILITY (set, but empty) runs none of that kind. The cost proofs import the
# scripts of the checkout this file sits in, so they run only when its HEAD is the measured commit; otherwise they
# are skipped and the summary says why.
#
# The machine (rigs one at a time): before each run it waits while another rig runs (pgrep claude_rig, this
# script's own processes excluded), noting how long; while Conversation view's U25-U26 lane runs
# (receipts/conversation-view/U25-U26-) it waits up to 10 minutes, then runs anyway and notes the overlap with its
# times. It never signals another process. It does not take the rig lane's lock itself: run it whole under the lock,
#   flock /tmp/claude-rig-lane.lock bash scripts/claude_rig/before_main.sh /abs/out <sha>
# (a lock taken again inside would wait on its own launcher), and a launcher blocked in flock for that lock is never
# counted as a running rig.
set -u

OUT=${1:?usage: before_main.sh /abs/out [REF]}
REF=${2:-origin/host-architecture}
case "$OUT" in /*) ;; *) echo "the output folder must be absolute: $OUT" >&2; exit 2 ;; esac
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd -- "$HERE/../.." && pwd)"
MODES=${MODES-"inline/inline file/inline inline/group file/group"}
RUNS=${RUNS-"w1 full b10"}
DURABILITY=${DURABILITY-"crash/inline crash/group powercut/group"}
COST=${COST-1}
SHA=$(git -C "$REPO" rev-parse --verify "$REF^{commit}") || { echo "cannot resolve $REF" >&2; exit 2; }
TREE=$(git -C "$REPO" rev-parse "$SHA^{tree}")
mkdir -p "$OUT"
SUMMARY="$OUT/summary.md"
stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
load() { cut -d' ' -f1-3 /proc/loadavg; }

{
    echo "# Before-main rig run · $(stamp)"
    echo
    echo "- host measured: $REF = commit \`$SHA\` · tree \`$TREE\` · driver from \`$(git -C "$REPO" rev-parse HEAD)\`"
    echo "- modes (rows/sync): $MODES · runs: $RUNS · durability: $DURABILITY · cost proofs: $COST"
    echo "- machine at start: load $(load) on $(nproc) cores"
    echo
    echo "| run | rows | sync | start (UTC) | end (UTC) | exit | load at end | overlap | budgets |"
    echo "|---|---|---|---|---|---|---|---|---|"
} > "$SUMMARY"

RIG_PATS='claude_rig/test_rig\.py|claude_rig/run\.py|host_main\.py|claude_rig/agent\.py'  # the rig lane's argv patterns
other_rigs() {  # another rig's processes: never this script, its children, or a launcher waiting in flock for the lane
    local mine=$$ pid
    pgrep -f "$RIG_PATS" | while read -r pid; do
        [ "$pid" = "$mine" ] && continue
        ps -o ppid= -p "$pid" 2>/dev/null | grep -qw "$mine" && continue
        [ "$(ps -o comm= -p "$pid" 2>/dev/null)" = flock ] && continue
        ps -o args= -p "$pid" 2>/dev/null | grep -q before_main.sh && continue
        echo "$pid"
    done
}

wait_for_machine() {  # prints the overlap note for the run about to start
    local began waited note=""
    began=$(date +%s)
    while [ -n "$(other_rigs)" ]; do sleep 30; done
    waited=$(( $(date +%s) - began ))
    [ "$waited" -gt 0 ] && note="waited ${waited}s for another rig; "
    if pgrep -f 'receipts/conversation-view/U25-U26-' >/dev/null; then
        local seen
        seen=$(stamp)
        began=$(date +%s)
        while pgrep -f 'receipts/conversation-view/U25-U26-' >/dev/null && [ $(( $(date +%s) - began )) -lt 600 ]; do
            sleep 15
        done
        if pgrep -f 'receipts/conversation-view/U25-U26-' >/dev/null; then
            note="${note}overlap: Conversation view's U25-U26 lane running since ${seen} at least, still at $(stamp)"
        else
            note="${note}waited for Conversation view's U25-U26 lane (seen ${seen}, ended by $(stamp))"
        fi
    fi
    echo "${note:-none}"
}

budgets() {  # one line of a run's budgets from its receipt
    python3 -I - "$1" <<'PY'
import json, sys
try:
    result = json.load(open(sys.argv[1]))
except (OSError, ValueError) as error:
    print(f'no receipt ({type(error).__name__})')
    raise SystemExit
found = result.get('budgets') or result.get('verdict') or {'error': result.get('error')}
print(json.dumps(found, separators=(',', ':'))[:1500].replace('|', '/'))
PY
}

one_run() {  # mode rows sync
    local mode=$1 rows=$2 sync=$3 name="$1-$2-$3" note start rc
    note=$(wait_for_machine)
    start=$(stamp)
    (
        cd "$REPO" || exit 2
        export CLAUDE_RIG="$mode" CLAUDE_RIG_ROWS="$rows" CLAUDE_RIG_SYNC="$sync" CLAUDE_RIG_HOST_REF="$SHA" \
               CLAUDE_RIG_OUT="$OUT/$name"
        case "$mode" in crash|powercut) export CLAUDE_RIG_SENDERS=16 CLAUDE_RIG_KILL_AFTER=30 ;; esac
        bash scripts/run_tests.sh scripts/claude_rig/test_rig.py
    ) > "$OUT/$name.log" 2>&1
    rc=$?
    echo "| $mode | $rows | $sync | $start | $(stamp) | $rc | $(load) | $note | $(budgets "$OUT/$name/$mode.json") |" \
        >> "$SUMMARY"
    if [ -f "$OUT/$name/at-host.md" ]; then  # b10 and reader: B3-B5 at the host, every phase (the door's too)
        { echo "### $name (exit $rc, ended $(stamp))"; echo; sed 's/^#/###/' "$OUT/$name/at-host.md"; echo; } \
            >> "$OUT/at-host.md"
    fi
}

for pair in $MODES; do
    for mode in $RUNS; do
        one_run "$mode" "${pair%/*}" "${pair#*/}"
    done
done
for entry in $DURABILITY; do
    one_run "${entry%/*}" inline "${entry#*/}"
done

if [ "$COST" = 1 ]; then
    if [ "$(git -C "$REPO" rev-parse HEAD)" = "$SHA" ] && [ -z "$(git -C "$REPO" status --porcelain -- scripts)" ]; then
        note=$(wait_for_machine)
        start=$(stamp)
        (cd "$REPO" && bash scripts/run_tests.sh scripts/test_claude_cost_reads.py scripts/test_claude_cost_passes.py \
            scripts/test_claude_cost_metrics.py scripts/test_claude_rules_bite.py) > "$OUT/cost.log" 2>&1
        rc=$?
        echo "| cost proofs (5,000 / 100,000 / 500,000) | — | — | $start | $(stamp) | $rc | $(load) | $note | $(tail -1 "$OUT/cost.log" | tr '|' '/') |" >> "$SUMMARY"
    else
        echo "| cost proofs | — | — | — | — | skipped | — | — | this checkout is not the measured commit $SHA, clean: run them from one that is |" >> "$SUMMARY"
    fi
fi
echo >> "$SUMMARY"
echo "- ended $(stamp) · machine at the end: load $(load)" >> "$SUMMARY"
if [ -f "$OUT/at-host.md" ]; then  # gathered as each b10 or reader run ended, so a run cut off keeps the earlier ones
    { echo; echo "## B3–B5 at the host (§11: the 99th percentile at the host), each b10 and reader run"; echo
      cat "$OUT/at-host.md"; } >> "$SUMMARY"
fi
echo "BEFORE_MAIN_DONE $OUT"
