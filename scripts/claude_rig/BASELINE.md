# Claude host baseline · before (line F, 2026-11-28)

Today's host (K0 plus line F's observation-only metrics; the code is the same at every commit named below) against
the budgets of contract rev 1 [ap:HHYXMF] §11. "After" is filled by the lines as they land. **The machine was busy
throughout** (six other lines' sessions, their tests and the live host on the same 192-core workstation): each
section names the load it was measured under.

## W1 · write capacity, streams started together (rig `w1`, 2026-11-28 07:00 EST)

150 stand-in sessions streaming today's measured frame mix at 15 frames/s each for 600 s, a hook callback every
~5 s and a permission request every ~10 s each; 10 idle sessions taking one Send a second. Channels transport. All
150 streams' Sends released at once: accepted between 0.08 s and 1.2 s, so full load held for the whole window.
Host: commit `8f92b1c3`, tree `14cd8178`. **Machine:** load average 16.0 (max 35.1), all cores busy 4.1% (max 11%).

| | Measured | Budget | Verdict |
|---|---|---|---|
| frames written / indexed | 1,377,995 / 1,377,995 (2,292/s); backlog at stop cleared in 0.21 s | keep up | **throughput holds** |
| B1 hook callback, round trip at the agent | p50 1,530 · p99 2,274 · max 2,545 ms (17,883 calls) | 50 ms | **fails, 45×** |
| B1 permission, round trip at the agent | p50 1,545 · p99 2,274 · max 2,501 ms (8,967 calls) | 50 ms | **fails, 45×** |
| the host's own decision (frame read → decision event) | hook p50 3.3 · p99 7.4 ms; permission p50 3.5 · p99 7.9 ms | | the wait is queueing |
| B2 Send accepted, at the caller | p50 5,629 · p99 6,556 · max 6,556 ms (91 Sends) | 50 ms | **fails, 131×** |
| B2 Send, host-side (request parsed → reply written) | p99 ≤ 20 ms (bucket bound) | | accept/read wait behind the loop |
| B6 longest single step on the thread | 107 ms (`NativeSession.stdout`, one read batch); 2 steps over 50 ms | 50 ms | **fails, 2.1×** |
| thread busy in the window | 99.8%, on 0.49 of a core | | saturated; half of each step waits on the disk |
| loop lag (60 s window, max) | 2,659 ms | | |
| host memory | 42 MB RSS (empty history) | | |

This run and leg 1's sampled progress with a `COUNT(*)` over the events every 5 s, a read that holds back the
host's checkpoints a little (the live host's store has no other reader); the split run below reads `MAX(seq)`.
The first reading (leg 1, 05:48 EST, streams started one by one beside the full test suite) is superseded: B1 p99
2,331 ms, B2 p99 6,469 ms, B6 396 ms. The streams-together run confirms it: the write path keeps up in bytes but not
in latency. At 150 streams the one thread is busy all the time, and about half of that time it is off the CPU
(`/proc` shows 0.49 of a core). That is consistent with each native read's synchronous commit waiting on fsync. So
every callback and Send waits behind read batches. §11's reserve trigger fired: R1 ([ap:2A6Y7Y]).

### W1's busy thread, split (rig `w1 --split`, 2026-11-28 07:32 EST; Conductor's request, [ap:BQKQDF] item 70)

The same load for 181.6 s of streaming (414,244 frames), measured inside the rig's host only: every loop step in
wall and thread CPU time, every store commit (an injected `sqlite3.Connection` subclass), every host `os.fsync`,
the thread's schedstat, the WAL-index header every 20 ms. Host: commit `9ce63783`, tree `b10c6a69`. **Machine:**
load average 12.6 (max 20.1), all cores busy 3.6% (max 6.4%).

| The thread's busy time (96.9% of the window; 37,081 steps, mean 4.90 ms) | Share |
|---|---|
| the host's own raw-bytes fsyncs (34,390, mean 1.86 ms) | 35.3% |
| the commits' own sync, off-CPU (35,422 commits, mean 1.24 ms, 0.37 ms of it CPU) | 17.1% |
| commits on-CPU | 7.2% |
| everything else, on-CPU | 42.8% |
| residual (instrument overhead, rounding) | −2.4% |

