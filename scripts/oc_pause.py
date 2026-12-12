#!/usr/bin/env python3
"""oc_pause.py — pause or unpause a program on Dan's word, or say whether it is paused (U03, spec [ap:2UPBBM] §5.3).

A pause is Dan's declared intent that an unfinished program is set aside on purpose, resumable and not over: never
sealed by age, never offered for seal, never archived with an old Manager Session, nothing it waits on him for closed.
Its record is one fenced `program_pause` block in the program's root note, holding Dan's acts only (when he paused it,
by whom, through which door, why; when he unpaused it), never a state. Whether a pause is in force is Program Core's
answer (`engine.meta.rules.pause_now` over Program Core's own program view, read on this store through `Room.program`
so a seal, a resume and real work end the pause exactly as Program Core reads them): this script writes the record
and asks; it never decides. It is the record's only writer.

THE CLI CONTRACT (spec [ap:2UPBBM] §5.3, §6.3, §7)

    oc.sh pause "[ap:ROOT]" --by Dan [--why "…" | --why-file F] [--ref "[ap:…]"] [--until ISO|EPOCH] [--via …] [--json] [--dry-run]
                                                                                                            ⏸ Pause
    oc.sh pause "[ap:ROOT]" --undo --by Dan [--ref "[ap:…]"] [--via …] [--json] [--dry-run]          ▶ Unpause
    oc.sh pause "[ap:ROOT]" --status [--json]                                         Program Core's answer, read-only

  --by       always Dan: a pause is set or lifted on his word only (his press in the Manager App, his own terminal,
             or a Manager acting on his recorded word, giving --ref). Any other value is a usage refusal.
  --why      one line (a file's lines are joined into one): why he set it aside. A pause only.
  --ref      one handle, "[ap:…]": the record of Dan's word. An unpause's --ref is reported in the reply, not stored:
             the block holds no field for it.
  --until    an optional timed expiry, a UTC ISO-8601 instant (…Z or an explicit offset) or epoch seconds, after
             now and after paused_at; the pause ends by itself at that moment (LG-197), with zero traffic.
  --via      the door: app:desktop · app:phone · cli (default).
  --undo     ▶ Unpause: sets unpaused_at, unpaused_by and unpaused_via. A later pause rewrites the act fields and sets
             those back to null; the block keeps no history (the journal and the program's diary do).
  --status   Program Core's answer, read fresh now, and the record as it reads it. No lock, no write.
  --json     exactly one JSON object on stdout, whatever happens; the human transcript goes to stderr.
  --dry-run  every precondition checked, then the block it would write is shown; nothing written.

The act, under the seal's own per-program lock (`oc_seal.program_lock`: one press at a time with Seal and Unseal;
a lock still held after its poll refuses `locked`), in this order (§6.3): the root reads; it is a program; its record
is live (still in Workflowy); it is not sealed (`oc_seal_status.sealed_now`); a pause only: nothing of the program is
working (`oc_seal.quiescence`, the seal's own check); the typed record's `rules.pause_now` answer is not already the
asked state (a no-op, nothing written); then the write: `prog_records(kind='pause')` commits FIRST (this is the one
authority; the root note is its projection), then ONE exact-text edit of the root note via `engine.meta.islands`
(the block appended after everything the note holds on the first pause, its mapping edited in place after), never
re-sent, read back by handle, then Program Core's answer after the act. A Workflowy failure after the SQLite commit is
a mirror warning, never a rollback and never a YAML read-back (`FM-3`). An UNKNOWN program status is not a
precondition: only an unknown seal or an unknown quiescence refuses.

JSON reply: the seal scripts' envelope (`oc_seal.Reply`: schema, action, core, program, via, ok, result, outcome,
seal, placement, root_archived, writes, warnings, notes, refusal, star, message) with action pause | unpause | status
and one extra key, `pause`: Program Core's pause answer after the act (`rules.pause_now`'s: null when never paused,
{unknown} when its record cannot be read, else {in_force, since, by, via, why, ref, ended, underlying while in force},
times in epoch seconds).
  result: paused · unpaused · already_paused · not_paused (the no-ops) · would_pause · would_unpause (--dry-run) ·
          status · refused.   writes: note_edit, once a write landed.

Refusal classes: usage · sealed (Unseal it first) · archived (its record has left Workflowy) · unreadable (the root is
in no store) · conflict (not a program, or its program_pause block cannot be read: `oc.sh records_check` names the fix)
· running (working now) · transient (Workflowy or Program Core did not answer, or cannot tell whether it is sealed or
working) · account (Workflowy refused for the account: nothing is re-sent) · locked (another seal, unseal or pause held
the program's lock past the poll) · uncertain (a write may have landed and its read-back did not confirm it).

Exit codes: 0 done, or already so (a no-op says which), a dry run or the status · 2 usage · 3 refused by a precondition
(sealed, archived, unreadable, conflict, running, not_migrated), nothing written · 4 can't tell or transient
(transient, account, locked), nothing written · 5 written, or perhaps written, but its read-back did not confirm it
(uncertain): never re-sent; the next press looks first · 6 `mirror_drift`: the live Workflowy pause record diverged
from the typed cutover baseline before `--verify`; nothing written until `--verify` / `--adopt-late-external` runs.

Doctrine: spec [ap:2UPBBM] §5.1 (the block), §5.3 (this writer), §5.4 (the reader's interface), §6.1–§6.4, §7.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import re
import sys
import time
import traceback
from datetime import datetime, timezone

import oc_meta
import oc_seal
import oc_seal_status
from oc_common import prose_flag

Refusal = oc_seal.Refusal
VIAS = ("app:desktop", "app:phone", "cli")
PLAIN = ("Dan", *VIAS)          # the record's values written unquoted (§5.1); every other value is quoted text
EXITS = {"usage": 2, "sealed": 3, "archived": 3, "unreadable": 3, "conflict": 3, "running": 3,
         "not_migrated": 3, "mirror_drift": 6,
         "transient": 4, "account": 4, "locked": 4, "uncertain": 5}
USAGE = ('oc.sh pause "[ap:ROOT]" --by Dan [--why "…" | --why-file F] [--ref "[ap:…]"] [--until ISO|EPOCH] '
         '[--via app:desktop|app:phone|cli] [--json] [--dry-run]\n'
         '       oc.sh pause "[ap:ROOT]" --undo --by Dan [--ref "[ap:…]"] [--via …] [--json] [--dry-run]\n'
         '       oc.sh pause "[ap:ROOT]" --status [--json]')
clock = time.time               # the writer's clock (paused_at, unpaused_at: UTC, whole seconds); a test sets its own


def _rules():
    from engine.meta import rules
    return rules


def _iso(seconds) -> str:
    """Epoch seconds as the record writes a time (``2026-12-05T14:02:11Z``); ``?`` for none."""
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return "?"
    return datetime.fromtimestamp(float(seconds), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class PauseReply(oc_seal.Reply):
    """The seal's reply envelope (oc_seal.Reply) with its one extra key, ``pause``, and §5.3's exit codes."""

    def __init__(self, action: str, core: str, via: str | None, as_json: bool, out=None):
        super().__init__(action, core, via, as_json, out)
        self.data["pause"] = None

    def code(self) -> int:
        if self.data["ok"]:
            return 0
        cls = (self.data["refusal"] or {}).get("class")
        return EXITS.get(cls, 5 if self.data["writes"] else 4)


# ----------------------------------------------------------------------------- the record's text


def render(core: str, record: dict) -> str:
    """The ``program_pause`` mapping as this writer writes it (§5.1): its comment, then the eight fields in the
    record's order (``rules.PAUSE_KEYS``); ``Dan`` and the doors unquoted, times, why and ref as quoted text."""
    lines = ["program_pause:",
             "  # Dan's acts only. Whether a pause is in force is Program Core's answer "
             f'(oc.sh pause "[ap:{core}]" --status). Written only by oc.sh pause.']
    for key in _rules().PAUSE_KEYS:
        value = record.get(key)
        text = "null" if value is None else value if value in PLAIN else json.dumps(str(value), ensure_ascii=False)
        lines.append(f"  {key}: {text}")
    return "\n".join(lines)


