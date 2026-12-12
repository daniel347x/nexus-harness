# Workflowy size: the nightly text measurement and its 50 MB budget line

**Beacon tag:** `opc-workflowy-size`. Related: `opc-archive`
([diagram](opc-archive.md)), whose daily slot starts this check, and which is the only
code that makes Workflowy smaller.

**Scope:** how the size of Dan's Workflowy document is measured and reported today:
`oc.sh wfsize` (`scripts/oc_wfsize.py`), the nightly child the archive timer starts,
the stored budget line `oc.sh managers` shows, and the notice that reaches the
Manager. It observes and reports only: it is not a write limit (the 1 MiB note ceiling
is the NEXUS daemon's) and it deletes nothing in Workflowy.
Measurement and census inventory: commit `5f549d09`, P4 §10 ([ap:XH67GS]).

## The nightly measurement

```mermaid
flowchart TD
    Slot["oc_archive_schedule.scheduled_run<br/>(19:00 UTC archive slot)"]
    Start["start_size_check: oc.sh wfsize --scheduled<br/>detached child; the archive never waits on it"]
    Cache["oc_archive.measure_cache(include_nodes)<br/>nexus_adapter.read_manifest_snapshot: the daemon's<br/>manifest-named nodes-cache snapshot on disk<br/>(strict manifest v1 + snapshot v1, epoch match;<br/>no daemon request, no refresh; one retry if it vanished)"]
    Measure["measure → measure_records<br/>UTF-8 name + note bytes per node, completed included;<br/>each node owned by its nearest record_kinds.program_root_tag();<br/>anchor_ids and manager_session_ids read the roots and blocks"]
    Compare["compare against one named previous-night base<br/>same-day reruns keep that base;<br/>total, added, removed and net together;<br/>a reset is labelled rebaseline"]
    Relay["relay_artifact_lines: oc.sh relay artifacts --json<br/>relay roots never registered or kept past seal (read-only)"]
    Store["~/.local/state/opencode-companion/workflowy-size/<br/>status.json (budget and comparison) · reports/ · nights/<br/>30 nights kept (prune)"]
    Notice["one archive-notice/1 → commit_notice_to_mail<br/>→ Mail.send (sender='archive', author_kind='system_notice')<br/>zero --deliver-size hop, zero .admitted/.seen/.dispatched;<br/>prune serialized under the permanent notices/.notices.lock"]
    Managers["oc.sh managers: workflowy_size_health → status()<br/>'Workflowy: N MB of text against a 50 MB budget (×)'<br/>overdue after 36 h"]
    Census["oc_census (19:30 UTC)<br/>Room.programs · Room.holder('primary') ·<br/>archive-daily-receipt/1;<br/>config/census.json owns the three lines:<br/>finished full program > 4 MB;<br/>old Manager Session block > 30 MB;<br/>archive hold > 3 days"]
    Facts["seal reader over measured root facts and local cards;<br/>archive daily Release facts and schedule/holds.json"]
    Watch["the existing standing-item intake<br/>→ watch seat → card through the Manager"]

    Slot --> Start --> Cache --> Measure --> Compare
    Compare --> Relay
    Compare --> Store
    Relay --> Store
    Compare -- "alerts or relay findings" --> Notice
    Store --> Managers
    Store --> Census
    Facts --> Census --> Watch
```

A bare `oc.sh wfsize` prints a concise text dry measurement of the same cache (budget line, top programs, nodes and Manager Session blocks; `--all` expands, `--json` emits full JSON) and
writes no state. A failure is isolated: `failure()` keeps the last budget line, adds
"size check failed", and never changes the archive run's exit code.

The measurement has no side door into the daemon or the control plane: the snapshot is
read only through `nexus_adapter.read_manifest_snapshot`, the program-root tag comes from
`record_kinds.program_root_tag()` (never a `#prog-root` literal), and AP / Manager-Session
names come from `anchor_ids` and `manager_session_ids`. The notice is the same
`archive-notice/1` object the archive schedule writes: `commit_notice_to_mail` performs
the Mail commit under the one permanent `notices/.notices.lock`, and `--ack`/`prune` act
on the notice's embedded `delivery` state, not on delivery sidecars.

## Reading the numbers

- The budget (50 MB of text) is shown as a multiple. The census reads it as its
  `workflowy` line; this module itself takes no archive action.
- The measured size falls only when the archive's cut, sealed-program archive or
  `carry_forward` deletes nodes from Workflowy; nothing here triggers them.
- The source is the daemon's own on-disk cache snapshot, so the reading is as fresh as
  that snapshot, not live Workflowy.
- Every comparison names its base snapshot path, epoch, timestamp and total. Added
  minus removed equals net; the base total plus net equals the current total.
  Reruns on the same calendar day retain that day's base rather than hiding an
  intermediate comparison. Missing, unreadable or reset comparison state starts an
  explicit rebaseline, with no joined growth claim.
- The existing daily alerts remain: node crossings at 100 KiB, program additions
  over 1 MB and document additions over 2 MB. Baselines stay quiet; reports and their
  compact measurements keep 30 calendar nights, plus an undelivered notice's evidence.
- The nightly report includes every program's size and pure seal-reader root facts,
  not only the largest ten. Manager Session blocks are disjoint top-level children
  beneath Manager Sessions, either one session Dock or a containing block; their
  bytes use the same name-plus-note measure. The census compares each block's newest
  session number with the current primary, read through `Room.holder('primary')`.
- `workflowy:finished`, `workflowy:manager-sessions` and `workflowy:held` name the
  qualifying programs or blocks in their item detail, with size or held time.
  States come from the shared seal reader, `Room.programs`, the archive daily's
  `archive-daily-receipt/1` and the existing Release and held records. Unavailable
  facts stay unknown and do not clear an open item.
  No new mark, archive rule, registry or notice route is introduced.
