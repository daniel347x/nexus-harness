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
killed, as a power cut kills the CLI).

**Full scale, today's host** (leg 4: commit `97da379e`, tree `991ab1f0`: K0, F, A, B; Reader off, rows and sync
inline; 150 streaming started together, 10 idle taking Sends from four threads, the kill 20 s in, 60 s streams; the
machine to these runs alone, load average 17–20 of 192 cores):

| | `crash` (09:54 EST) | `powercut` (09:56 EST) |
|---|---|---|
| Sends acknowledged before the kill | 16 (the saturated core takes seconds a Send; 23 refused) | 16 (25 refused) |
| acknowledged without a receipt | **0** | **0** |
| acknowledged, never delivered | 0 | 4: their stand-ins were killed before reading them (the power cut kills the CLI); their receipts are durable |
| message UUIDs / callback answers delivered twice | **0 / 0** | **0 / 0** |
| callbacks answered after the kill · left unanswered | 1,830 · 0 | 0 · 62 (their stand-ins died) |
| frames | 139,117 written = 139,117 indexed | — |
| restart | accepting 12.2 s after its start, 160 adopted | 6.5 s, all 160 ended |
| store | — | `quick_check` ok; nothing cut back (no Syncer: today's files are its durable state) |

So today's host loses nothing acknowledged across a `kill -9` or an imitated power cut, and doubles nothing; the
Send side of the check is thin at full scale (16 Sends), because the write path saturates the thread (W1). From
leg 4 on, the verdict also names the receipt state of each acknowledged Send its stand-in never read.

**Interim, on the merged head `19e0537e`** (R2's legs 1–3, before its leg 4's tuning; 16 senders, the kill at 30 s,
18:59–19:08Z, load average 12–18, 3% of the cores): `crash` with inline sync, 50 Sends acknowledged, 0 lost, 0 never
delivered, 0 delivered twice, frames 139,253 written = indexed; `crash` with group sync, 450 acknowledged, 0 lost, 0
twice, 10 never delivered (all `accepted`: today's recovery, [ap:BQKQDF] item 108, not R2's); `powercut` with group
sync, the exact cut (29.1 MB cut back), 410 acknowledged, 0 lost, 0 never delivered, 0 twice, 17 callbacks
unanswered (their stand-ins died), `store_epoch` 1, `quick_check` ok. Evidence: `host-architecture-f/b10-head-gc/`
(`crash-*`, `powercut-*`, `summary.md`). Group mode's final bytes (R2 leg 4) are still to run.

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

**Leg 4: the fixture grows line E's four tables too** ([ap:BQKQDF] item 87), counted read-only on the live store at
09:25 EST (5,478 records) and scaled to the same 5,459: `observations` 11,356 (live: 55% raced_completion, 39% armed,
6% stopped; armed kept terminal here, so no pass acts on one), `controls` 10,481 (all success: initialize,
mcp_status, get_settings, get_context_usage and end_session in the live mix), `receipts` 3,852 (completed) and
`watch_notices` 123 (sent, superseded). At 1,000 and 100,000 records the verdicts above are unchanged: the same six
passes grow, start grows, the channel storage tick is flat (`cost-leg4.log`: commit `acc9c4da`, tree `755e7a87`;
machine shared with R1's W1 fault rig and this line's b10 smoke).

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

**After line A: v1 through the host's dispatch, now from the Catalog** (leg 4, [ap:BQKQDF] item 79(1): the stand-in
core carries the Catalog and every fixture store its cards). Commit `97da379e`, tree `991ab1f0`, 09:38–09:41 EST,
machine shared with R1's W1 fault rig; steps / events / wall (least of 3):

| Read | 5,000 | 100,000 | 500,000 |
|---|---|---|---|
| `state` by id (1 row) | 100 / 17 / 0.13 ms | 100 / 17 / 0.13 ms | 100 / 17 / 0.13 ms |
| `list` one id, first page (1 row) | 110 / 34 / 0.17 ms | 110 / 34 / 0.16 ms | 110 / 34 / 0.16 ms |
| `list live`, first page (100 summary rows) | 4,400 / 3,251 / 2.6 ms | 4,400 / 3,251 / 2.6 ms | 4,400 / 3,251 / 2.9 ms |
| `list role=Manager all`, first page (64 rows) | 2,390 / 2,047 / 1.8 ms | 2,390 / 2,047 / 1.7 ms | 2,390 / 2,047 / 1.9 ms |
| `program_activity` last hour (programs + members counted) | 2,200 rows: 10,260 / 609 / 1.2 ms | 41,205 rows: 127,400 / 629 / 2.6 ms | 218,218 rows: 658,780 / 682 / 10.6 ms |
| §8 sparse window, 10 of 500,000 | | | one page: 650 / 345 / 0.45 ms |
| §8 large selection, 50,010 of 500,000 | | | first page 805,810 / 3,472; each later page 4,440 / 3,356 / 3.4 ms; 501 pages, every row once |

All pass, flat where the answer is (`cost-reads-leg4.log`, `.xml`). `program_activity` costs what it returns (about
3 steps a row; each program's member count grows with history). The 14-day window's first page is no longer a flat
case: its selection here is n·14/365 (about 400, 4,000 and 19,400) and its first page costs about 16 steps a
selected id (10,810 / 69,710 / 317,020), §8's walk shape, judged as such above. **A walk's first-page wall is
understated here:** the least of three repeats reuses the plan the metered run cached (the stand-in's clock is
frozen, so the query is the same), so the uncached first page's wall is line A's figure, 70–131 ms at 50,000 rows
([ap:BQKQDF] item 79(3)); its steps above are the uncached run's. The unindexed key is still not refused (v1 keeps
its leniency, §8): a strict known failure.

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

## B10 · the Reader stopped, frozen, flooded and fed slow callers under the whole load (rig `b10`, leg 4)