def _yaml_fence_spans(note: str) -> list[tuple[int, int]]:
    """(body_start, body_end) char offsets of genuine fenced yaml/yml/plain code blocks in ``note``."""
    spans: list[tuple[int, int]] = []
    pos, open_start = 0, None
    for raw in note.splitlines(keepends=True):
        s = raw.strip()
        end = pos + len(raw)
        if open_start is None:
            if s.startswith("```"):
                info = s[3:].strip().lower()
                if info in ("", "yaml", "yml"):
                    open_start = end
        elif s.startswith("```"):
            spans.append((open_start, pos))
            open_start = None
        pos = end
    return spans


def mapping_span(note: str) -> tuple[int, int] | None:
    """(start, end) offsets of the root note's ``program_pause`` YAML mapping inside a fenced YAML block, located
    through PyYAML's AST (``yaml.compose``) rather than raw-line matching; None when no YAML fence holds it."""
    import html
    import yaml
    for body_start, body_end in _yaml_fence_spans(note):
        body = note[body_start:body_end]
        unescaped = False
        try:
            doc = yaml.compose(body)
        except yaml.YAMLError:
            try:
                doc = yaml.compose(html.unescape(body))
                unescaped = True
            except yaml.YAMLError:
                continue
        if not isinstance(doc, yaml.MappingNode):
            continue
        pairs = doc.value
        for idx, (k_node, v_node) in enumerate(pairs):
            if isinstance(k_node, yaml.ScalarNode) and k_node.value == "program_pause":
                if unescaped:
                    body_lines = body.splitlines(keepends=True)
                    start_line = k_node.start_mark.line
                    end_line = (pairs[idx + 1][0].start_mark.line if idx + 1 < len(pairs)
                                else len(body_lines))
                    while end_line > start_line + 1 and not body_lines[end_line - 1].strip():
                        end_line -= 1
                    start = body_start + sum(len(x) for x in body_lines[:start_line])
                    chunk = "".join(body_lines[start_line:end_line]).rstrip("\r\n")
                    return start, start + len(chunk)
                rel_start = k_node.start_mark.index
                rel_end = pairs[idx + 1][0].start_mark.index if idx + 1 < len(pairs) else v_node.end_mark.index
                chunk = body[rel_start:rel_end].rstrip("\r\n")
                return body_start + rel_start, body_start + rel_start + len(chunk)
    return None