**About half of each step waits on the disk** (two fsyncs per read batch: the raw bytes, then the WAL commit), and
half computes. The thread was on a CPU 48.5% of the window and runnable-but-waiting only 0.03 s (115 involuntary
switches, 268,283 voluntary): the machine's load did not preempt it. Write path: 0.485 of a core, **220 µs CPU a
frame**, 11.7 frames a commit, **WAL 10.8 KB a frame** (4.47 GB in 187 s; 1,096 log restarts, 184 checkpoint
passes), 27.4 KB written a frame in all. B1 p99 3,127 ms, B2 p99 7,926 ms, B6 63 ms in this run. These are R1's
"before" for its done test (R1.9 item 6: CPU and WAL bytes per frame).

### A read step, F + c × frames (rig `w1 --split`, 2026-11-28 08:04 EST; R2.13, the Conductor's leg-3 request)

The same load for 120 s (276,432 frames, 2,216 a second). Host: commit `f9d31e3b`, tree `c7cac263`. **Machine:**
load average 17.9 (max 28.4), 3.1% of cores busy, **with R1's own W1 rig running at the same time** (from
`host-architecture-r1`'s worktree): F and c are thread-CPU figures, so they move little, but the frames per read
may. A least-squares fit of each read step's thread CPU on the frames it indexed (15,325 read steps, mean 18.0
frames; 13,708 of them 11–20): **F = 0.241 ms, c = 0.194 ms a frame** (r² 0.17: the reads cluster, so F is the
weaker figure). **The batch exit timed directly** (records encoded and written, the commit, the cache decoded
again): **0.578 ms CPU** (1.53 ms wall) a read, an upper bound on F since it holds the commit's per-frame pages;
computing outside it 0.175 ms a frame. **The record:** the stand-in's 4.2 KB, the live store's 13.7 KB; one encode
and decode 0.031 ms against 0.110 ms, so F at the live size is about 0.08 ms more (≈ 0.32–0.66 ms). **F + c ≈
0.44 ms (stand-in) to 0.51 ms (live size); at W1's rate 0.96–1.13, against R2.13's 0.7.**

### Crash and power cut (rig `crash`, `powercut`; R2.10 items 4 and 5)

Toy scale only so far (4 streaming, 2 taking Sends from four threads, the kill 8 s in; machine shared with R1's
rig), today's host: `crash` · 318 acknowledged Sends, none without a receipt or never delivered, no message UUID or
callback answer delivered twice, 22 callbacks answered after the kill, none left unanswered, frames indexed equal
frames written (2,829). `powercut` · every stand-in killed too; nothing cut back (no Syncer: today's files are its
durable state); `quick_check` ok; 310 acknowledged Sends, none lost; one callback unanswered (its stand-in was
killed, as a power cut kills the CLI). The full-scale runs (150 streaming) wait for a quiet rig.