Today's branch host with the Reader on (commit `fe9b5b8d`, tree `4aec98d2`: K0, F, A, B; the scratch start override
`--reader on`; rows and sync inline), 2026-11-28 09:58 EST, the machine to this run alone (load average 17.0, max
27.2; 4% of 192 cores busy). 100,000 records cloned from the live shape (cold start 33.2 s; the Catalog's first
build 52.0 s, awaited before anything is measured); 500 stand-ins in the live role mix; 150 streaming for 435 s
(started together), the 200 callers of `callers.MIX` (today's v1 calls, through the Reader) and one Send a second
from a probe process. Line B's four cases run in turn, every one under streaming (`streams: all`); then the callers
alone (`readers_only`: every stream ended, the core 13% busy). p99 ms; B1 at the stand-ins, B2/B3/B4 at the probe,
B3–B5 at the callers, B6 the host's own slow steps:

| phase | s | B1 hook | B2 Send (host) | B6 longest | busy | B3 session · state | B4 cards · walk | B5 page | callers failed | Reader: handed / refused / busy | CPU core / Reader |
|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | 61 | 3,374 | 8,570 (≤ 20) | 152 | 99.9% | 9,472 · 9,892 | 10,951 · 32,775 | 11,411 | 348 of 1,710 | 1,284 / 0 / 0 | 0.61 / 1.78 |
| stopped (back after 11.1 s) | 50 | 2,966 | 5,935 (≤ 20) | 185 | 99.9% | 8,711 · 8,701 | 8,717 · — | 11,375 | 880 of 1,468 | 675 / 160 / 0 | 0.61 / — |
| frozen 60 s | 74 | 3,743 | 9,664 (≤ 20) | 183 | 99.9% | none answered | none answered | none | 1,942 of 2,296 | 358 / 695 / 48 | 0.58 / 0.48 |
| recovered | 26 | 3,758 | 7,494 (≤ 20) | 253 | 99.9% | none | none | none | 626 of 753 | 406 / 0 / 130 | 0.73 / 2.51 |
| flooded (600 at once) | 51 | 3,680 | **17,511** (≤ 50) | 172 | 99.9% | none | none | none | 1,794 of 1,977 | 1,192 / 44 / 791 | 0.64 / 2.23 |
| slow and abandoned (16, 64) | 41 | 3,498 | 8,650 (≤ 20) | 68 | 99.9% | none | none | none | 1,062 of 1,259 | 732 / 0 / 301 | 0.65 / 2.20 |
| readers only | 61 | (stragglers) | **97** (≤ 100) | 156 | 12.6% | none answered | none answered | none | **3,094 of 3,485** | 1,640 / 0 / 1,267 | 0.09 / 1.78 |

- **B1, B2 and B6 fail in every phase, the baseline included:** W1's write path saturates the core (busy 99.9%), as
  without the Reader (W1, above). Every step over 100 ms is the core's own: `NativeSession.stdout` read batches (up
  to 253 ms, after the freeze) and `Supervisor.run`'s clock pass (121–172 ms, B8). R1 and R2 address the write path;
  B10's own bars can be judged only after them.
- **The Reader's failures leave the core where its baseline is, but for one:** stopped and frozen leave B1, B2 and
  B6 at the baseline's level (the restart took 11.1 s, because its backoff timer and the fork round trip wait in the
  saturated loop). **The flood doubles B2** (17.5 s against 8.6 s): the front door accepts and reads each of the 600
  connections on the core's thread before it hands one off or refuses it, so Sends queue behind them, and 760
  connects found the listen backlog full (`HostNotSent`).
- **The Reader at the real mix, with the core idle** (`readers_only`), is item 73's finding measured: 89% of the
  callers' calls failed (2,460 `ReaderUnavailable`, 1,267 of them its own busy refusals; 626 past their 12 s page
  deadline), every one of the probe's `session` and `live` questions was refused or timed out, and the Reader ran
  at 1.78 cores. Under the storm its verbs answered at about 9–11 s p99. Quiet, one call at a time, the same verbs
  are fast (below), so this is capacity, not cost: small questions are refused behind the mix's heavy pages. **This
  mix is today's v1 calls**, before line C's conversions to questions; the post-C mix is the next measurement.