def closing_lines(note: str) -> str:
    """The shortest run of whole lines that ends the note and occurs nowhere earlier in it: an exact search text
    that can only match the note's end."""
    starts = sorted({0, *(i + 1 for i, ch in enumerate(note) if ch == "\n")}, reverse=True)
    for start in starts:
        tail = note[start:]
        if tail.strip() and note.find(tail) == start:
            return tail
    return note


def block_edit(note: str, block: str) -> tuple[str, str]:
    """(search, replace) of the one exact-text edit that leaves the root note holding this mapping: its existing
    ``program_pause`` mapping replaced in place, or, with none, the block appended in its own yaml fence after
    everything the note holds (the note's closing lines kept as they are)."""
    span = mapping_span(note)
    if span is not None:
        return note[span[0]:span[1]], block
    tail = closing_lines(note)
    body = tail.rstrip("\n")
    return tail, f"{body}\n\n```yaml\n{block}\n```{tail[len(body):]}"


# ----------------------------------------------------------------------------- the write


# @beacon[
#   id=oc_pause@write_block,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=U03 mirror writer, SQLite-first world (FM-3): renders the typed prog_records(kind='pause') row through engine.meta.islands, splices exactly its program_pause island (absent appended, present edited in place), sends ONE exact-text node.edit (or append_note for a pure append), never re-sent, and reads the root back comparing pause_source_sha256 -- a divergence is a mirror warning, never a SQLite rollback and never a YAML read-back. --dry-run shows the block and writes nothing.,
# ]
async def write_block(wf, reply: PauseReply, core: str, note: str, record: dict, *, dry_run: bool = False) -> dict:
    """Write the typed pause record into the root's ``program_pause`` island → a mirror result dict.

    The block is ``islands.render_program_pause``'s canonical one-way projection; the edit is one exact search/replace
    (or one append for a pure append), never re-sent. A refusal, a lost reply, an archived root or a read-back that
    does not show the block returns a warning: the SQLite commit already stands as truth (`FM-3`), and nothing here
    ever reads a record back out of Workflowy."""
    from engine.meta import islands
    from engine.prog.store import pause_source_sha256
    from oc_records_check import _tool_error_text, mirror_edit

    program = f"[ap:{core}]"
    rendered = islands.render_program_pause(record)
    target = pause_source_sha256(rendered)
    new_note = islands.replace_fenced_island(note, "program_pause", rendered)
    if pause_source_sha256(new_note) != target:
        return {"state": "failed", "target_sha256": target,
                "warning": "the program_pause block this press would write does not read back as the typed record"}
    if dry_run:
        reply.say("-" * 96 + "\n" + rendered + "\n" + "-" * 96)
        reply.note(f"would {'edit the program_pause block in place' if mapping_span(note) else 'append the program_pause block'}"
                   f" in {program}'s root note")
        return {"state": "would_write", "target_sha256": target, "note": note}
    edit = mirror_edit(note, new_note)
    if edit is None:
        return {"state": "unchanged", "target_sha256": target, "note": note}
    old, new = edit
    error, lost = "", None
    try:
        if old:
            error = await oc_seal.edit_note(wf, program, old, new)
        else:
            error = _tool_error_text(await wf.call("node", "append_note", {"node_handle": program, "text": new,
                                                                          "separator": ""})) or ""
    except Refusal as refusal:            # the reply was lost: the edit may or may not have landed
        lost = refusal
    except Exception as async_error:      # noqa: BLE001 — FM-3: a mirror failure is a warning, never a rollback
        return {"state": "failed", "target_sha256": target,
                "warning": f"Workflowy refused the pause mirror edit ({type(async_error).__name__}: "
                           f"{' '.join(str(async_error).split())[:160]})"}
    cls = oc_seal.write_class(error) if error else None
    if cls == "account":
        return {"state": "failed", "target_sha256": target,
                "warning": f"Workflowy refused the pause mirror edit for the account ({error[:160]}); nothing is "
                           "re-sent"}
    if cls == "archived":
        return {"state": "failed", "target_sha256": target,
                "warning": "the root's record has left Workflowy; the mirror cannot be written"}
    back = await oc_seal.read_node(wf, program)
    if not back["error"] and pause_source_sha256(back["note"]) == target:
        reply.wrote("note_edit")
        if error or lost is not None:
            reply.note(f"the edit answered {'nothing (its reply was lost)' if lost else error[:120]}, but the "
                       "read-back shows the block as written")
        return {"state": "written", "target_sha256": target, "note": back["note"]}
    seen = (f"the root could not be read back: {back['detail'] or back['error']}" if back["error"] else
            "the root's program_pause block does not read as the typed record")
    sent = ("its reply was lost" if lost is not None else f"it answered {error[:120]}" if error else
            "Workflowy acknowledged it")
    return {"state": "failed", "target_sha256": target,
            "warning": f"the pause mirror edit was sent and {sent}, but its read-back did not confirm it ({seen}); "
                       "not re-sent, the next press or --sync-mirrors converges it"}


