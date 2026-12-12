# Trimming a conversation out of the live stores

**Beacon tags:** `opc-history`, `opc-stores`, and the focused `opc-trim`.
`scripts/history_trim.py` owns the policy, executor, originals, restore and three
private adapters. `oc_history.py` owns capture, the archive, verification,
read-only original decoding and CLI dispatch. Neighbours:
[opc-host-store.md](opc-host-store.md), [opc-neon-host.md](opc-neon-host.md), and
[opc-delete-guard.md](opc-delete-guard.md).

**The archive format:** `history/archive.sqlite3` runs at schema v3 / turn format v4 (`SCHEMA_VERSION = 3`,
`ARCHIVE_VERSION = 4`): a closed lowercase `sessions.role`, a decomposed `(backend, native_uuid, is_subagent,
agent_id)` identity via H19 `session_ids`, typed `(manager_ordinal, manager_sub_ordinal)` via H19
`manager_session_ids`, and persisted offset-addressed `session_turns(author_kind, segments_json)` that duplicates no
prose. `open_archive` runs the v2→v3 migration metadata-only, never decompressing `bodies` (`oc.sh history migrate`);
`readonly=True` raises `ArchiveMigrationRequired` on an unmigrated v2; `oc.sh history backfill-turns` populates
`session_turns` for historical V1–V3 rows.

**Scope:** the History half of locked P4 rev 2.9. The host's native lane and
managed-delete guard are a separate build. Nothing in the History module deletes
a file under `~/.gemini`, launches `agy`, restarts a host, or writes the native
search index. Its native requests start only when the host advertises
`forget_native`.

## The trim path

```mermaid
flowchart TD
    Timer["oc-history-sweep.timer, daily<br/>oc.sh history sweep"]
    Hand["oc.sh history prune --key K [--now]<br/>oc.sh sessions --prune"]
    Sweep["oc_history.sweep<br/>archive and export, then history_trim.run<br/>trim_enabled and no tripwire halt"]
    Core["history_trim.py<br/>run, plan, trim_one, restore<br/>one R1 to R7 policy, no runtime branches<br/>plan reads lowercase archived sessions.role, typed is_subagent/agent_id"]
    Adapters["Private ClaudeTrim, OpenCodeTrim, NeonTrim<br/>inventory, live, ended, activity, socket, labels, bytes,<br/>can_trim, can_forget, original_members, forget, observe, restore"]
    Locks["history_session_locks over the removal closure<br/>fresh plan for the key"]
    Orig["Full original published atomically and read back<br/>Neon includes annotations and native-index.json"]
    Gate["verified again for every removed key"]
    Forget["adapter.forget<br/>runtime mechanism and witness"]
    Observe["adapter.observe<br/>acceptance is not completion"]
    Stamp["_mark_pruned, export_archive (v3/v4 period images<br/>with session_turns beside sessions and facts),<br/>pack finished program bookkeeping; rebuild restores v1-v4 parity"]
    Pending["Pending: observe on the next run<br/>one-key door waits up to 90 seconds"]
    Unnamed["NeonTrim.unnamed, after forget_native is advertised<br/>500 directory names, 30 quiet days, 20 unnamed conversations;<br/>50 forgotten leftovers and 50 aside ids"]
    Timer --> Sweep --> Core
    Hand --> Core
    Core --- Adapters
    Core --> Locks --> Orig --> Gate --> Forget --> Observe
    Observe -->|"complete"| Stamp
    Observe -->|"not yet"| Pending
    Sweep --> Unnamed --> Orig
```

The public module interface is four functions. No caller imports an adapter.
Inventory and removal are behind that interface, rather than separate runtime
branches inside the planner and executor. The archive's read-only original
reader remains available to conversation and telemetry readers.

The policy is unchanged: a sealed program waits seven days after its seal and
Keep-rule activation, and Keep, its program star, `#oc-persist` and anything live
hold it. Unsealed and freestanding conversations retain their structural,
activity, star, program-reference and live-wait holds. `--now` removes only age.
Every removed conversation still needs the verified compact copy, exported
backup, full original read back, and current owner evidence.