- **The write-ahead log grows while the read storm lasts** (it can never restart): 6.75 MB at the start, 2.8 GB at
  the end of the freeze (25,405 of 685,602 frames checkpointed: the frozen Reader's snapshot pins it), **7.6 GB** at
  the end. Item 33's check: 20 s after the run 555 frames were still held while the Reader still ran 11 requests; at
  30 s every frame was checkpointed and the log still (**passes**). The file keeps its 7.6 GB (shrinking it is line
  E's store setting, item 33). Run 1 (09:42, the same host but `97da379e`, streams too short for the last two cases)
  grew it to 3.4 GB and missed by 116 frames at 30 s, with 9 Reader requests still running.
- Throughput holds: 1,000,788 frames written, all indexed, caught up 0.34 s after. The core's memory 6,898 MB at
  most (B9, unchanged).

Quiet, the Reader on, each read alone with 500 stand-ins idle (run 1, 09:42 EST; p50 / p99 ms): `state` 0.8 / 1.3,
`session` 1.3 / 4.1, `live` as cards (500) 10.6 / 12.0, `health` 2.2 / 5.1, `program_activity` 15.9 / 17.0, a
`list` page 27 / 60 (max 978), the live walk (5 summary pages) 72 / 77, the Managers 119 / 124, the 7-day window
1.7 s, the 14-day full-record walk 3.2 s, the all-time summary walk 31.4 s (1,000 pages). So quiet B3 and B4 hold,
and B5's page p99 is 60 ms. Evidence: `oc-scratch/opencode-companion/host-architecture-f/b10-run2/` and `b10/`
(`b10.json`, `b10.md`). Command: `CLAUDE_RIG=b10 CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh
scripts/claude_rig/test_rig.py` (background, about 13 minutes).

## B10 at the mix after line C (rig `b10`, leg 6, 2026-11-28 13:09 EST)

The branch's head `52302577` (tree `cbb16671`: K0, F, A and A2, B, C1–C4, R1, D2) with the Reader on, **rows in file
mode** (R1's projector) and sync inline; the machine to this run alone (load average 6.7, max 8.2; 3% of 192 cores
busy; no other rig, no Conversation view lane). 100,000 records (cold start 32.7 s; the Catalog's first build 40.6 s,
awaited); 500 stand-ins; 150 streaming for 435 s; the 200 callers of **`callers.MIX` after line C** (each converted
caller asks its question, each row's source in the docstring; the App's rows, line D's, still v1); one Send a second
from the probe. Against leg 4 two things changed: the mix and the rows mode. p99 ms:

| phase | s | B1 hook | B2 Send (host) | B6 longest | busy | B3 state · seat_facts · quota | B3 session (probe) | B4 cards · walk | B5 list · question page | callers failed | Reader: handed / refused / busy | CPU core / Reader |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | 62 | 1,735 | 3,714 (≤ 10) | 81 | 99.9% | 6,178 · 5,667 · 6,246 | 5,725 | 11,156 · 31,117 | 9,189 · 8,078 | 46 of 2,006 | 1,726 / 0 / 0 | 0.33 / 1.75 |
| stopped (back after 10.1 s) | 43 | 4,717 | 6,401 (≤ 10) | **3,011** | 99.9% | 5,792 · 4,416 · 5,999 | 6,797 | 8,680 · 24,809 | 7,890 · 7,290 | 370 of 1,582 | 1,038 / 143 / 0 | 0.40 / — |
| frozen 60 s | 64 | 1,907 | 4,450 (≤ 20) | < 50 | 99.9% | 8,891 · — · 9,625 | none answered | none | 10,154 · — | 2,276 of 2,976 | 305 / 924 / 0 | 0.33 / 0.22 |
| recovered | 25 | 1,856 | 3,762 (≤ 20) | 180 | 99.9% | none | none | none | none | 471 of 661 | 308 / 0 / 40 | 0.36 / 2.14 |
| flooded (600 at once) | 31 | 1,860 | 5,391 (≤ 20) | < 50 | 99.9% | none | none | none | none | 800 of 1,040 | 884 / 44 / 490 | 0.34 / 2.05 |
| slow and abandoned (16, 64) | 41 | 1,866 | 4,521 (≤ 20) | 67 | 99.9% | none | none | none | none | 1,028 of 1,390 | 653 / 0 / 219 | 0.34 / 2.03 |
| tail | 104 | 1,885 | 4,272 (≤ 20) | 105 | 99.9% | 11,953 · — · — | none | none | none | 2,024 of 2,893 | 1,118 / 0 / 5 | 0.31 / 1.86 |
| readers only | 61 | (stragglers) | p50 11.6, max 3,031 (≤ 50) | < 50 | 13.9% | 11,767 · 10,751 · 7,802 | 10,306 | 11,732 · 47,352 | 11,909 · 10,779 | **240 of 1,455** | 1,012 / **0 / 0** | 0.07 / 1.77 |

- **B1, B2 and B6 fail in every streaming phase.** The core is 99.9% busy in all of them although the row projection
  runs in its own process: inline sync keeps W1's write path on the core's thread (R2's group mode, still being
  tuned, is the next measurement). Against leg 4 B1 and B2 are about halved (1.7–1.9 s against 3.0–3.8 s; 3.7–6.4 s
  against 5.9–17.5 s) and the longest steps are mostly lower (`NativeSession.stdout` batches, 66–180 ms), but for one
  **3,011 ms step in `BaseSelectorEventLoop._accept_connection` while the Reader was stopped**, 5.3 s after the kill,
  on the CPU (the core's 2 s sample over it 105% busy against about 33% around it). **The rerun below shows what it
  is: a full garbage collection** over the core's whole heap, which file mode never freezes.
- **The flood** raises B2 1.45 times (5.4 s against 3.7 s; leg 4: 2 times); 251 connects found the listen backlog
  full (`HostNotSent`), and the Reader refused 452 of the 600 as busy.
- **The Reader at the mix after line C, with the core idle** (`readers_only`, item 73): it **refuses nothing** (0 of
  1,012 hand-offs; leg 4 at today's mix: 2,460 refusals, 89% of calls failed) but **serves nothing within budget**:
  every verb's p99 is 7.8–11.9 s at the callers and 10.3–11.7 s at the probe, 240 of 1,455 calls (16%) passed their
  12 s deadline (`HostReplyLost`: no reply in time), 135 requests were queued at the end, and the Reader answered
  16.5 a second at 1.77 cores: about 107 ms of its CPU per answer, against 27 ms for a quiet list page. So it is
  capacity, as at today's mix, now as queueing rather than refusal. By count × quiet cost, **73% of its work is the
  App's rows** (line D's, not converted yet: the live set 38%, Programs 30%, Managers 6%), wait loops 8.5%, views and
  tools 7% (`view --running`'s whole read never got its first page inside 12 s), seat starts 6%.
- **The write-ahead log**: 8 MB at the start, 2.0 GB at the end of the freeze (13,392 of 484,841 frames checkpointed:
  the frozen Reader's snapshot pins it), 7.25 GB at most; 20 s and 30 s after the run every one of 1,759,226 frames
  was checkpointed and the log still (item 33 **passes**). The file keeps its 7.25 GB.
- Throughput holds: 1,000,490 frames written and indexed, caught up 0.34 s after. The core's memory 6,883 MB at most
  (B9 unchanged).

Quiet, the Reader on, each read alone with 500 stand-ins idle (p50 / p99 ms): `state` 0.7 / 1.2, `session` 1.3 /
3.7, `seat_facts` 3.0 / 4.1, `quota` 3.1 / 3.5, `live` as cards (500) 9.9 / 10.3, `health` 0.9 / 1.6, a v1 `list`
page 27 / 53, a question page 18 / 26; whole selections: `inventory by socket` as cards 0.9 (one page), `by fault`
1.3, `by role` Manager as summaries 703 (37 pages, 3,645 rows), the NOW window 1.2 s (48 pages), the 7-day window
1.6 s (61 pages), the 14-day full-record walk 3.0 s, every record as summaries 31.1 s (1,005 pages). Quiet B3 and B4
hold; a question page holds B5, a v1 page is just over (53 ms). Evidence:
`oc-scratch/opencode-companion/host-architecture-f/b10-postc/` (`b10.json`, `b10.md`), log `b10-postc.log`; the toy
smoke `smoke-b10-postc/`. Command: `CLAUDE_RIG=b10 CLAUDE_RIG_ROWS=file CLAUDE_RIG_HOST_REF=<sha>
CLAUDE_RIG_OUT=/abs/out bash scripts/run_tests.sh scripts/claude_rig/test_rig.py` (background, about 13 minutes).

**The rerun on `19e0537e`** (tree `aafd7f1d`: R2 merged, its group sync off; rows file, sync inline; 13:47 EST, after
waiting 523 s for another rig and 90 s for Conversation view's lane, then alone: load average 14.4, max 41.0; 3% of
the cores), with the rig host's collection recorder (`rig_gc`), repeats run 1: B1 1.7–3.6 s, B2 3.2–5.6 s and the
core 99.9% busy under the streams; in `readers_only` 0 refusals, 64 of 1,881 calls (3.4%) past their deadline, p99
7.4–11.9 s for every verb, the Reader at 1.75 cores answering 21 a second, 139 queued; B2 with the core idle 7.2 /
46.7 ms (n 64: B2 holds). **The core's one full (generation 2) collection took 2,090.9 ms, inside the run's one long
step (2,095 ms, a `NativeSession.stdout` batch, again in the `stopped` phase)**; the other 405 collections took
349 ms together. Only 375 objects were frozen: inline mode's `Host.backfill_rows` calls `gc.freeze()` on the
retained start-up heap, and file mode starts no such task, so a full collection walks all of it (6.9 GB). Every
other step over 50 ms was a `NativeSession.stdout` batch (53–281 ms). The log reached 5.9 GB, all checkpointed and
still at 20 and 30 s. Evidence: `host-architecture-f/b10-head-gc/` (`summary.md`, `b10-file-inline/b10.json`).

## B10 at the mix after lines C and D (rig `b10`, leg 7, 2026-11-28 15:40 EST)

The branch's head `ec9c00b8` (tree `966d61c0`: merge 21, carrying line D's held rows and line E's leg 3, slices 6–10)
with the Reader on, **rows in file mode and sync inline**; the machine to this run alone (20:40–20:53Z; load average
15.1, max 41.6; 3.2% of 192 cores; no other rig, no Conversation view lane). 100,000 records (cold start 32.1 s; the
Catalog's first build 43.2 s, awaited); 500 stand-ins; 150 streaming for 435 s; the 200 callers of **`callers.MIX`
after lines C and D**: the App's Programs list follows its held rows (`HeldMirror`: `health`, the live set, `changes`
to its end; the 7-day window and its program cores read whole only once), filled once before the load as line D's
four-tab proof fills them (7,455 rows in 2.1 s). Driver `ad58dd4e`. p99 ms:

| phase | s | B1 hook | B2 Send (host) | B6 longest (its GC) | busy | B3 state · seat_facts · quota | B3 session (probe) | B4 cards · walk | B5 list · question · changes page | callers failed | Reader: handed / refused / busy | answers a second | CPU core / Reader |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| warm-up | 30 | 2,133 | 3,578 (≤ 20) | 60 (0) | 99.9% | 5,643 · 3,756 · — | 5,046 | 7,577 · 24,367 | 7,922 · 3,162 · 5,173 | 0 of 1,022 | 871 / 0 / 0 | 25.6 | 0.33 / 0.98 |
| baseline | 61 | 1,806 | 3,332 (≤ 10) | 253 (0) | 99.9% | 4,936 · 3,493 · 4,405 | 4,654 | 7,042 · 27,700 | 9,494 · 5,744 · 5,384 | 20 of 2,069 | 1,784 / 0 / 0 | 29.9 | 0.32 / 1.36 |
| stopped (back in 6.2 s) | 40 | 1,296 | 2,578 (≤ 20) | < 50 | 99.9% | 3,944 · 3,885 · 5,164 | 3,811 | 8,829 · 23,857 | 10,524 · 4,710 · 5,014 | 306 of 1,554 | 1,089 / 110 / 0 | 22.7 | 0.33 / — |
| frozen 60 s | 65 | 1,802 | 4,344 (≤ 50) | 58 (0) | 99.9% | 3,720 · — · 4,193 | 4,662 | 9,955 · 21,817 | 5,472 · 2,648 · — | 2,548 of 2,995 | 375 / 1,116 / 0 | 4.1 | 0.30 / 0.17 |
| recovered | 24 | 1,817 | 3,372 (≤ 10) | 170 (0) | 99.9% | 6,082 · 3,032 · 3,318 | 5,180 | 5,669 · 25,067 | 8,812 · 3,862 · 4,114 | 2 of 769 | 679 / 0 / 0 | 34.3 | 0.36 / 1.10 |
| flooded (600 at once) | 21 | 1,203 | 3,492 (≤ 10) | < 50 | 99.9% | 6,080 · — · — | 3,462 | — · — | 8,271 · — · 4,810 | 605 of 829 | 930 / 43 / 316 | 27.3 | 0.36 / 1.85 |
| slow and abandoned (16, 64) | 41 | 1,238 | 2,992 (≤ 10) | 85 (0) | 99.9% | 10,832 · 3,306 · 9,362 | 10,764 | 8,885 · — | 11,999 · 4,721 · — | 282 of 1,106 | 922 / 0 / 0 | 23.2 | 0.33 / 1.67 |
| tail | 132 | 1,285 | 2,774 (≤ 50) | < 50 | 99.9% | 4,389 · 4,868 · 5,635 | 4,098 | 9,204 · 26,124 | 10,113 · 6,092 · 5,595 | 22 of 4,475 | 3,729 / 0 / 0 | 28.4 | 0.32 / 1.23 |
| readers only | 61 | (stragglers) | 72 (≤ 20) | < 50 | 8.3% | 3,492 · 2,171 · 3,823 | 2,634 | 7,878 · 23,759 | 11,258 · 1,448 · 3,922 | **28 of 2,977** | 2,598 / **0 / 0** | **42.3** | 0.07 / 1.71 |

- **B1, B2 and B6 fail in every streaming phase**, as in leg 6: inline sync keeps the core 99.9% busy. Every step
  over 50 ms is a `NativeSession.stdout` or `NativeSession.writer` batch (51–253 ms), each with 0 ms of collection
  inside. **This run had no full (generation 2) collection at all** ([433, 39, 0] by generation, 243 ms together;
  375 objects frozen), where leg 6's rerun had one of 2,091 ms. The core's heap is smaller after line E's slice 6 (at
  most 2.6 GB under the load, against 6.9 GB), but file mode still freezes nothing until item 115 lands, so this is
  the collector's heuristic, not a fix.
- **The Reader, with the core idle** (`readers_only`, item 73): it refuses nothing (0 of 2,598 hand-offs) and
  answers **42.3 a second at 1.71 cores** (leg 6: 16.5–21 at 1.75–1.77), about 40 ms of its CPU an answer (leg 6:
  107); 28 of 2,977 calls (0.9%; leg 6: 16% and 3.4%) passed their 12 s deadline and 45 were queued at the end.
  **B3–B5 still miss** at the callers, p99 (p50): `state` 3,492 (1,025), `seat_facts` 2,171 (1,737), `quota` 3,823
  (2,435), a v1 page 11,258 (2,878), a question page 1,448 (934), a `changes` page 3,922 (1,138); at the probe
  `session` 2,634 and the live set as cards 7,878. Everything those callers asked costs about 5.2 s at its quiet
  cost, against the Reader's 104 CPU-seconds in the phase: queueing and the cost of concurrency, not the reads' own.
- **Where the Reader's work goes** (`work_share`, count × quiet cost; the 297 receipts, which no quiet probe prices,
  at `state`'s): the App 61% (its live set 40%, the open conversation 8.5%, the Managers 5.3%, **Programs 4.6%**
  against leg 6's 30%, state 1.8%), wait loops 23%, seat starts 8.6%, timers 4.9%, views and tools 2.8%. Leg 6's
  three App rows (live, Programs, Managers) fell from 73% to 50%.
- **The flood** raised B2 at the probe 1.05 times (3.5 s against the baseline's 3.3 s; leg 6: 1.45); 355 connects
  found the listen backlog full, and the Reader refused 258 as busy and 43 as not taking requests.
- **The write-ahead log**: 1.54 GB at the end of the freeze (992 of 373,256 frames checkpointed: the frozen Reader
  pins it), 1.75 GB at most; 20 s and 30 s after the run every frame was checkpointed and the log still (item 33
  **passes**); the file keeps its size.
- Throughput holds: 1,001,214 frames written and indexed, caught up 0.36 s after. The core's memory: 6,869 MB when
  the Catalog began serving (the first build's inventory), at most 2,605 MB under the load.

Quiet, each read alone with 500 stand-ins idle (p50 / p99 ms): `state` 0.8 / 1.3, `session` 1.4 / 4.4, `seat_facts`
3.1 / 3.9, `quota` 3.2 / 6.0, `live` as cards 8.8 / 11.7, a v1 page 27 / 63, a question page 19 / 26, **a `changes`
page of 100 summaries 3.5 / 5.2**; whole selections: the live set 64, the Managers 112, by role 699, the NOW window
1,249, the 7-day window 1,686, every record as summaries 31.4 s. Evidence:
`oc-scratch/opencode-companion/host-architecture-f/leg7/b10-file-inline/` (`b10.json`, `b10.md`), log
`leg7/b10-file-inline.log` (1 passed, 767 s); the toy smoke `leg7/smoke-b10/`. Command:
`CLAUDE_RIG=b10 CLAUDE_RIG_ROWS=file CLAUDE_RIG_SYNC=inline CLAUDE_RIG_HOST_REF=ec9c00b8 CLAUDE_RIG_OUT=/abs/out bash
scripts/run_tests.sh scripts/claude_rig/test_rig.py` (background, about 13 minutes).

**Group mode's B10** (leg 7, 16:25 EST): merge 22's head `c98f694c` (tree `7cf024b3`: R2 leg 4's group-sync tuning,
the 100 ms read-coalescing window, the flush budget and the checkpoint-tail rule), the Reader on, rows in file mode,
**`CLAUDE_RIG_SYNC=group`**, the same rig and mix (driver `0f2f1d16`, whose b10 path is `ad58dd4e`'s). Machine:
21:24:57–21:37:59Z after waiting 1,555 s for line E's targeted tests; **Conversation view's U25-U26 browser lane ran
beside it from 21:29:20Z** (6 s into the baseline phase) to past its end; load average 16.1 (max 27.4), 4.4% of 192
cores. 100,000 records (cold start 32.6 s; first build 31.7 s); the held rows warmed in 2.2 s. p99 ms:

| phase | s | B1 hook | B2 Send (host) | B6 longest | busy | B3 state · seat_facts · quota | B3 session (probe) | B4 cards · walk | B5 list · question · changes page | callers failed | Reader: handed / refused / busy | answers a second | CPU core / Reader |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| warm-up | 31 | 514 | 841 (≤ 200) | < 50 | 78% | 2,596 · 1,940 · 2,319 | 2,885 | 7,205 · 15,922 | 10,439 · 2,039 · 3,473 | 12 of 1,318 | 1,148 / 0 / 0 | 34.6 | 0.98 / 1.73 |
| baseline | 61 | 255 | 346 (≤ 100) | < 50 | 92% | 2,655 · 1,344 · 1,986 | 2,104 | 8,262 · 19,724 | 4,883 · 4,352 · 4,489 | 28 of 2,569 | 2,239 / 0 / 0 | 37.0 | 1.11 / 1.75 |
| stopped (back in 1.2 s) | 32 | 145 | 138 (≤ 100) | < 50 | 80% | 1,506 · 1,474 · 2,404 | 1,347 | 5,334 · 10,292 | 3,344 · 790 · 3,130 | 250 of 1,849 | 1,449 / 58 / 0 | 42.8 | 1.00 / — |
| frozen 60 s | 62 | 141 | 160 (≤ 200) | < 50 | 81% | none answered | none | none | none | 3,622 of 4,255 | 168 / 1,592 / 0 | 0.0 | 1.00 / 0.00 |
| recovered | 15 | 124 | 89 (≤ 50) | < 50 | 85% | 4,530 · — · 3,948 | 4,340 | 7,885 · — | 6,421 · — · — | 4 of 520 | 447 / 0 / 0 | 41.1 | 1.10 / 1.94 |
| flooded (600 at once) | 18 | 209 | 95 (≤ 50) | < 50 | 83% | 11,981 · — · 2,652 | 3,353 | — · — | 4,439 · — · — | 292 of 457 | 660 / 233 / 221 | 21.3 | 1.02 / 1.79 |
| slow and abandoned (16, 64) | 41 | 95 | 68 (≤ 50) | < 50 | 83% | 10,741 · 2,931 · 2,803 | 11,851 | 8,576 · — | 11,966 · 9,552 · — | 446 of 1,318 | 905 / 0 / 14 | 23.2 | 1.02 / 1.79 |
| tail | 179 | 123 | 130 (≤ 50) | < 50 | 84% | 2,862 · 3,829 · 3,855 | 2,599 | 8,253 · 20,727 | 4,809 · 4,769 · 4,227 | 90 of 7,475 | 6,402 / 0 / 0 | 36.1 | 1.02 / 1.73 |
| readers only | 62 | (stragglers) | 73 (≤ 50) | < 50 | 11% | 2,199 · 2,014 · 3,150 | 2,219 | 7,318 · 16,904 | 4,296 · 1,287 · 2,063 | 32 of 2,973 | 2,614 / 0 / 0 | 41.6 | 0.17 / 1.76 |

- **B6 holds in every phase**: not one core step of 50 ms or more in the whole run (inline: 51–253 ms batches), and no
  full collection ([68, 6, 0] by generation, 50 ms together; 375 objects frozen: file mode still freezes nothing,
  item 115).
- **B1 and B2 still fail, but 7–14 times and 6–30 times lower than inline**: B1 p99 87–514 ms (inline 1.2–2.1 s), B2
  at the probe 68–841 ms (inline 2.6–4.3 s), the core 78–92% busy (inline 99.9%). Against R2's own W1 in group mode
  (B1 90 ms, B2 91 ms) the baseline's B1 is 2.8 times and B2 3.8 times higher: the read storm's front door rides the
  same loop. The Reader's four cases leave B1 and B2 at or below the baseline (the refused callers stop asking).
- **The write-ahead log reached 21.8 GB** (5,281,532 frames; inline 1.75 GB): 3.8 GB of file at the start (945 frames
  in use), 6.05 GB through the freeze (1,268,403 frames, 171,158 checkpointed), then about 65 MB a second from the
  thaw to the end of the streams without one restart while the read storm ran. 20 s and 30 s after the run every
  frame was checkpointed and the log still (item 33 **passes** as written); the file keeps its 21.8 GB on disk until
  a clean restart (clarification 114(4)).
- **The Reader is as in inline mode**: in `readers_only` 0 refused, 41.6 answers a second at 1.76 cores, 32 of 2,973
  calls past their deadline, B3–B5 missed as before (`state` p99 2,199 ms, a v1 page 4,296, a question page 1,287).
- Throughput holds: 1,002,397 frames indexed, caught up 0.38 s after; the core's memory 2,621 MB when the Catalog
  began serving, at most 2,651 MB under the load. Evidence: `leg7/b10-file-group/` (`b10.json`, `b10.md`), log
  `leg7/b10-file-group.log` (1 passed, 750 s); the toy smoke `leg7/smoke-b10-group/` (B1, B2 and B6 held at toy
  scale). Command: the same as above with `CLAUDE_RIG_SYNC=group CLAUDE_RIG_HOST_REF=c98f694c`.

## The Reader profiled (rig `reader`, leg 7, clarification 122, 2026-11-28 16:54 EST)

Merge 24's head `dcaea96e` (tree `ec92322b`), rows file, sync group, the Reader on with the rig's profile inside it
(`host_main.ReaderProfile`), driver `dff61fb8`; B10's rig (100,000 records, 500 stand-ins, the mix after lines C and
D). Spans: `load` (150 streaming and the 200 callers, 245 s), `readers_only` (61 s), then, callers stopped and the
core idle, one cycle of the mix's reads (`SWEEP_CYCLE`: `state`, `session`, `seat_facts`, `quota`, the live set as
cards, a v1 live page, a question page, a `changes` page) at 1, 2, 4, 8 and 50 closed-loop callers for 30 s each, and
the App's live poll from 8 tabs against one shared walk. Machine: 21:54–22:07Z, load average 12.3 (max 26.6), 3.6%
of 192 cores. **Overlaps:** Conversation view's lane until about 21:59:03Z (the setup and `load`'s first 70 s) and
R2 leg 6's 30 s smoke 21:57:56–21:59:01Z (`load`'s first 65 s); `readers_only` and every sweep span ran after both.

| span | answers a second | Reader cores | CPU ms an answer | of which system (cores) | voluntary switches a second | mean request: wall · CPU · inside SQLite · waiting (ms) |
|---|---|---|---|---|---|---|
| load | 37.4 | 1.74 | 46.4 | 1.34 | 54,027 | 405 · 45 · 391 · 360 |
| readers only | 39.7 | 1.71 | 43.0 | 1.32 | 53,199 | 397 · 41 · 386 · 356 (queued 1,074 more) |
| 1 caller | **129.9** | 0.79 | **6.1** | 0.00 | 170 | 5.5 · 5.6 · 0.9 · 0 |
| 2 callers | 109.9 | 1.09 | 10.0 | 0.10 | 10,433 | 14.3 · 9.2 · 8.7 · 5.1 |
| 4 callers | 27.4 | 1.46 | 53.5 | 0.93 | 42,624 | 138 · 52 · 130 · 86 |
| 8 callers | **9.8** | 1.73 | **176** | 1.43 | 57,386 | 809 · 174 · 800 · 635 |
| 50 callers | 10.0 | 1.76 | 177 | 1.47 | 58,595 | 1,597 · 175 · 1,587 · 1,422 (queued 3,240 more) |
| live poll, 8 tabs every 3 s | 11.9 | 0.134 | 11.3 | 0.00 | 20 | 10.3 · 10.5 · 1.5 · 0 |
| live poll, 1 shared walk every 3 s | 1.7 | 0.019 | 11.2 | 0.00 | 3 | 9.8 · 10.0 · 1.4 · 0 |

- **A lock convoy, not capacity.** Each added caller past one makes the Reader slower: 130 answers a second at one
  caller, 10 at eight. The CPU an answer climbs 29 times (6.1 → 176 ms), almost all of it system time, with about
  57,000 voluntary context switches a second. Under the real mix (`readers_only`) a request's wall is 97% inside
  SQLite calls, but its own CPU is a tenth of that: it waits.
- **The lock is the interpreter lock.** Sampled from `/proc/PID/task/TID/syscall` every 10 ms (`Blocked`), 14.3 of
  the 16 query workers are in `futex` on average, about 12.5 of them on three adjacent words at
  `/usr/bin/python3.12` +0x748280–8: inside `_PyRuntime`, 77,504 bytes into the main interpreter's state, where its
  interpreter lock lives. Python's `sqlite3` releases that lock around every `sqlite3_step` and takes it back for
  each row, so 16 workers hand it over on every row (line B's `StatementBudget` docstring already saw "the workers
  trade the interpreter lock on every row"). With one caller nothing waits (0 ms, 170 switches a second).
- **Threads:** 19 (16 query workers, 1 bulk worker, the loop, the profile's writer). The 1.71 cores are the query
  workers (1.66: user 0.34, system 1.32) and the loop (0.04); the bulk worker idles.
- **Per call kind under the mix:** the live set as v1 summary pages 44% of the Reader's CPU (232 ms of CPU and
  2.25 s of wall a page, against 9.4 ms alone), `view --running`'s every-record read 28%, the Managers by role 11%,
  `state` 7%, `quota` 4%. JSON decoding and encoding stay at 1–14 ms a request in every span.
- **The App's live poll:** 8 tabs out of step cost 0.134 cores and 65 ms a walk (p99 176) with nothing else running,
  against 0.019 cores for one shared walk: 7 times the work, cheap alone. It is 40–44% of the Reader's work under
  the mix only because every page then costs 25 times its CPU.
- The profile's own cost (two clock reads per row and statement) leaves `readers_only` within 6% of the unprofiled
  B10 runs (39.7 against 41.6–42.3 answers a second, 43 against 40 ms an answer). Evidence: `leg7/reader-file-group/`
  (`reader.json`, `reader.md`), log `leg7/reader-file-group.log` (1 passed, 778 s); the toy smoke `leg7/smoke-reader/`
  (the same collapse at 2,000 records: 255 answers a second at 1 caller, 28 at 8). Command: `CLAUDE_RIG=reader
  CLAUDE_RIG_ROWS=file CLAUDE_RIG_SYNC=group CLAUDE_RIG_HOST_REF=dcaea96e CLAUDE_RIG_OUT=/abs/out bash
  scripts/run_tests.sh scripts/claude_rig/test_rig.py` (background, about 13 minutes).

## A walk's first page, timed uncached (leg 7; leg 4's caveat)

`scripts/test_claude_cost_reads.py` now clears line A's cached walk plans before each timed run of a walk's first page
(`uncached_plans`), so every run builds its plan as a caller's own first page does, and records the cached wall
beside it. On the 500,000-record window store (`CLAUDE_COST_SIZES=5000,100000 CLAUDE_COST_WINDOW_SIZE=500000`, worktree
at `dff61fb8`, 22:09–22:11Z, alone): the large selection's first page (W = 50,010) takes **70.6 ms uncached**, against
the 3.4 ms the cached repeats reported, within its §8 allowance (a·W·log₂W + 50 = 128 ms; line A's uncached 70–131 ms,
item 79(3)); its later pages 3.2–3.3 ms (4,440 steps each). The sparse window's (W = 10) is 0.48 ms uncached, 0.45
cached. 11 passed, 1 strict known failure (the refusal case), 129 s. Evidence: `leg7/cost-leg7.log`, `cost-leg7.xml`.

## The whole Reader, counted; crash and powercut on merge 29 (leg 8, 2026-11-29)

Line B leg 3's Reader is a front and N=4 single-threaded query processes plus a bulk one. The rig now reads the whole
Reader from `health.reader` (`cpu_s` deltas for cores and, over `answered`, CPU per answer; `rss_mb`; the `processes`
rows), `/proc` of `health.reader.pid` only on an older host, the source named, and a `/proc` sum over every Reader
process alive through the span beside it; `ReaderProfile` instruments every Reader process (`_reader_main` and
`_worker_main`), one file per process, and the report merges the query processes' per-call-kind table beside the
front's own. **Proof, toy smokes on `be74e8e7`** (driver `05efbde6`, under the lane lock, load 9–14): `reader` — the
whole Reader's cores match the `/proc` sum within 0.01 in every span (2.265 against 2.267 at 8 callers), the table
filled from the query processes (7–14 kinds, up to 3,859 requests a span; the front answered none), CPU an answer flat
at 2.85–2.95 ms from 1 to 50 callers (290 → 769 answers a second); `b10` — within 0.05 in every phase but the 3 s toy
flood (0.053 against 0.34: each process reports its CPU once a second) and `stopped` (every pid changes: no `/proc`
sum). **`crash` and `powercut` on `5d03dd28`** (group, 16 senders, the kill at 30 s, alone, load 5–7): `crash` 3,027
Sends acknowledged, every receipt `completed`, 0 never delivered, 0 Sends or callback answers twice, 0 callbacks
unanswered, frames 151,276 written = indexed, 160 adopted in 3.6 s; `powercut` (the exact cut, 412 MB cut back, the
log 431 MB to its durable 22 MB) 2,963 acknowledged, all `completed`, 0 never delivered, 0 twice, `store_epoch` 1,
`quick_check` ok. Evidence: `oc-scratch/opencode-companion/host-architecture-f/leg8/`.

## B3–B5 at the host; the callers in their own processes; the door's phases (leg 9, 2026-11-29)

§11 measures "at the host". `b10` and `reader` now judge B3–B5 per phase and kind as line B leg 4 recommended: the
host's own `answer` stage (take() until the reply's last byte, from that phase's `health.reader.stages` delta) plus
the accept, which no host stamp sees. A one-thread probe in its own process measures the accept, from its packet sent
until take(), matched to the scratch host's `CLAUDE_HOST_READER_TRACE`. Beside it: the callers' p99, the host's `drain`
(the callers' own receive) and the probe's end to end (`at-host.md`). A p99 is its histogram bucket's top, so a bucket
straddling a budget is shown as ≈, never as a miss. A request counts when its caller hangs up, so a frozen Reader's
held requests count in the phase after the freeze. The mix's callers now run as the real ones do
(`CLAUDE_RIG_CALLERS_SHAPE`, default `processes`): the App's kinds are threads of one process; each script caller is a
process of its own (one per seat start or tool run, one per wait, and one for the whole load for a context reader or
a bell). `threads` is the old shape. `b10` gains `door_stopped` and `door_frozen`, then `door_recovered`, where the
host's `health.reader.door` names a door and the kit has both cases. Elsewhere they are recorded as "no door on this
host".

**Toy smokes** (leg 8's shapes: 2,000 records, 24 live, 4 streaming, 20 callers, hold and freeze 5 s; group sync, rows
file). Driver and host `44a6f2a0`, each run alone under the lane lock, 05:38–05:50Z, load 9–22 mean.
- `reader`: every span's table is filled (1,045 probe requests, 975 matched to the trace).
  - `load` at the host: B3 state/session 2.55 ms, seat_facts 5.55, quota 7.55; B4 live 2.55; B5 list 30.55, inventory
    20.55, changes 20.55, rows_changed 3.55; the accept p99 0.55 ms. All held.
  - `sweep 50`: B3 at the host 15.3 ms (answer and queue p99 in (10, 15]), while its 50 threads, which share the rig's
    interpreter, saw 105–131 ms with drain p99 70 ms.
- `b10`: `baseline`, `tail` and `readers_only` held at the host, with the accept p99 0.4–0.75 ms. The exception is
  `tail`'s inventory: its bucket, (30, 50], straddles its budget. The receipt on `44a6f2a0` reads it as missed; the
  interval judgment (`4d8e7746`) came after. B1, B2 and B6 held in every phase that sampled them; the 0.2 s toy flood
  sampled no B1 or B2. Both door phases were recorded as "no door on this host: the Reader kit has no
  case_door_stopped or case_door_frozen".

**The shape, before and after**, on the same head: drain is equal in both shapes. In the toy smokes (20 callers) it
is equal within the histogram's 0.25–1 ms. With the whole mix's 200 callers on the toy store (`4d8e7746`, 06:09–06:14Z,
load 7–24 mean, 162 caller processes started, 0 left in a call) the drain p99 is at most 0.5 ms for B3 kinds and at
most 5 ms for pages. At 2,000 records the mix's about 58 calls a second decode too little to contend for one
interpreter. Line B's drain p99 of 11.8–77 ms comes from the full store's walks (`view --running` decodes about
1,000 pages a walk), so the shrink shows only at 100,000 records.

**At 100,000 records** (clarification 138; one pair, no reruns). `reader` with the toy live set (24) and streams (4),
the whole mix's 200 callers and a 300 s load span (a view caller reaches `view --running` on its fifth turn). Host
`89bf8621`, driver `4b65f14b`, the same seed's store, each run alone under the lane lock: threads 06:41–06:51Z (load
15.3 mean, max 40.0), then processes 06:51–07:00Z (load 11.9, max 23.1). In the load span, threads → processes:
- **The callers' receive at the host** (drain p99): state 70 → 1 ms, list 50 → 15, rows_changed 30 → 1, quota 15 → 1,
  changes 15 → 1, seat_facts 5 → 1.
- **At the callers** (p99): state 440 → 12.7 ms, list 472 → 56, health 418 → 6.4, get_context_usage 446 → 1.5, a
  Programs request 905 → 74. Calls offered 21,802 → 24,754 (5 → 0 failed). `view --running`: 3 walks abandoned at the
  60 s deadline → 7 completed, about 34 s each.
- **At the host, processes:** B3 misses (state and session 15.65 ms, seat_facts 20.65, quota 15.65). The Reader
  front's queue holds it (p99 10–15 ms), behind the four query processes' pages (list run p99 50 ms); the accept (p99
  0.65 ms) and the drain (1 ms) do not. B4 live 15.65 held. B5 changes 10.65 and rows_changed 15.65 held; list and
  inventory sit in the (30, 50] bucket at their budget. In the threads shape, a big reply's send waits on its starved
  caller (list send p99 100 ms, answer 100): the old shape inflated even the host's own time.
- **The processes shape holds at the full store:** 371 processes started, at most 157 at once, 0 left in a call; their
  resident memory at most 10.7 GB together, the largest 1.8 GB (a view caller holding a `view --running` walk's 100,500
  rows); start 7.7 s, first build 27.7 s.

Evidence: `oc-scratch/opencode-companion/host-architecture-f/leg9/` (`compare*.md`, the receipts).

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
| B10 | Reader stopped, frozen 60 s, flooded, slow callers: B1, B2, B6 hold; the log back to its size | B1/B2/B6 fail at the baseline already (W1); stopped and frozen leave them there, the flood doubles B2 (17.5 s); log 7.6 GB, all checkpointed and still 30 s after; at the real mix with the core idle the Reader refuses or times out 89% of calls | rig b10 |
| W1 | B1, B2, B6 hold at 150 streaming | **fails** (above) | rig W1 |
