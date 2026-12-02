# Manager memory and the Desk

The memory searches Dan's dated words across Manager Sessions and programs.
Six labelled levels keep his words distinct from Manager records, program records,
claims, Desk rulings and his named Anchor Docks. The Manager has no memory duty.

## Commands and permission

Use `bash scripts/oc.sh mem …` for search, show, walk, verify, status, ingest,
embeddings and claims; `bash scripts/oc.sh desk …` for the Desk, rulings, cards
and program modes. The complete command contract is spec [ap:UPUFQU] §10,
not duplicated here. The Desk's standing permission is [ap:9CZAZP].
The Slice Catalog topic is `opc-memory`.

## Where things live

- Index and derived cache: `~/.cache/opencode-companion/memory/`.
- Small state, run folders, intents and logs: `~/.local/state/opencode-companion/memory/`.
- Claims, compiled `horizon.md`, rulings and `desk-modes.yaml`: `nexus-data/memory/`.
- Settings: `config/memory.json`, overlaid by `~/.config/opencode-companion/memory.json`.

Only levels 4 and 5 live under `memory/`; the other four levels are indexed in
place. Its README describes the levels and who writes each file. Agent-written
claims and rulings are not Dan's words; their quotations are checked against his turns.

## The two timers

Two system unit pairs call the installing checkout's `scripts/oc.sh` as the
installing user:

- `oc-mem-ingest.timer` / `.service`: every 15 minutes, at :13, :28, :43 and :58,
  three minutes after History capture. Ingest skips a run already in progress.
- `oc-mem-claims.timer` / `.service`: daily at 12:30 UTC (07:30 EST), starting
  `mem claims run --no-wait`. Both timers are persistent.

`oc.sh mem timers --install` writes changed units through `sudo -n` and reloads
systemd; it does not enable them. `--install --dry-run` prints all four rendered
units and what differs. `--on` enables and starts both; `--off` disables and stops
both; `--status` shows installed, enabled, active and matching bytes.
Piece F turns them on from the main checkout after the first fill (spec §12).
`oc.sh mem status` includes the same real unit states.

## A second nexus-data writer

The export still owns its program, Dock and report paths. The memory writes only
`memory/` (plus the agreed root README line), under the export's existing lock
through `memory.gitwriter.MemoryWriter`. It stages exact paths, commits as
`nexus-data memory`, recovers an interrupted intent, and never pushes.
See spec [ap:UPUFQU] §6 and nexus-data's `memory/README.md`.
