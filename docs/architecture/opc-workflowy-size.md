# Workflowy size: the nightly text measurement and its 50 MB budget line

**Beacon tag:** `opc-workflowy-size`. Related: `opc-archive`
([diagram](opc-archive.md)), whose daily slot starts this check, and which is the only
code that makes Workflowy smaller.

**Scope:** how the size of Dan's Workflowy document is measured and reported today:
`oc.sh wfsize` (`scripts/oc_wfsize.py`), the nightly child the archive timer starts,
the stored budget line `oc.sh managers` shows, and the notice that reaches the
Manager. It observes and reports only: it is not a write limit (the 1 MiB note ceiling
is the NEXUS daemon's) and it deletes nothing in Workflowy.

## The nightly measurement

```mermaid
flowchart TD
    Slot["oc_archive_schedule.scheduled_run<br/>(19:00 UTC archive slot)"]
    Start["start_size_check: oc.sh wfsize --scheduled<br/>detached child; the archive never waits on it"]
    Cache["oc_archive.measure_cache(include_nodes)<br/>the daemon's manifest-named nodes-cache snapshot on disk<br/>(no daemon request, no refresh; one retry if it vanished)"]
    Measure["measure → measure_records<br/>UTF-8 name + note bytes per node, completed included;<br/>each node owned by its nearest #prog-root"]
    Compare["compare with last night (state.json.gz)<br/>net change and positive additions;<br/>alerts: node ≥ 100 KiB, program steps of 1 MB,<br/>document steps of 2 MB; first night silent"]
    Relay["relay_artifact_lines: oc.sh relay artifacts --json<br/>relay roots never registered or kept past seal (read-only)"]
    Store["~/.local/state/opencode-companion/workflowy-size/<br/>status.json (budget line) · reports/ · nights/<br/>14 nights kept (prune)"]
    Notice["notice file → oc.sh archive_schedule --deliver-size<br/>→ Manager on duty (local-only route)"]
    Managers["oc.sh managers: workflowy_size_health → status()<br/>'Workflowy: N MB of text against a 50 MB budget (×)'<br/>overdue after 36 h"]

    Slot --> Start --> Cache --> Measure --> Compare
    Compare --> Relay
    Compare --> Store
    Relay --> Store
    Compare -- "alerts or relay findings" --> Notice
    Store --> Managers
```

A bare `oc.sh wfsize` is a dry measurement of the same cache with top-ten tables and
writes no state. A failure is isolated: `failure()` keeps the last budget line, adds
"size check failed", and never changes the archive run's exit code.

## Reading the numbers

- The budget (50 MB of text) is a constant in `oc_wfsize.py`, shown as a multiple; it
  drives no action.
- The measured size falls only when the archive's cut, sealed-program archive or
  `carry_forward` deletes nodes from Workflowy; nothing here triggers them.
- The source is the daemon's own on-disk cache snapshot, so the reading is as fresh as
  that snapshot, not live Workflowy.
