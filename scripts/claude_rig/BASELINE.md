# Claude host baseline · before (line F, 2026-11-28)

Today's host (branch `host-architecture-f` at K0 `39182179` plus line F's observation-only metrics) against the
budgets of contract rev 1 [ap:HHYXMF] §11. "After" is filled by the lines as they land.

## W1 · write capacity (rig, `CLAUDE_RIG=w1`, 2026-11-28 05:48 EST)

150 stand-in sessions streaming today's measured frame mix at 15 frames/s each for 600 s, a hook callback every
~5 s and a permission request every ~10 s each; 10 idle sessions taking one Send a second. Channels transport.

| | Measured | Budget | Verdict |
|---|---|---|---|
| frames written / indexed | 1,379,494 / 1,379,494 (2,299/s); backlog at stop cleared in 0.19 s | keep up | **throughput holds** |
| B1 hook callback, round trip at the agent | p50 1,316 · p99 2,331 · max 3,406 ms (17,897 calls) | 50 ms | **fails, 47×** |
| B1 permission, round trip at the agent | p50 1,320 · p99 2,341 · max 3,204 ms (8,936 calls) | 50 ms | **fails** |
| the host's own decision (frame read → decision event) | hook p50 3.3 · p99 7.6 ms; permission p50 3.4 · p99 8.1 ms | | the wait is queueing |
| B2 Send accepted, at the caller | p50 103 · p99 6,469 · max 7,056 ms (269 Sends) | 50 ms | **fails** |
| B2 Send, host-side (request parsed → reply written) | p99 ≤ 20 ms (bucket bound) | | accept/read waits behind the loop |
| B6 longest single step on the thread | 396 ms (`NativeSession.stdout`, one read batch); 5 steps over 50 ms | 50 ms | **fails, 8×** |
| thread busy in the window | 93% | | saturated |
| host memory / CPU | 36 MB RSS (empty history) · 0.36 of a core by `/proc` | | |

Also seen: every `launch` holds the thread 50–72 ms in one step (its synchronous run-file writes and child
spawn), so each seat start alone breaks B6. Caveats: the full test suite and the live host ran on the machine at
the same time; the 150 streams started one by one as their Sends were accepted (each waited on the saturated loop),
so full load held for about the first 300 s of the window and tapered after. B1's figures cover every callback of
every stream. **Reading:** the write path keeps up in bytes but not in latency: at 150 streams the one thread is
93% busy, so every callback and Send waits behind read batches. §11's reserve trigger fires: R1.

## Reads · the clock-free cost test (`scripts/test_claude_cost_reads.py`, in-process, no socket)

Synthetic stores; the same answer at each size. SQLite VM steps / the host code's Python events / wall (least of 3).

| Read | 5,000 | 100,000 | 500,000 |
|---|---|---|---|
| `state` by id (1 row) | 30 / 7 / 0.10 ms | 30 / 7 / 0.10 ms | 30 / 7 / 0.11 ms |
| `list` one id, first page (1 row) | 0 / 35,015 / 3.3 ms | 0 / 700,015 / 245 ms | 0 / 3,500,015 / 2,731 ms |
| `list live`, first page (100 summary rows) | 0 / 51,908 / 7.8 ms | 0 / 1,001,908 / 337 ms | 0 / 5,001,908 / 4,401 ms |
| `list role=Manager all`, first page (64 rows) | 0 / 36,523 / 4.5 ms | 0 / 701,523 / 248 ms | 0 / 3,501,523 / 2,958 ms |
| `list` 14-day window, first page (100 rows) | 0 / 90,533 / 15.6 ms | 0 / 1,800,560 / 462 ms | 0 / 9,000,581 / 3,986 ms |
| `program_activity` last hour (~200 programs) | 0 / 75,704 / 7.6 ms | 0 / 1,500,709 / 228 ms | 0 / 7,500,722 / 2,288 ms |
| `list` by an unindexed key | not refused: ignored, whole store walked | | |

Every list read costs what is kept (Python work ×20 from 5,000 to 100,000, ×100 to 500,000), never what it returns.

## The budgets, before

| | Budget | Before | Where measured |
|---|---|---|---|
| B1 | callback answered ≤ 50 ms | p99 2,331 ms at 150 streaming | rig W1 |
| B2 | Send accepted ≤ 50 ms | p99 6,469 ms at the caller under W1 | rig W1 |
| B3 | one session, a count, a newest value ≤ 10 ms | `state` 0.1 ms in-process; 11 ms on the busy live socket; counts and newest values today read the whole inventory (B5's rows) | cost test; live 04:00 [ap:ZEQ6GN] |
| B4 | live set as cards (≤ 500 rows) ≤ 50 ms | `list live` first page 337 ms at 100,000, 4.4 s at 500,000 | cost test |
| B5 | any page ≤ 100 rows ≤ 50 ms, steps flat ×1.2 | 245–462 ms at 100,000; 2.3–4.0 s at 500,000; work ×100 | cost test |
| B6 | longest step ≤ 50 ms | 396 ms under W1; 50–72 ms per launch | rig W1 |
| B7 | start to accepting ≤ 10 s with 500 live | not yet on the rig (live: 3.6 s with ~190 live) | live [ap:ZEQ6GN] |
| B8 | clock pass flat at 1,000 vs 100,000 finished | not yet measured | — |
| B9 | memory < 250 MB, flat | not yet on the rig at 100,000 (live: 880 MB with 5,400 records) | live [ap:ZEQ6GN] |
| B10 | Reader stopped/frozen | n/a until line B | — |
| W1 | B1, B2, B6 hold at 150 streaming | **fails** (above) | rig W1 |

Not yet run: the full rig (100,000 records cloned from today's shape, 500 stand-ins, 200 callers), B7, B8, B9.