# ----------------------------------------------------------------------------- the preconditions and the answer


async def working_now(wf, reply: PauseReply, program: str) -> None:
    """A pause only (§6.3): the seal's own quiescence over the program's whole registry (oc_seal.registry_history,
    oc_seal.quiescence): a busy member refuses `running`; a member or source Program Core cannot read now refuses
    `transient` (can't tell)."""
    try:
        rows = await oc_seal.registry_history(wf, program)
    except Refusal as refusal:
        why = refusal.message.replace(" Nothing written.", "").rstrip(".")
        raise Refusal("transient", f"Can't tell whether it is working: {why}. Nothing written; press again "
                                   "later.") from None
    clear, notes, blockers = oc_seal.quiescence(rows, program)
    for line in notes:
        reply.note(line)
    if clear:
        return
    unknown = [b for b in blockers if any(m in b for m in ("cannot verify", "not sealing blind"))]
    busy = [b for b in blockers if b not in unknown]
    if busy:
        raise Refusal("running", f"Working now: {busy[0].rsplit(' — ', 1)[0]}. Pause it once its work stops. "
                                 "Nothing written.")
    raise Refusal("transient", f"Can't tell whether it is working: {unknown[0].rsplit(' — ', 1)[0]}. Nothing "
                               "written; press again later.")


