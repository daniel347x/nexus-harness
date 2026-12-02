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

## Words, replies and source context

Level 1 contains Dan's turn words and his own App-note spans. Every Reply pill
is split at `User says`: only the words after it enter his turn. Its complete
header, opening excerpt, item key and generated summary become a level-3
`reply-context` document, labelled agent-written, not Dan. His turn links to
the context block and to the exact source message, using the source conversation's
identity; the block links to the message it summarizes.

The Manager's assistant messages are also searchable at level 3 as
`assistant-turn`, author `manager`, one document per native History message.
Only prose is indexed, including prose on a turn that also made tool calls.
The independent History watermark is shown beside level 3's Git watermark.
These records do not meet the Desk's default level-1-and-2 bar.

A named Reply edge means what Dan replied to. An automatic predecessor edge
means only “the message before his”; it carries no relevance or evidence
weight. Named Reply and note links bring their related words into retrieval
and the climb as context, without upgrading the agent's text to Dan's.
`mem show` and `mem walk` keep that distinction.

The Desk grants level-1 authority only when the exact quoted span is located
in `said` words, never because a neighbouring reference is labelled `said`.
Legacy notes without a note date print `date unknown`, return a null JSON
date, and receive no recency discount or invented star date.

Reply backfill rechecks incoming quotations and rebuilds exact-copy links.
An unclear reference migration is reported in the ingest receipt; the safe
context and source-edge corrections still land without guessing a new target.

## The Desk acts as the Manager

The Desk may do whatever the Manager may do, except what must go to Dan. Its
permission page holds his words and the doctrine; `agents/memory/desk.md`
carries the same doctrine into every run. Beside the proxy rulings that rest on
his words (`settled`, `going-ahead`), the Desk has two more outcomes and one flag:

- `decided`: the Desk's own call in the Manager's place. It needs no words of
  Dan's and its stamp says so. Its quotations are still checked, and it is
  refused when all three gate-1 answers are true.
- `to-manager`: a pass-up at the Desk's discretion. It goes at once to the
  current primary with a recommendation and stays open in `desk cards --open`
  until closed. Dan sees it either way.
- `show_dan: true` on a ruling the Desk made itself puts it in the run's one
  finish notice to the primary.

Every run's first message carries Dan's recent conversation with the Manager as
text: his words and the Manager's replies, never tool calls; other messages
show only who sent them. It also carries the Manager's recent turns naming each
program in the batch. A copy is saved as `conversation.md` in the run folder.
`oc.sh desk conversation [--program "[ap:X]"] [--chars N] [--sessions N]
[--per-turn N] [--json]` reads more.

The reader is `scripts/memory/manager_turns.py`. It reads History's archive,
and a Claude Manager's live transcript when that is newer. Its budgets default
to 60,000 characters over two conversations, and 12,000 per program (48,000 for
all programs); set `desk_feed` in the settings overlay to change them.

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
