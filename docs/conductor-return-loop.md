# The Conductor's return loop

> Destination 2 guide reconciled against joined `oc.sh ring` (`e55334dcf`), `oc.sh step` (`727400dbd`), Desk `8a`, `O1` (`oc_standing.py`), `O5` (`oc_relay.py`), Dan's `[ap:U2PV19]` cut, and Dan's `[ap:CDRNX9]` Cut 7 at `d2/part2 @ c0d11e6e1` (active Unit 4 Chain 1 seam on `oc_ask.py`, `oc_steer.py`, `oc_ring.py`, `oc_engine.py` remains marked for the final changed-dependency check).

Under Destination 2, one engine store (`engine.sqlite3`), one read path (`Room` / `oc.sh room`), one Mail queue and one engine loop carry every job dispatch, completion ring and Conductor wake. There is no Switchboard, no automatic commitment table, no `oc_step` baton journal, and no caller-owned waiting shell.

The Toolkit owns judgment and routing: When a worker returns [ap:IFLO88], Starting workers [ap:X87LXF], the side channel [ap:RIXJ62] and, for relay series, RELAY SERIES [ap:24ZVP5]. This page is the operator form for how dispatches, rings, stops, `fork_return` and the five-minute Desk flow connect.

## Settled retirements (`[ap:U2PV19]`, `4e`, `C3`)