def _pause_view_on_store(store, program: str, *, now: float) -> dict | None:
    """Program Core's pause answer on ONE store: ``Room.program`` (index_only) decides it from that same SQLite file —
    the typed record and the three record times (a seal, the card's resume, real work) — with no Workflowy traffic.
    ``{"unknown": …}`` is Program Core's own answer; a store that cannot answer at all fails closed here. Room reports
    ``unknown_coverage`` when a source it did not need is unread (the holder's registry, say) while still carrying the
    pause answer: that answer is what decides here, and a pause is never refused for an unrelated unread source."""
    from engine.room import Room

    try:
        answer = Room.over(store, clock=lambda: now).program(program, index_only=True)
    except Exception as error:  # noqa: BLE001 — fail closed: never a pause decided without its exit timestamps
        raise Refusal("transient", f"Program Core could not evaluate pause exit timestamps on {program} "
                                   f"({type(error).__name__}: {' '.join(str(error).split())[:120]}). Nothing "
                                   "written.") from None
    error = answer.get("error") if isinstance(answer, dict) else None
    data = answer.get("data") if isinstance(answer, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if (not isinstance(answer, dict) or answer.get("ok") is not True or not isinstance(data, dict)
            or "pause" not in data or (error and code != "unknown_coverage")):
        why = error.get("message") if isinstance(error, dict) else (error or "its answer carries no pause")
        raise Refusal("transient", f"Program Core could not evaluate pause exit timestamps on {program} "
                                   f"({why}). Nothing written.")
    return data["pause"]


def _sealed_on_store(store, program: str, *, now: float) -> tuple[str, str]:
    """Whether the program is sealed, decided on ONE bound store (``Room.program`` index_only, its lifecycle):
    ("sealed" | "open" | "unknown", why). No Workflowy read and no default store. An ``unknown_coverage`` answer still
    carries the lifecycle, so it decides; any other error is "can't tell", never "open"."""
    from engine.room import Room

    try:
        answer = Room.over(store, clock=lambda: now).program(program, index_only=True)
    except Exception as error:  # noqa: BLE001 — an unreadable store is "can't tell", never "open"
        return "unknown", f"Program Core could not read the program ({type(error).__name__}: " \
                          f"{' '.join(str(error).split())[:120]})"
    error = answer.get("error") if isinstance(answer, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if not isinstance(answer, dict) or answer.get("ok") is not True or not isinstance(answer.get("data"), dict) \
            or (error and code != "unknown_coverage"):
        why = error.get("message") if isinstance(error, dict) else (error or "no answer")
        return "unknown", f"Program Core could not read the program ({why})"
    life = answer["data"].get("lifecycle") or {}
    if not isinstance(life, dict):
        return "unknown", "Program Core's lifecycle answer is not a record"
    if life.get("sealed"):
        return "sealed", f"Program Core reads the program sealed ({life.get('sealed')})"
    if life.get("problems"):
        return "unknown", "; ".join(str(problem) for problem in life["problems"])[:200]
    return "open", "Room reads the program unsealed"


async def answer_after(program: str, reply: PauseReply, *, store=None):
    """Program Core's answer after the act, read fresh; one it cannot give is a warning, never the act undone. ``store``:
    a bound store (``--db``) is read in place — never the default live one."""
    try:
        if store is not None:
            from engine.meta import Meta
            return Meta(store, clock=clock).program(program, index_only=True)
        return await oc_meta.program_now(program)
    except Exception as error:  # noqa: BLE001
        reply.warn(f"Program Core could not answer after the write ({type(error).__name__}: "
                   f"{' '.join(str(error).split())[:120]}); `oc.sh pause \"{program}\" --status` asks again")
        return None


def pause_words(pause: dict | None, status: str | None = None) -> str:
    """One line for Program Core's pause answer, in §5.5's words."""
    if pause is None:
        return f"not paused{f' · reads {status}' if status else ''}"
    if "unknown" in pause:
        return f"UNKNOWN · its program_pause block {pause['unknown']}"
    who = f"by {pause.get('by') or '?'}" + (f" (via {pause['via']})" if pause.get("via") else "")
    if pause.get("in_force"):
        return (f"⏸ paused since {_iso(pause.get('since'))} {who}"
                + (f" · underlying {pause['underlying']}" if pause.get("underlying") else "")
                + (f" · why: {pause['why']}" if pause.get("why") else "")
                + (f" · ref {pause['ref']}" if pause.get("ref") else ""))
    ended = pause.get("ended") or {}
    return (f"not paused{f' · reads {status}' if status else ''} · its pause (since {_iso(pause.get('since'))} {who}) "
            f"ended by {ended.get('by') or '?'} at {_iso(ended.get('at'))}")


# ----------------------------------------------------------------------------- the acts


async def act(args, reply: PauseReply, *, store=None, db_path=None) -> int:
    """⏸ Pause or ▶ Unpause, with the program's lock held: §6.3's preconditions, the no-op, then the SQLite-first
    commit and the guarded one-way Workflowy mirror (``FM-3``: a mirror failure is a warning, never a rollback).
    ``store``/``db_path``: a bound store (``oc.sh room pause --db``) is used in place, never the default live one."""
    from engine.meta import islands
    from engine.prog.store import ProgRecords, pause_source_sha256
    from engine.store import Store

    rules = _rules()
    core, program, pausing = args.core, f"[ap:{args.core}]", not args.undo
    until = getattr(args, "until", None)
    bound_store = store is not None or db_path is not None
    owned = store is None
    if owned:
        store = Store.open(db_path)
    try:
        ProgRecords.ensure(store)
        if ProgRecords.engine_typed_migrated_at(store) is None:
            raise Refusal("not_migrated", "engine_typed cutover pending (prog_meta['engine_typed_migrated_at'] "
                                          "unset). Nothing written.")
        async with oc_seal.connected() as wf:
            root = await oc_seal.read_node(wf, program)
            reply.data["root_archived"] = root["archived"]
            if root["error"] == "transient":
                raise Refusal("transient", f"Workflowy didn't answer ({root['detail']}). Nothing written; press again "
                                           "later.")
            if root["error"]:
                raise Refusal("unreadable", "The program's root isn't in Workflowy or any archive file: its record "
                                            "can't be read. Nothing written.")
            reply.say(f"{'PAUSE' if pausing else 'UNPAUSE'} · {program}  {oc_seal.title_of(root['name'], program)}")
            parsed = oc_seal_status.parse_root(root["note"])
            if not parsed["program"]:
                raise Refusal("conflict", f"{program} is not a program ({parsed['identity_error']}). Nothing written.")
            if root["archived"]:
                raise Refusal("archived", "Its record has left Workflowy: new work is a new program. Nothing written.")
            sealed, why = (_sealed_on_store(store, program, now=float(clock())) if bound_store
                           else await oc_seal_status.sealed_now(core, root["note"], wf.read_note))
            if sealed == "sealed":
                raise Refusal("sealed", f"Sealed: Unseal it first ({why}). Nothing written.")
            if sealed != "open":
                raise Refusal("transient", f"Can't tell whether it is sealed ({why}). Nothing written; press again "
                                           "later.")
            if pausing:
                await working_now(wf, reply, program)
            # Pre-verification external-drift fence (Tower B2), BEFORE the no-op checks and before any write.
            verified_at = ProgRecords.engine_typed_verified_at(store)
            cutover = ProgRecords.cutover_digests(store).get(program) or {}
            live_sha = pause_source_sha256(root["note"])
            if verified_at is None and "pause_sha256" in cutover and live_sha != cutover["pause_sha256"]:
                raise Refusal("mirror_drift", f"External Workflowy program_pause on {program} drifted before "
                                              "--verify; run `oc.sh room typed-migrate --verify` / "
                                              "`--adopt-late-external`. Nothing written.")
            now = float(clock())
            existing = ProgRecords.pause(store, program)
            pause = _pause_view_on_store(store, program, now=now) if existing is not None else None
            problem = None
            if existing is not None:
                if not isinstance(pause, dict) or not pause:
                    problem = "gave no answer for the pause record it holds"
                elif "unknown" in pause:
                    problem = pause["unknown"]
            if problem is not None:
                raise Refusal("transient", f"Program Core cannot read {program}'s pause record ({problem}). "
                                           "Nothing written.")
            in_force = bool(pause and pause.get("in_force"))
            if pausing and in_force:
                reply.data["pause"] = pause
                return reply.done("already_paused", f"Already paused since {_iso(pause.get('since'))}: nothing "
                                                   "written.")
            if not pausing and not in_force:
                reply.data["pause"] = pause
                ended = (pause or {}).get("ended")
                tail = f" (its pause ended by {ended['by']} at {_iso(ended.get('at'))})" if ended else ""
                return reply.done("not_paused", f"Not paused{tail}: nothing written.")
            stamp = _iso(now)
            if pausing:
                body = {"paused_at": stamp, "by": "Dan", "via": args.via, "why": args.why, "ref": args.ref,
                        "unpaused_at": None, "unpaused_by": None, "unpaused_via": None}
                if until is not None:
                    body["until"] = _iso(until)
            else:
                prior = existing.body if existing is not None else {}
                body = {key: prior.get(key) for key in rules.PAUSE_KEYS}
                if prior.get("until") is not None:
                    body["until"] = prior["until"]
                body.update(unpaused_at=stamp, unpaused_by="Dan", unpaused_via=args.via)
                if args.ref:
                    reply.note(f"on Dan's word recorded at {args.ref} (an unpause's ref is reported here, not stored: "
                               "the block holds no field for it)")
            if args.dry_run:
                reply.say("-" * 96 + "\n" + islands.render_program_pause(body) + "\n" + "-" * 96)
                reply.note(f"would {'edit the program_pause block in place' if mapping_span(root['note']) else 'append the program_pause block'}"
                           f" in {program}'s root note")
                reply.data["pause"] = pause
                return reply.done("would_pause" if pausing else "would_unpause",
                                  f"DRY RUN — would {'pause' if pausing else 'unpause'} {program} at {stamp} "
                                  f"(via {args.via}); nothing written.")
            # SQLite FIRST: the typed record commits before any Workflowy edit, under the held program lock.
            prog = ProgRecords(store, clock=clock)
            if pausing:
                saved = prog.set_pause(program, by="Dan", via=args.via, paused_at=now, why=args.why, ref=args.ref,
                                       until=until,
                                       expected_version=existing.version if existing is not None else None)
            else:
                saved = prog.clear_pause(program, by="Dan", via=args.via, unpaused_at=now,
                                         expected_version=existing.version if existing is not None else None)
            # Guarded one-way Workflowy mirror, strictly AFTER the commit and still under the lock: a live block
            # that diverged from the last mirrored digest (and is not absent) is preserved with a warning, never
            # blindly overwritten (Tower B2), while the committed SQLite truth stands.
            last_sha = ProgRecords.mirror_digest(store, program, "pause")
            absent_sha = pause_source_sha256("")
            target_sha = pause_source_sha256(islands.render_program_pause(saved.body))
            if (verified_at is not None and live_sha != target_sha and live_sha != absent_sha
                    and (last_sha is None or live_sha != last_sha)):
                reply.warn("MirrorDriftConflict: Workflowy program_pause diverged from the last mirrored digest; "
                           "SQLite truth kept and the Workflowy witness preserved")
            else:
                mirror = await write_block(wf, reply, core, root["note"], saved.body)
                if mirror.get("warning"):
                    reply.warn(f"SQLite pause committed; Workflowy mirror: {mirror['warning']}")
                elif mirror.get("state") in ("written", "unchanged"):
                    prog.set_mirror_digest(program, "pause", mirror["target_sha256"])
            try:
                reply.data["pause"] = _pause_view_on_store(store, program, now=now)
            except Refusal:                  # the committed act stands; its projection is still known from the record
                reply.data["pause"] = rules.pause_now(saved.body, now=now)
            after = await answer_after(program, reply, store=store if bound_store else None)
            if after is not None:
                if after.pause is not None:
                    reply.data["pause"] = after.pause
                if bool((after.pause or {}).get("in_force")) != pausing:
                    reply.warn(f"Program Core reads {after.status} after the write: "
                               f"{pause_words(after.pause, after.status)}")
            if pausing:
                underlying = ((after.pause or {}).get("underlying") if after is not None else None)
                return reply.done("paused", f"⏸ Paused {program} since {stamp} by Dan (via {args.via})"
                                            + (f" · underlying {underlying}" if underlying else ""))
            return reply.done("unpaused", f"▶ Unpaused {program}" + (f": it reads {after.status}" if after else ""))
    finally:
        if owned:
            store.close()


async def show_status(args, reply: PauseReply, *, store=None, db_path=None) -> int:
    """--status: the typed pause record and Program Core's answer over it (``Room.program`` on the same store, so a
    seal, a resume and real work end the pause exactly as the act reads them), fail-closed; Program Core's view is read
    for its name/status display only. Writes nothing and takes no lock. ``store``/``db_path``: a bound store is read in
    place, never the default live one."""
    from engine.prog.store import ProgRecords
    from engine.store import Store

    program = f"[ap:{args.core}]"
    bound_store = store is not None or db_path is not None
    owned = store is None
    try:
        reader = Store.reader(db_path) if owned else store
    except Exception as error:  # noqa: BLE001 — the typed store is the only authority now
        raise Refusal("not_migrated", f"The engine store is not readable ({type(error).__name__}: "
                                       f"{' '.join(str(error).split())[:120]}); pauses are typed records now and "
                                       "there is no Workflowy-authority fallback.") from None
    try:
        if ProgRecords.engine_typed_migrated_at(reader) is None:
            raise Refusal("not_migrated", "engine_typed cutover pending (prog_meta['engine_typed_migrated_at'] "
                                          "unset); pauses are typed records now and there is no Workflowy-authority "
                                          "fallback.")
        record = ProgRecords.pause(reader, program)
        pause = _pause_view_on_store(reader, program, now=float(clock())) if record is not None else None
    finally:
        if owned:
            reader.close()
    view = None
    try:
        if bound_store:
            from engine.meta import Meta
            view = Meta(reader, clock=clock).program(program, index_only=True)
        else:
            view = await oc_meta.program_now(program)
    except Exception as error:  # noqa: BLE001 — the view is display only
        reply.warn(f"Program Core could not name the program's status ({type(error).__name__}: "
                   f"{' '.join(str(error).split())[:120]}); the typed pause record below stands")
    reply.data["pause"] = pause
    reply.say(f"PAUSE STATUS · {program}  {(getattr(view, 'name', '') or '').strip()}".rstrip())
    if view is not None:
        reply.note(f"Program Core, read fresh now: status {view.status}")
    reply.note("record: " + (json.dumps(record.body, ensure_ascii=False) if record is not None
                             else "no typed pause record"))
    if view is not None:
        for problem in view.problems:
            if str(problem).startswith(("its program_pause block", "paused since")):
                reply.warn(problem)
    return reply.done("status", pause_words(pause, getattr(view, "status", None)))


# ----------------------------------------------------------------------------- run


def _parse_until(value) -> float:
    """--until as UTC epoch seconds: an ISO-8601 instant (…Z or an explicit offset) or a finite epoch number.

    A value that is neither, or that is not after the writer's clock, is a usage refusal (nothing is read or written).
    """
    stamp = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        stamp = float(value) if math.isfinite(float(value)) else None
    else:
        text = str(value).strip()
        try:
            moment = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1:] in "Zz" else text)
        except ValueError:
            moment = None
        if moment is not None and moment.tzinfo is not None:
            stamp = moment.timestamp()
    if stamp is None:
        raise Refusal("usage", f"--until is a UTC ISO-8601 time (…Z or an explicit offset) or epoch seconds "
                               f"(got {value!r})")
    if stamp <= float(clock()):
        raise Refusal("usage", "--until is in the future: a timed pause expires after it starts")
    return stamp