**On R1's branch, the same runs are one command each** (from a checkout holding this rig, after `git fetch
origin`; `CLAUDE_RIG_ROWS=inline` for the back-to-back comparison, `CLAUDE_RIG_READER=on` if its Projector needs it):

    CLAUDE_RIG=w1 CLAUDE_RIG_SPLIT=1 CLAUDE_RIG_ROWS=file CLAUDE_RIG_HOST_REF=origin/host-architecture-r1 CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh scripts/claude_rig/test_rig.py

## B8 · each clock pass at 1,000 and 100,000 finished records (`scripts/test_claude_cost_passes.py`)

In-process, one call per pass with every cadence due; SQLite VM steps / the host code's Python events (wall times
are metered, so inflated). Journal tables grow with the records in the live store's proportion (per 5,459 records:
7 recoveries, 63 quota episodes, 3 watch rows, 59 observer operations), every row terminal.

| Pass | 1,000 | 100,000 | Verdict |
|---|---|---|---|
| `Supervisor.tick`, every part due | 330 / 2,050 | 29,820 / 202,844 | **grows ×90 / ×99** |
| `Host.lifecycle_tick`, every part due | 110 / 2,007 | 9,740 / 200,007 | **grows** |
| `Host.recheck_orphans` (60 s) | 0 / 2,002 | 0 / 200,002 | **walks every record** |
| `Host.publish_observer_reports` (10 s) | 110 / 3 | 9,740 / 3 | **filters every observer row** |
| `QuotaWake.tick` (1 s) | 40 / 26 | 3,470 / 2,312 | **decodes every quota episode** |
| `ConductorNotices.tick` (5 s) | 180 / 3 | 16,230 / 3 | **filters every observer row** |
| `Host.channel_storage_tick` (1 s) | 0 / 1 | 0 / 1 | flat |
| start: `Host(...)` on the store | 16,116 events, 39 ms | 1,603,561 events, 4,012 ms | **grows ×99** |

## Reads · the clock-free cost test (`scripts/test_claude_cost_reads.py`, in-process, no socket)

Synthetic stores; the same answer at each size. SQLite VM steps / the host code's Python events / wall (least of 3;
leg 1's run, 05:56 EST, beside the full suite).

| Read | 5,000 | 100,000 | 500,000 |
|---|---|---|---|
| `state` by id (1 row) | 30 / 7 / 0.10 ms | 30 / 7 / 0.10 ms | 30 / 7 / 0.11 ms |
| `list` one id, first page (1 row) | 0 / 35,015 / 3.3 ms | 0 / 700,015 / 245 ms | 0 / 3,500,015 / 2,731 ms |
| `list live`, first page (100 summary rows) | 0 / 51,908 / 7.8 ms | 0 / 1,001,908 / 337 ms | 0 / 5,001,908 / 4,401 ms |
| `list role=Manager all`, first page (64 rows) | 0 / 36,523 / 4.5 ms | 0 / 701,523 / 248 ms | 0 / 3,501,523 / 2,958 ms |
| `list` 14-day window, first page (100 rows) | 0 / 90,533 / 15.6 ms | 0 / 1,800,560 / 462 ms | 0 / 9,000,581 / 3,986 ms |
| `program_activity` last hour (~200 programs) | 0 / 75,704 / 7.6 ms | 0 / 1,500,709 / 228 ms | 0 / 7,500,722 / 2,288 ms |
| `list` by an unindexed key | not refused: ignored, whole store walked | | |

**§8's walks** (`WALKS`, the window store: 500,000 records, nothing kept; 07:35 EST run, steps / events / wall
metered, so inflated):

| Walk | First page | Later pages | Bound | Verdict |
|---|---|---|---|---|
| sparse window, 10 of 500,000 (1-hour window) | 0 / 9,000,237 / 9.3 s for 10 rows | (one page) | a·W·log2W+b ≈ 63,000 | **fails: the first page scans every record** |
| large selection, 50,010 of 500,000 (14-day window) | 0 / 9,002,378 / 4.4 s for 100 rows | page 2: 0 / 8,991,262 / 9.5 s | page_a·100+b = 90,000 a later page | **fails: every page sorts and filters every record again** |

Every list read costs what is kept (Python work ×20 from 5,000 to 100,000, ×100 to 500,000), never what it returns.

## The full rig · 100,000 records, 500 live, 200 callers (rig `full`, 2026-11-28 07:16 EST)

History: 100,000 records cloned read-only from the live store's shape (5,460 read; 69,660 tombstones and 30,340
finished written, mean 13.5 KB, in 66 s), a small store of 1,000 the same way. 500 stand-ins in today's live role mix
(249 workers, 178 helpers, 67 Conductors, 6 Managers), launched in 28 s. The storm: 325 s with 150 streaming
(started together, accepted within 1.2 s), 10 sessions taking a Send a second and the 200 callers of `callers.MIX`.
Host: commit `4f0856db`, tree `93cfa974`. **Machine:** load average 14.7 (max 21.6), all cores busy 5.2% (max
13%); its progress sampler still read a `COUNT(*)` every 5 s (fixed after this run: the samplers now read
`MAX(seq)`), small beside the callers' load.

| | Measured | Budget | Verdict |
|---|---|---|---|
| B1 hook callback, round trip at the agent | p50 48,903 · p99 125,034 · max 148,847 ms (8,526 calls) | 50 ms | **fails, 2,500×** |
| B2 Send accepted, at the caller | p50 51,589 · p99 64,996 ms (7 Sends in 325 s); host-side ≤ 20 ms | 50 ms | **fails, 1,300×** |
| B3 one session (`state`) | quiet p99 0.55 ms; in the storm the host queued each ~10 s (1,757 answered; 4,151 of 4,186 callers' calls past their 12 s) | 10 ms | quiet holds; **fails under load** |
| B3 a count or a newest value (today: the 14-day full-record walk) | quiet: unfinished after 60 s (71 pages, 7,100 rows) | 10 ms | **fails** |
| B4 the live set (500 rows, 5 summary pages) | quiet p50 3,214 · p99 3,452 ms; storm: 0 of 334 walks finished | 50 ms | **fails, 69×** |
| B5 a list page (100 rows) | quiet p50 736 · p99 1,056 ms; storm: host-side p99 over 10 s | 50 ms | **fails, 21×** |
| B6 longest single step on the thread | 1,014 ms (`Host.connection [list]`: one list page); 332 steps over 50 ms; thread busy 99.97% | 50 ms | **fails, 20×** |
| B7 start to accepting requests | 1,000 records, none live: 0.62 s · 100,000, none live: 33.8 s · 100,000 with 500 live, a warm restart: **39.5 s** (all 500 adopted; drain 1.0 s; first Send to an adopted session 1.5 s) | 10 s, independent of history | **fails, 4×; grows with history** |
| B9 the core's memory | 102 MB at 1,000 records · 6,866 MB at 100,000 · 6,870 with 500 live · 6,968 max in the storm · 6,891 after the warm restart | < 250 MB, flat | **fails, 27×; ~68 KB a record** |
| write path under the storm | 690,571 frames written, all indexed; caught up 2.3 s after | keep up | throughput holds |

What the start spends at 100,000 records (the warm restart): the rows migration seed 9.7 s, reconstruction of the
500 live 1.6 s, and the store open with its whole record cache decoded (13.5 KB × 100,000) most of the rest.

Quiet, each read alone with 500 idle: `state` 0.55 ms, `get_context_usage` 0.62 ms, `rows_changed` 0.55 ms
(p99); `program_activity` 405 ms; the Managers 2.5 s; the 7-day Programs window 48 s (61 pages, 6,069 rows); the
all-time summary walk unfinished after 60 s (93 pages). Command: `CLAUDE_RIG=full CLAUDE_RIG_OUT=/abs/out bash
scripts/run_tests.sh scripts/claude_rig/test_rig.py` (background, about 15 minutes); evidence `full.json`,
`full.md`.

## The budgets, before

| | Budget | Before | Where measured |
|---|---|---|---|
| B1 | callback answered ≤ 50 ms, whatever the read load | p99 2,274 ms at 150 streaming (W1); 125 s with the 200 callers too | rig W1, full |
| B2 | Send accepted ≤ 50 ms | p99 6,556 ms (W1); 65 s with the callers | rig W1, full |
| B3 | one session, a count, a newest value ≤ 10 ms | `state` 0.55 ms quiet, ~10 s queued under load; a count or newest value is a whole walk (over 60 s at 100,000) | rig full; cost test |
| B4 | live set as cards (≤ 500 rows) ≤ 50 ms | 3.5 s quiet at 100,000 records, never under load | rig full |
| B5 | any page ≤ 100 rows ≤ 50 ms, steps flat ×1.2 | 1,056 ms quiet at 100,000; work ×100 from 5,000 to 500,000 | rig full; cost test |
| B6 | longest step ≤ 50 ms | 107 ms (W1); 1,014 ms with the callers | rig W1, full |
| B7 | start to accepting ≤ 10 s with 500 live, independent of history | 39.5 s (warm restart, 500 live, 100,000 records); 0.6 s at 1,000; start work ×99 | rig full; pass meter |
| B8 | clock pass flat at 1,000 vs 100,000 | six of seven passes grow ×90–×100 | pass meter |
| B9 | memory < 250 MB, flat | 6,870 MB at 100,000 records (102 MB at 1,000) | rig full |
| B10 | Reader stopped/frozen | n/a until line B | — |
| W1 | B1, B2, B6 hold at 150 streaming | **fails** (above) | rig W1 |