- **Switchboard and baton bookkeeping retired:** the old Switchboard module, baton-bookkeeping module and their two retired Conductor guides are deleted. There is no Switchboard CLI, no stage-1/stage-2 adoption toggle, and no caller-owned waiting loop.
- **Automatic return execution cut (G-U10-12, Dan's ruling `[ap:U2PV19]`):** authored `then` rules, automatic `PAGE` runs and automatic `COMMITMENT` starts are removed. A worker's return wakes the Conductor (or enters the kept `fork_return` lane) rather than launching a scripted next job behind the Conductor's back.
- **Kept:** the `fork_return` lane (Conductor self-fork on a return), keyed journal-free `oc.sh step`, `oc.sh ring`, `oc.sh checkin`, `oc.sh card --‹outcome› --covers M-‹n›`, and the five-minute Desk intake flow.

## Dispatching jobs: `oc.sh step`

`oc.sh step` (`scripts/oc_step.py`, U2-P11 / Design §10.1) is a small, page-blind, journal-free keyed dispatch act:

```text
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh \
  step "[ap:P]" --return "[ap:R]" --jobs-file F [--dry-run] [--json]
```

- **No Workflowy read and no wait:** `oc.sh step` never reads `--return` (or any other Workflowy page), writes no journal, continuation, page or stop record, and waits for nothing.
- **Identity and admission:** validates caller identity (`I-3`) and that the caller holds `program:[ap:P]`.
- **Keyed deduplication:** every entry in `--jobs-file` (a JSON list of objects) is validated before job 0 starts against the closed field set (`key`, `agent`, `socket`, `lead`, `model`, `ladder`, `variant`, `cwd`, `target`, `title`, `no_auto_resume`, `keep_open`, `queue`, `row`, `allow_gpt62`, `body`). Each job's M1 key is `step:[ap:R]:‹key›`, checked via `Room.message_by_key` before start; repeating the same step adopts already-started jobs (`status: "already_started"`) without starting duplicates.
- **Two-transaction dispatch and return ring:** each unstarted job dispatches through `oc_seat.dispatch_two_tx` with `ring_to="program:[ap:P]"`, `no_wait=True`, `return_ap` in M1's body, and `close_on_done=0` when `lead` or `keep_open` is true (else `1`). The dispatch commits both M1 and the Conductor's `covered:M1` ring atomically, returning `message_id`, `session` and `ring_id` per job.
- **`--dry-run`:** validates the caller, hold and jobs file, checks existing keys through Room, and reports `would_start` / `already_started` with zero writes.

## Wakes and deadlines: `oc.sh ring` and `oc.sh checkin`

`oc.sh ring` (`scripts/oc_ring.py`, U4-P5 / I-10) records later wakes in Mail without holding a background shell open:

```text
oc.sh ring --on M-‹n› [--note-file F] [--key K] [--json]
oc.sh ring --at TIME [--note-file F] [--key K] [--json]
oc.sh checkin [--until TIME] [--json]
```

- **`ring --on M-‹n›`:** arms one `kind='ring'` message addressed to the I-3 caller's held seat (or session if unseated) with `wake='covered:‹n›'` and default key `ring:‹waiter›:‹n›`. Refuses seat-addressed target messages through core `Mail.send`.
- **`ring --at TIME`:** arms one timer ring with `wake='at:‹canonical›'` and default key `timer:‹waiter›:‹canonical›`. `TIME` accepts strictly positive relative durations (`+50m`, `+2h`, `+30s`, `+1d`), ISO-8601 timestamps, or finite positive epoch seconds.
- **`checkin [--until TIME]`:** renews only the attested caller's own live `O22` supervision deadline and stamps `session_supervision.last_checkin_at` in one `("state", "supervision")` transaction.

## Worker return and Conductor wake

1. Every session finishes a handled input through the stop door. A program lead uses `oc.sh card --waiting --covers M-‹n›` while the program continues; its `--done` declares the whole program finished, writes `programs.stance='done'` and emits `stop-done` to `role:inbox` even without `--close`. Non-lead workers retain ordinary `--done` covering closes. Other actual outcomes remain `--partial`, `--failed`, `--halted` and `--handoff`; see [program-cards.md](program-cards.md) for conditional quick auto-seal.
2. A non-waiting covering outcome releases each `covered:M1` ring whose selected input/carry has passed and whose sequence is covered, including the ring armed by `oc.sh step` or `oc_seat.dispatch_two_tx`. Covering a later handled answer can satisfy the original M1 watch.
3. The ring is single-shot but stays armed across intermediate `card --waiting` pauses. The final `card --done --covers M-‹newest handled input› --note "[ap:SOCK] flight: cleared"` (or actual outcome) releases it with the current covering note. No separate terminal completion steer is needed.
4. An affirmative administrative close releases `closed` only inside the existing current-generation act-ended branch and only for the selected input's recorded pass to that session (`state='passed'`, exact `passed_to`, non-NULL `passed_seq`). A newly queued or passing resume cannot consume the old close. Other act stops retain pending work; returned-input, purge/deleted and qualifying native gone remain separate exits, never inferred from unknown process state.
5. The one engine loop delivers waiting messages and fired rings to `program:[ap:P]`'s current seat holder (`oc.sh room` is the sole read path for message, ring and session state). A hand-over moves the `program:[ap:P]` seat hold to the successor Conductor, so pending rings belong to the new holder automatically.

## The kept `fork_return` lane

Dan's `[ap:U2PV19]` ruling kept the `fork_return` lane while removing automatic PAGE/COMMITMENT starts:

- A Conductor self-fork runs through `oc.sh seat fork --self --return "[ap:OUTPUT]" [--note "…"] [--override-context] [--no-wait]` (`scripts/oc_seat.py`; OpenCode callers also pass `--before` from `oc_self_fork`).
- Pure policy and load-selection helpers stay in `scripts/conductor_fork_policy.py` (`parse_on_return`, `select_fork`, `select_fork_level`) and `scripts/conductor_loads.py` (with read-only CLI `oc.sh conductor_loads summary|chunk`; see [conductor-loads.md](conductor-loads.md)).
- The fork reads its return and reports back; neither `conductor_fork_policy.py` nor `conductor_loads.py` writes store rows, mutates Workflowy, or performs native admission.

## The five-minute Desk intake flow

Routine program replies and bare `--manager` messages arrive at `role:inbox` and relay to `role:desk` on the clock-aligned five-minute schedule (`X14`, `period_s = 300`). `role:desk` dispatches fresh `desk-run` sessions via `oc.sh desk run --from-messages M-a …` (`U2-P5` + `X8`), and asks are answered through `oc.sh room answer M-‹n› --file F` (see [memory.md](memory.md)).

## Reconciled operational clients (`O1`, `O5`, and `steer`)

- **Message timing (`oc.sh ask` and `oc.sh steer`):** a question stays a correlated ask and uses the same next-pause delivery as a steer. Explicit `--queue` requests delivery after the current turn ends. Wake conditions, standing-seat batching and answer tracking remain independent of native delivery timing.
- **Standing seats (`O1`, `scripts/oc_standing.py`):** `oc.sh standing holder|hand-over|recover|stop|wait-on|check-in` owns standing-role tenures, `oc-standing-recover.{service,timer}` recovers eligible dead recoverable roles, and `oc-check-in.{service,timer}` runs `oc.sh standing check-in` for `role:inbox`.
- **Relay series (`O5`, `scripts/oc_relay.py`):** `oc.sh relay start|step|status` drives format-3 series through `RelayStore` and `Room.dev_roots` with explicit Conductor-owned `oc.sh relay step` acts and single-ring stage arming (zero daemon or polling loop; see [relay.md](relay.md)).

For the veto, Tower, refusal and remediation doctrine, read its live owners: [ap:QBVKQP], [ap:3OYGGK], [ap:6EKDRI] §4.0 and [ap:3XGMY1] §6.