def check_args(args) -> None:
    """Usage rules of the contract; raises Refusal('usage'). Normalizes the program, --via, --why, --ref and --until."""
    rules = _rules()
    handle = rules.program_handle(args.program or "")
    m = re.fullmatch(r"\[ap:([A-Z0-9]{6})\]", handle or "")
    if not m:
        raise Refusal("usage", f"give the program ROOT handle, e.g. \"[ap:Y3DWY2]\" (got {args.program!r})")
    args.core = m.group(1)
    if args.status:
        extra = [flag for flag, given in (("--undo", args.undo), ("--by", args.by is not None),
                                          ("--why", args.why is not None), ("--ref", args.ref is not None),
                                          ("--until", getattr(args, "until", None) is not None),
                                          ("--via", args.via is not None), ("--dry-run", args.dry_run)) if given]
        if extra:
            raise Refusal("usage", f"--status only reads: {', '.join(extra)} belong to a pause or an unpause")
        return
    if args.by != "Dan":
        raise Refusal("usage", "--by Dan is required: a pause is set or lifted on Dan's word only"
                               + (f" (got --by {args.by})" if args.by else ""))
    if args.undo and args.why is not None:
        raise Refusal("usage", "--why belongs to a pause; an unpause records when, by whom and through which door")
    args.via = args.via or "cli"
    if getattr(args, "until", None) is not None:
        if args.undo:
            raise Refusal("usage", "--until belongs to a pause; an unpause records when, by whom and through which door")
        args.until = _parse_until(args.until)
    if args.why is not None:
        if "```" in args.why:
            raise Refusal("usage", "--why may not hold ``` (it would end the block's fence)")
        args.why = " ".join(args.why.split()) or None
    if args.ref is not None:
        ref = rules.program_handle(args.ref)
        if not ref or not ref.startswith("[ap:"):
            raise Refusal("usage", f"--ref is one handle, e.g. \"[ap:VTBBAP]\" (got {args.ref!r})")
        args.ref = ref