Maintenance admits one executor without excluding captures. Per-session locks
cover its whole removal closure, from the fresh plan through completion stamping.
A changed or enlarged closure stays live. Native writers take no History lock;
the runtime's own effect-time checks retain their existing boundary.

## What each runtime reads, removes and restores

| | Claude Code | OpenCode | Neon |
|---|---|---|---|
| Inventory | Selected host rows, or remembered changes | Native session list and activity status | Indexed stored selections and History's incremental feed |
| Ended | Owner proved gone | Native status idle | Current `card/1` closed with proof |
| Original | Transcript, subagents, run folder, host record | Session info and every message | Every run generation, native own files, annotations, export rows and cut, native index snapshot |
| Removal | Host `forget` with the History decider | Last-moment update-time re-read, then native DELETE | Host `forget`; when `forget_native` is advertised, carries the original's cut and native file witness |
| Completion | Archived state without pending forget | Native DELETE returned | Forgotten card without pending forget |
| Restore | Files without replacement, then host reinstate | Import parents first and compare | On the new host, first reinstate page, files governed by `prior`, id-bound later pages and commit |
| Native-only conversation | Not applicable | Not applicable | Fresh native original, `forget_native`, then check its end; `restore_native` for restore |

A native witness is `{conversation, files: [{path, size, sha256}],
original: {name, sha256}}`. History reads index rows by id with an ordinary
read-only SQLite connection, including the committed WAL state: summary,
parents, chunks, and the metadata-cache entry. The title annotation is an own
file. BLOB columns, including the native protobuf `raw_summary`, are represented
as `{"$bytes":"<base64>"}` without decoding their content. The jetbox file is not
read, and neither cache is rewritten.

## The host owns native removal and restore exclusion

```mermaid
sequenceDiagram
    participant H as History
    participant S as Host
    participant F as Native files and index
    H->>S: export_original pages under one cut
    H->>F: read own files and committed index rows
    H->>H: publish original, read back, verify again
    H->>S: forget with cut and native witness, once capability is advertised
    S-->>H: accepted or typed refusal
    Note over S,F: Host half owns native removal, parking and later index pruning
    H->>S: card by id
    S-->>H: forgotten, with pending until the host finishes
    H->>H: stamp pruned only after completion
```

Before `forget_native` is advertised, execution forget retains its existing
rows-and-run-folder mechanism and takes no native witness. Unnamed scanning and
native-only removal requests do not run. After advertisement, the one host
record owns removal and restore for each native id.

Restore sends its first page before writing a file, with the native witness.
The returned restore id is carried by every later page and the commit.
`prior: removed` permits new native files from archive bytes, staged under
`antigravity-restoring/<restore id>/` and published by no-replace links.
`released` and `none` permit comparisons only. A mismatch is `conflict`.
History compares bytes; the host checks listed file presence at commit.
The host owns rollback after an interrupted restore. History never opens or
links a parked file, and never restores an index row.

## Incremental inventories and bounded sweeps

| Reader | State and bound |
|---|---|
| `Sources.antigravity_list()` | `{store, version}` in History `meta`; at most 50 pages of 200 cards, each committed with its cursor before the next read |
| Stored role or program selection | Indexed host selection, paged |
| Unnamed native sweep | At most 500 selected directory names in lexical order from a wrapping cursor; at most 20 removals after 30 quiet days |
| Forgotten leftovers | At most 50; fresh original, immediate only if nothing was written since forget, otherwise 30 quiet days |
| Index-only orphans | Host-published ids, archived from current index rows before a removal request |
| Aside files | At most 50 host-published ids; originals by parked folder, free names, never replaced |

A changed feed store identity resets the cursor and catches up across runs.
The status says `inventory: catching up`, and the planner sees only inventoried
executions. Directory changes skipped mid-page are met on the next lap.
Pending native requests are checked at the run's end and again next run.
The native lane's files, index cursors, boot-time reclaim and guard are the host
half's responsibility, not a second engine in History.