# @beacon[
#   id=oc_pause@run,
#   slice_labels=opc-basic,opc-history,opc-program-core,
#   kind=ast,
#   comment=Route pause and unpause through the seal's own program lock around the SQLite-first ProgRecords write and the guarded one-way islands mirror (--until admitted as an optional timed expiry); status reads the typed record fail-closed with no Workflowy-authority fallback; refuse a Conductor that no longer holds the program before the lock; return the program-level pause reading and typed reply without confusing pause with native session completion.,
# ]
async def run(args: argparse.Namespace) -> int:
    """One pause, unpause or status; the contract's reply and exit code. With --json exactly one JSON object reaches
    stdout, whatever happens: every other print goes to stderr, and an unexpected error is a refusal."""
    out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
        action = "status" if args.status else "unpause" if args.undo else "pause"
        reply = PauseReply(action, "", None if args.status else (args.via or "cli"), args.json, out)
        try:
            check_args(args)
            reply.data.update(core=args.core, program=f"[ap:{args.core}]")
            if args.status:
                return await show_status(args, reply)
            if not args.dry_run:
                from conductor_fence import require_conductor_hold
                require_conductor_hold(f"[ap:{args.core}]")   # a retired Conductor pauses or unpauses nothing
            async with oc_seal.program_lock(args.core, oc_seal.LOCK_SECONDS):
                return await act(args, reply)
        except Refusal as refusal:
            return reply.refuse(refusal)
        except Exception as error:  # noqa: BLE001 — never a traceback in place of the reply
            traceback.print_exc(file=sys.stderr)
            return reply.refuse(oc_seal.unexpected(error, reply))


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="oc.sh pause", usage=USAGE,
        description="⏸ Pause or ▶ Unpause a program on Dan's word, or say whether it is paused (Program Core's "
                    "answer). The record is the root note's program_pause block; this script is its only writer "
                    "(the contract is in this script's docstring).")
    ap.add_argument("program", nargs="?", help="the program ROOT handle, [ap:CORE] or CORE")
    ap.add_argument("--by", help="always Dan: a pause is set or lifted on Dan's word only")
    prose_flag(ap, "--why", help="a pause only: why Dan set it aside, one line")
    ap.add_argument("--ref", help='one handle, "[ap:…]": the record of Dan\'s word')
    ap.add_argument("--until", help="optional pause expiry: a UTC ISO-8601 time (…Z) or epoch seconds")
    ap.add_argument("--via", choices=VIAS, help="the door: app:desktop · app:phone · cli (default)")
    ap.add_argument("--undo", action="store_true", help="▶ Unpause")
    ap.add_argument("--status", action="store_true", help="Program Core's answer, read fresh; writes nothing")
    ap.add_argument("--json", action="store_true", help="one JSON object on stdout; the transcript on stderr")
    ap.add_argument("--dry-run", action="store_true", help="check every precondition and show the block; write "
                                                           "nothing")
    return ap


def main() -> None:
    sys.exit(asyncio.run(run(parser().parse_args())))


if __name__ == "__main__":
    main()
