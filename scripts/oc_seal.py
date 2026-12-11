#!/usr/bin/env python3
"""oc_seal.py — seal, finish, seal again or unseal a program; list unsealed programs. One script for the Manager and
the Manager App: quiescence checked live through Program Core (every member Meta names, every registry row with
archived history included, the sessions History pruned, each read from its backend now), the seal note written
under the root (or, for a Workflowy-archived root, in the 🔒 Seals of archived programs Dock), the root pointer set,
the Library seal index appended, and the root's remaining session rows closed into the writable sessions archive.

THE CLI CONTRACT (locked; docs/session-history.md § *The seal script's interface* says the same)

    oc.sh seal ‹program› [--via manager|app:phone|app:desktop] [--outcome completed|stopped|auto]
                         [--authority TEXT | --authority-file FILE] [--evidence H …] [--account FILE] [--session NNN]
                         [--board H] [--clear-star] [--no-archive] [--json] [--dry-run]
    oc.sh seal ‹program› --reopen [--via …] [--authority TEXT | --authority-file FILE] [--session NNN] [--json]
    oc.sh seal ‹program› --root-missing [--authority TEXT | --authority-file FILE] [--outcome …] [--json] (Manager only)
    oc.sh seal --unsealed [--under ‹handle› …] [--seal-notes] [--json]          (Workflowy read-only)
                         [--changed-since MARK] [--root-cache PATH]

‹program› is `[ap:CORE]` or `CORE`. `--authority-file` reads the same text from a UTF-8 file ('-' is stdin): use it,
or a quoted heredoc, for long prose and for anything holding $, a backtick or a quote.

  --via        who pressed. `manager` (default): a Manager acting on Dan's word; `--authority` (or
               `--authority-file`) required; the
               Manager-session stamp is checked as before. `app:phone` / `app:desktop`: Dan's own press in the
               Manager App; actor "Dan via the Manager App", no session stamp (`.oc_config.json` is never read or
               written), the account composed automatically, the outcome rule enforced.
  --outcome    `completed` (Manager default) · `stopped` · `auto` (app default): completed when the record says
               finished and its card owes nothing, else stopped. With `app:*` a `completed` request on a record that
               does not say finished is sealed `stopped` with a warning: unfinished work is never `completed`.
  --clear-star after a confirmed seal, remove the program ★; the removed entry comes back for Undo.
  --no-archive do not start the History archive child (a Seal all leaves the History copy to the daily sweep); the
               root's registry rows still close into the program's own sessions archive.
  --reopen     Unseal: the seal note goes to `state: reopened` plus a transition, then a reopen index line.
  --root-missing  Manager only: the root is in neither Workflowy nor any archive; the seal note goes into the seals
               Dock, composed from History's facts. Refused with `--via app:*`.
  --unsealed   list unsealed programs with their status; `--under` keeps those whose root sits beneath any one of the
               given handles (a union, not a range: every session Dock of a block, or one container holding exactly
               the block), and warns when the seals Dock sits beneath one. `--seal-notes`
                also checks every sealed program's seal note (the Manager App's hourly check: missing, lost, archived).
  --changed-since  with --unsealed: reuse only root reads whose Program Core version has not moved since MARK.
                Every status is recomputed from fresh local inputs. The answer's `changed_since` is the next opaque
                MARK (URL-safe base64 of JSON {CORE: version}), or null without readable Program Core. A missing or
                unreadable MARK means a full scan, never an error.
  --root-cache with --unsealed: the child-owned JSON file {CORE: {version, root, read_at}} of Workflowy root reads;
                written beside, then renamed into place. No MARK, unreadable Program Core or an unreadable file
                means a full scan. A program absent from the file or Program Core is always read.
  --json       exactly one JSON object on stdout, whatever happens (an unexpected error is a refusal, never a
               traceback in its place); the human transcript goes to stderr.
  --dry-run    Manager only: print what would be written/removed (a new seal, Finish, Seal again, Unseal, a ★ to clear),
               write nothing on any path.

JSON reply (seal and reopen; schema 1):
    {"schema": 1, "action": "seal"|"reopen", "core": "CORE", "program": "[ap:CORE]", "via": "…", "ok": bool,
     "result": "sealed"|"resealed"|"finished"|"already_sealed"|"reopened"|"already_open"|"refused",
     "outcome": "completed"|"stopped"|null, "seal": "[ap:…]"|null, "placement": "root"|"dock"|null,
     "root_archived": bool|null, "writes": [...], "warnings": [...], "notes": [...],
     "refusal": null | {"class": CLASS, "message": "…"}, "star": null | {"key": "program:CORE", "entry": {…}},
     "message": "one plain line for a toast"}
  result: sealed = a new seal · resealed = a reopened seal put back to sealed (Seal again, same note) ·
          finished = an existing seal completed (missing pointer and/or index line added) · already_sealed =
          the seal was complete (cleanup still runs) · already_open = nothing to unseal · reopened = Unseal done ·
          refused = see refusal.
  A seal reply also carries development_artifacts: {status, list, paths: [{path, need, release, status, detail,
           clones?: [{path, status, detail}]}], dry_run}; cleanup failures warn without undoing the seal.
  Already sealed retries cleanup too.
  writes, in the order they landed: capture (under the root) · capture_dock · note_edit · pointer · index ·
          archive_child · board · star · development_artifacts_account.
JSON reply (--unsealed; schema 1): {"schema": 1, "action": "list", "ok": true, "as_of": epoch s, "programs": [status
    rows, see oc_seal_status.scan], "warnings": [...]}, plus "seal_notes": [rows, see oc_seal_status.seal_notes] with
    --seal-notes. The revision flags add "changed_since": MARK|null; no root notes travel in the answer. Without
    those flags the envelope is unchanged. A listing that fails answers "ok": false, "programs": null and the
    reason in "warnings", exit 1.

Refusal classes:
  running     something of the program is running or waiting (Seal only). Nothing written.
  unreadable  the root is in neither Workflowy nor any archive file (Seal), or the seal note the index names cannot
              be read (Unseal).
  transient   Workflowy, OpenCode or the Claude host did not answer, or the daemon deferred the write. Press again.
  account     Workflowy refused for the account (WFB, blocked writes, a rate limit, an unexpected 403). Pause
              everything until Dan resumes; never re-send.
  uncertain   a write's reply was lost; the next press looks before writing.
  conflict    the record needs a Manager: two typed seals, an index line whose seal note is missing on a live root,
              a pointer to an unreadable note, a root that is not a program.
  locked      the same program stayed locked by another seal for 60 s ("Still sealing elsewhere").
  archived    Unseal of a seal note that was archived with its program; nothing written.
  dock        the seals Dock is missing, archived or refused the write.
  usage       bad arguments.

Exit codes: 0 done (including already_sealed, already_open and the listing) · 1 refused, nothing written ·
2 usage · 3 refused or failed after some writes landed (`writes` names them; pressing again finishes from there).
A daemon that doesn't answer when the client opens: transient, "Workflowy didn't answer. Nothing written.", exit 1.
An unexpected error: transient (exit 1) before any write, uncertain (exit 3) after one.

Doctrine: Block · PROGRAM SEAL [ap:TE9FXV] (both routes: Manager-direct and the Manager App) · the Manager Sessions
description § *Sealing a program*. It never invokes a conductor, edits `ConductorState`, fabricates a Conductor Report
or writes a Ledger; a seal is not a session (no registry row, no resume sentence).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import oc_seal_ledger
import oc_seal_status
import oc_history_settings
from engine.store import Store
from session_card import LIVE_PHASES
from oc_common import (
    find_yaml_key,
    note_json,
    program_short_name,
    prose_flag,
    read_text_source,
    row_session_id,
    today,
    verify_manager_session,
    normalize_session_id,
    WorkflowyHTTP,
    CONFIG_SOURCE,
)
from workflowy_invocation import WorkflowyErrorText, tool_error, tool_error_code
from workflowy_read import split_node_read

SEAL_NAME = "Program Seal"


def _tenure_row(item: dict) -> dict:
    """One tenure in the shape the registry-shaped readers consume: Room's projection plus report, execution and
    the legacy opencode_session_id an older reader matches an OpenCode base session by."""
    row = dict(item)
    row["report"] = item.get("report_ap")
    session = item.get("session")
    row["execution"] = {"backend": item.get("backend"), "id": session,
                        "model": item.get("model"), "variant": item.get("variant")}
    row["opencode_session_id"] = session if str(session or "").lower().startswith("ses_") else None
    return row


def _room_tenures(program: str) -> list[dict]:
    """Every tenure of one program, newest first, drained fail-closed through oc_common.all_tenures."""
    from engine.room import Room
    from oc_common import all_tenures
    room = Room.open()
    try:
        return [_tenure_row(item) for item in all_tenures(room, program, index_only=True)]
    finally:
        room.store.close()


def _primary_manager_session() -> str | None:
    """The primary Manager's current tenure ('NNN' or 'NNN-x'), or None; delegates to oc_common."""
    from oc_common import primary_manager_session
    return primary_manager_session()


def session_number(args: argparse.Namespace) -> str:
    """--session → the primary Manager tenure → '(Manager-Session)'. A label only; never authority."""
    raw = args.session
    if raw is None:
        raw = _primary_manager_session()
    if raw is None:
        return "(Manager-Session ?)"
    try:
        return f"(Manager-Session {normalize_session_id(raw)})"   # a sub-session stamps as e.g. 084-b
    except ValueError:
        return f"(Manager-Session {str(raw).strip()})"


# ----------------------------------------------------------------------------- quiescence


# @beacon[
#   id=auto-beacon@quiescence-wmts,
#   role=quiescence,
#   slice_labels=opc-basic,opc-engine,opc-room-api,
#   kind=ast,
#   comment=Seal quiescence through canonical fresh Room acquisition (room.program + room.session for every member and explicit registry row on a worker thread, preserving typed coverage, linked-index staleness, History unread notes and known-done recorded-watch waiting): busy members block with Claude host reasons; unknown session state, silent sources, or an uncurrent linked index block as "cannot verify / not sealing blind".,
# ]
def quiescence(rows: list[dict], program: str, *, meta=None) -> tuple[bool, list[str], list[str]]:
    """→ (clear, notes, blockers). Acquire fresh canonical program members and session state through Room on a worker
    thread (safe inside a running caller event loop), preserving ``quiet_verdict``'s public view/said shape, typed
    coverage, linked-index check, History lower-bound note and known-done recorded-watch waiting."""
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    import oc_meta
    from engine.meta import UNKNOWN as UNREAD
    from engine.meta import rules

    bound = [row_session_id(r) for r in rows if row_session_id(r)]

    def ask():
        with oc_meta.open_room(meta=meta) as room:
            prog_rows, prog_pages = oc_meta._room_pages(
                lambda cursor: room.program(
                    program, sessions=True, fresh=True, index_only=False, include_history=True, cursor=cursor
                )
            )
            if all((p.get("error") or {}).get("code") == "not_found" for p in prog_pages):
                msg = (prog_pages[0].get("error") or {}).get("message") or f"no such program {program}"
                raise LookupError(msg)
            bad = next(
                (p["error"] for p in prog_pages if p.get("error") and p["error"].get("code") != "unknown_coverage"),
                None,
            )
            if bad is not None:
                raise ValueError(bad.get("message") or str(bad))
            by_prog = {r["id"]: r for r in prog_rows if r.get("id")}
            all_ids = list(dict.fromkeys([*by_prog, *bound]))
            sess_pages = []
            said = {}
            for sid in all_ids:
                ans = room.session(sid, fresh=True, index_only=False)
                err = ans.get("error") or {}
                data = ans.get("data") or {}
                prog_row = by_prog.get(sid) or {}
                backend = data.get("backend") or prog_row.get("backend") or rules.backend_of(sid)
                cov_slice = {k: v for k, v in (ans.get("coverage") or {}).items() if k in (backend, "store")}
                stale_slice = [s for s in (ans.get("stale") or ()) if s.startswith((f"{backend}: ", "store: "))]
                sess_pages.append({**ans, "coverage": cov_slice, "stale": stale_slice})
                role = data.get("role") if data.get("role") is not None else prog_row.get("role")
                if err.get("code") == "not_found" or data.get("state") == "ended" or data.get("phase") == "gone":
                    state_val = "ended"
                elif prog_row.get("end_reason") == "trimmed" and prog_row.get("state") == "ended":
                    state_val = "ended"
                elif err or data.get("state") not in ("starting", "open", "closed") or data.get("phase") in (None, "unknown"):
                    state_val = UNREAD
                else:
                    phase = data.get("phase")
                    if phase in LIVE_PHASES:
                        state_val = "busy"
                    elif phase == "done" and oc_meta._room_watch_wait(room, data):
                        state_val = "waiting"
                    else:
                        state_val = "idle"
                said[sid] = SimpleNamespace(id=sid, backend=backend, role=role, state=SimpleNamespace(value=state_val))
            cov = oc_meta._room_typed_coverage(room, [*prog_pages, *sess_pages], fresh=True, include_linked=True)
            return SimpleNamespace(coverage=cov, members=tuple(all_ids)), said

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            view, said = pool.submit(ask).result()
    except Exception as error:  # noqa: BLE001 — Program Core unread (no source has the root: a seal never sees one)
        return False, [], [f"Program Core could not read {program} ({type(error).__name__}: "
                           f"{' '.join(str(error).split())[:160]}) — cannot verify quiescence; not sealing blind"]
    return quiet_verdict(rows, view, said)


def quiet_verdict(rows: list[dict], view, said: dict) -> tuple[bool, list[str], list[str]]:
    """The seal's verdict over one Program Core answer (``oc_meta.members_now``: the program's view, each member's
    reading now) → (clear, notes, blockers); ``rows`` label the registry's sessions by their numbers."""
    from engine.meta import UNKNOWN as UNREAD
    from engine.meta.views import coverage_state, format_coverage, is_silent
    bound = {row_session_id(r): int(r.get("number") or 0) for r in rows if row_session_id(r)}
    notes: list[str] = []
    blockers: list[str] = []
    coverage = view.coverage or {}      # the fresh read's: each source as read now, the index, History
    words = {"opencode": "OpenCode", "claude": "the Claude host",
             "antigravity": "Antigravity (native seats)",
             "workflowy": "Workflowy (the program's records)"}
    silent = {source for source in words if is_silent(coverage.get(source))}
    for source in sorted(silent):
        blockers.append(f"{words[source]} cannot be read now ({format_coverage(coverage[source])}): the program's "
                        "sessions there cannot be ruled out — cannot verify quiescence; not sealing blind")
    linked = coverage.get("linked")
    if linked is not None and coverage_state(linked) != "ok":
        blockers.append(f"Program Core's index is not current ({format_coverage(linked)}): a session it knows only by "
                        "a link (a child by its parent) cannot be ruled out — check the keeper (`oc.sh engine status`) "
                        "and seal again; not sealing blind")
    if is_silent(coverage.get("history")):
        notes.append(f"History's pruned sessions could not be read ({format_coverage(coverage['history'])}): none of "
                     "them can run, so the count below is a lower bound")
    counts: dict[str, int] = {}
    unread: list[str] = []
    for sid, v in said.items():
        state = v.state.value
        counts[state] = counts.get(state, 0) + 1
        label = (f"registry -{bound[sid]:03d} {sid}" if sid in bound else
                 f"{'Claude Code' if v.backend == 'claude' else 'Antigravity' if v.backend == 'antigravity' else 'OpenCode'} "
                 f"{v.role or 'session'} {sid}")
        if state == "busy":
            blockers.append(f"{label} of the program is busy now{_why_busy(v)} — a session of the program working "
                            "now cannot be sealed")
        elif state == UNREAD:
            if v.backend not in silent:      # a silent source is one blocker above, never one per session
                unread.append(label)
        elif sid in bound:
            notes.append(f"{label} {state}")
    if unread:
        blockers.append(f"{len(unread)} session(s) of the program Program Core cannot read now ({', '.join(unread[:3])}"
                        f"{', …' if len(unread) > 3 else ''}) — cannot verify quiescence; not sealing blind")
    notes.insert(0, f"Program Core: {len(said)} session(s) of the program read now ({len(bound)} by its registry): "
                    + " · ".join(f"{counts[s]} {s}" for s in sorted(counts)) if said else
                    "Program Core: no session of the program on either backend")
    return not blockers, notes, blockers


def _why_busy(view) -> str:
    """A busy Claude member's reasons in the host's own words (``oc_claude.busy_reasons`` over its record), for the
    refusal; Program Core already decided it is busy. Empty for OpenCode, or when the host does not answer now."""
    if view.backend != "claude":
        return ""
    try:
        import oc_claude
        record = oc_claude.status(view.id).get("record") or {}
        why = "; ".join(oc_claude.busy_reasons(record)) or (
            f"automatic recovery {record['pending_recovery']} scheduled (it would wake the seat later: "
            f"`oc.sh seat cancel {view.id} --note …` if it is not wanted)" if record.get("pending_recovery")
            else f"state {record.get('state')}, owner {record.get('owner')}")
    except Exception:  # noqa: BLE001 — the reasons are words for the refusal; the verdict stands without them
        return ""
    return f": {why[:200]}"


# ----------------------------------------------------------------------------- the reply, the lock, the classes


class Refusal(Exception):
    """A plain refusal: its class is one of the contract's (running, unreadable, transient, account, uncertain,
    conflict, locked, archived, dock, usage)."""

    def __init__(self, cls: str, message: str):
        super().__init__(message)
        self.cls, self.message = cls, message


class Paused(Refusal):
    """The automatic seal's refusal of a program Dan's pause holds (U03 [ap:2UPBBM] §6.5; oc_seal_status.pause_hold: in
    force, or Program Core could not answer): a conflict, nothing written; the daily run keeps it as a quiet hold."""

    def __init__(self, message: str, hold: dict):
        super().__init__("conflict", message)
        self.hold = hold


class Reply:
    """The JSON reply of the locked contract, plus the human transcript (stderr with --json)."""

    def __init__(self, action: str, core: str, via: str, as_json: bool, out=None):
        self.data = {"schema": 1, "action": action, "core": core, "program": f"[ap:{core}]", "via": via,
                     "ok": False, "result": "refused", "outcome": None, "seal": None, "placement": None,
                     "root_archived": None, "writes": [], "warnings": [], "notes": [], "refusal": None,
                     "star": None, "message": ""}
        self.as_json = as_json
        self.out = out or sys.stdout     # the real stdout: with --json, run() sends every other print to stderr

    def say(self, line: str) -> None:
        print(line, file=sys.stderr if self.as_json else sys.stdout, flush=True)

    def wrote(self, what: str) -> None:
        self.data["writes"].append(what)

    def warn(self, line: str) -> None:
        self.data["warnings"].append(line)
        self.say(f"⚠️ {line}")

    def note(self, line: str) -> None:
        self.data["notes"].append(line)
        self.say(f"·  {line}")

    def done(self, result: str, message: str) -> int:
        self.data.update(ok=True, result=result, message=message)
        self.say(f"✅ {message}")
        return self.finish()

    def refuse(self, refusal: Refusal) -> int:
        self.data.update(ok=False, result="refused", refusal={"class": refusal.cls, "message": refusal.message},
                         message=refusal.message)
        self.say(f"❌ REFUSED ({refusal.cls}) — {refusal.message}")
        return self.finish()

    def code(self) -> int:
        if self.data["ok"]:
            return 0
        if (self.data["refusal"] or {}).get("class") == "usage":
            return 2
        return 3 if self.data["writes"] else 1

    def finish(self) -> int:
        if self.as_json:
            print(json.dumps(self.data, ensure_ascii=False), file=self.out, flush=True)
        return self.code()


ARCHIVED = "archived_node_read_only"
ACCOUNT_CODES = ("account_write_blocked", "rate_limited", "write_forbidden")
LOCK_SECONDS = 60.0


def write_class(error, lost: bool = False) -> str:
    """A failed write's class: archived · account · uncertain (the reply was lost) · transient."""
    code = tool_error_code(error)
    if code == ARCHIVED:
        return "archived"
    if code in ACCOUNT_CODES:
        return "account"
    return "uncertain" if lost else "transient"


def _unusable_dock_error(error) -> bool:
    """Missing or unusable seals Dock target: not_found, archived_node_read_only, or unresolvable/malformed region."""
    code = tool_error_code(error)
    if code in ("not_found", ARCHIVED):
        return True
    if code == "mutation_region_error":
        err = tool_error(error)
        extra = err.get("extra") if isinstance(err, dict) else None
        reason = extra.get("reason") if isinstance(extra, dict) else None
        return reason in ("unresolvable_region", "malformed_region")
    return False


# @beacon[
#   id=oc_seal@SealClient,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The seal scripts' Workflowy client: the stdlib Streamable-HTTP client on a fresh connection for every request, because the daemon closes an idle keep-alive connection after 5 s; nothing is ever re-sent.,
# ]
class SealClient(WorkflowyHTTP):
    """WorkflowyHTTP on a fresh connection for every request. The daemon (uvicorn) closes a keep-alive connection
    idle for 5 s, and a request sent on it fails at once ("Remote end closed connection without response"); a seal
    idles that long during its quiescence checks. A fresh connection is not a resend: a request that may have
    reached the daemon is never repeated (a lost reply stays `uncertain`)."""

    def _post(self, body):
        self._http.close()       # http.client opens a new connection for the next request
        return super()._post(body)

    async def __aexit__(self, *exc):
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)
        self._http.close()       # the session's DELETE goes out on a fresh connection too
        await super().__aexit__(*exc)


def client():
    """The one Workflowy client of a run: SealClient, never a retried tool call."""
    return SealClient()


@contextlib.asynccontextmanager
async def connected():
    """client(), opened. A daemon that doesn't answer the opening (refused, restarting) is Refusal('transient'):
    nothing can have been written yet."""
    async with contextlib.AsyncExitStack() as stack:
        try:
            wf = await stack.enter_async_context(client())
        except Exception as error:  # noqa: BLE001
            print(f"(Workflowy client: {type(error).__name__}: {str(error)[:200]})", file=sys.stderr)
            raise Refusal("transient", "Workflowy didn't answer. Nothing written.") from error
        yield wf


@contextlib.asynccontextmanager
async def program_lock(core: str, seconds: float = LOCK_SECONDS):
    """Per-program WSL lock: a non-blocking poll for `seconds`, then Refusal('locked'). Never an unbounded wait."""
    folder = Path(oc_history_settings.load().lock_dir) / "program-seal-locks"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(folder / f"{core}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Refusal("locked", "Still sealing elsewhere: another seal or unseal of this program held "
                                            f"its lock for {seconds:g} s. Nothing written; press again later.")
                await asyncio.sleep(0.25)
        yield
    finally:
        os.close(fd)


# ----------------------------------------------------------------------------- reads (by handle; archives answer)


async def read_node(wf, handle: str) -> dict:
    """Whole node.read through the shared banner splitter; retain archive status and exact note framing."""
    try:
        txt = await wf.read_note_text(handle)
    except Exception as error:  # noqa: BLE001
        return {"error": "transient", "detail": str(error)[:300], "archived": None, "name": "", "note": ""}
    j = note_json(txt)
    if j is not None and (j.get("error") or j.get("success") is False):
        detail = json.dumps(j.get("error"))[:300]
        return {"error": oc_seal_status.classify_error(j), "detail": detail, "archived": None,
                "name": "", "note": ""}
    archived, name, note = split_node_read(txt)
    return {"error": None, "detail": None, "archived": archived, "name": name, "note": note}


# @beacon[
#   id=oc-seal@root_children,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Read live direct-child notes through the existing scry file transport and owned-artifact cleanup so a large live subtree is not one MCP response. The raw cp boolean wins over derived completed and completedAt fields; legacy rows fall back to completed then the timestamp. Explicit inclusion keeps completed artifact lists readable. The specific archived-file-output refusal retains the existing in-band archived read through SealClient.,
# ]
async def root_children(wf, core: str, *, include_completed=False) -> list[dict]:
    """Live notes use the file reader; archives retain their in-band read. The raw completion boolean wins."""
    from oc_archive_cut import scry_source
    try:
        reply, terrain, _ = await scry_source(wf, f"[ap:{core}]", depth=1)
    except RuntimeError as error:
        if tool_error_code(error) != ARCHIVED:
            raise
        # This daemon intentionally refuses output_file for an archive. Preserve the old archived-seal path;
        # SealClient has no SDK SSE event cap. Never retry a live failure or a write here.
        txt = await wf.call("node", "scry", {"root_handle": f"[ap:{core}]", "depth": 1,
                                             "size_limit": 2 ** 63 - 1, "allow_anchor_dock": True})
        reply = note_json(txt)
        if (not reply or reply.get("error") or reply.get("success") is False
                or not isinstance(reply.get("root"), dict)):
            raise RuntimeError(f"archived child read of [ap:{core}] failed: {str(txt)[:200]}")
        children = reply.get("children") or []
    else:
        if (reply.get("mode") != "file" or not isinstance(terrain, dict)
                or not terrain.get("export_root_id") or terrain.get("export_root_children_status") != "complete"
                or not isinstance(terrain.get("nodes"), list)):
            raise RuntimeError(f"child read of [ap:{core}] is incomplete")
        children = terrain["nodes"]

    def completed(child):
        # Raw cp tracks both acts; derived completed/completedAt can survive a later state change in the cache.
        for key in ("cp", "completed"):
            if isinstance(child.get(key), bool):
                return child[key]
        return bool(child.get("completedAt"))

    return [c for c in children if isinstance(c, dict) and (include_completed or not completed(c))]


async def dock_children(wf, dock: str) -> list[dict]:
    """The seals Dock's live direct children (cache-only, never include_archives): [{uuid, name}]."""
    from oc_common import cached_children
    _, rows = await cached_children(wf, dock)
    return rows


def handle_of(name: str, fallback: str = "") -> str:
    m = re.match(r"^(?:\[name: not editable\]\s*)?(\[ap:[A-Z0-9]+\])", name or "")
    return m.group(1) if m else fallback


def seal_block(note: str) -> dict | None:
    from oc_common import extract_yaml_block
    block = extract_yaml_block(oc_seal_status.unescape(note), "program_seal")
    return (block or {}).get("program_seal") if block else None


# ----------------------------------------------------------------------------- the registry, whole

# @beacon[
#   id=oc_seal@registry_history,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Every Conductor tenure of the program, drained from Room.tenures on every page; a history that cannot be read complete refuses before any write, so a seal never checks only the rows the root's bounded mirror still shows.,
# ]
async def registry_history(wf, program: str) -> list[dict]:
    """The program's complete tenure history for quiescence and the seal's own counts.

    ``wf`` stays for the caller's existing shape; every row now comes from Room.tenures, never an archive."""
    try:
        return _room_tenures(program)
    except Exception as error:  # noqa: BLE001 — a seal must know every tenure before it writes
        text = " ".join(str(error).split())
        cls = oc_seal_status.classify_error(error)
        raise Refusal(cls, f"The program's tenure history could not be read ({text[:180]}). Nothing written.") from None


# @beacon[
#   id=oc_seal@archive_registry,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Ends the program's open Conductor tenure with ending 'sealed' after the seal has landed (a repeat press finds nothing open and only repairs the mirror), leaves dry runs and archived roots untouched, syncs the root's two-row mirror from the complete tenure history, and refuses retryably when the store or the mirror cannot be written.,
# ]
async def archive_registry(wf, args, reply, core: str) -> None:
    """A sealed program holds no open Conductor tenure; its root carries only the bounded mirror."""
    if args.dry_run or reply.data.get("root_archived"):
        return
    from engine.room import Room
    from engine.seats import mirror
    from engine.seats import tenures as seat_tenures
    program, scope = f"[ap:{core.upper()}]", f"program:[ap:{core.upper()}]"
    room = Room.open_commands()
    try:
        held = seat_tenures.holder(room.store, room.seats.roles, "conductor", scope=scope)
        if held is not None:
            seat_tenures.end(room.store, room.seats.roles, scope=scope, role="conductor",
                             expect=held.number, ending="sealed")
    except Exception as error:  # noqa: BLE001 — the seal stands; the next press finishes the close
        detail = " ".join(str(error).split())[:200]
        reply.warn(f"the Conductor tenure could not be ended sealed: {detail}")
        raise Refusal("transient", f"Sealed in Workflowy ({reply.data['seal']}), but the program's Conductor tenure "
                                   f"could not be ended sealed ({detail[:120]}). Press again to finish.") from None
    finally:
        room.store.close()
    try:
        rows = _room_tenures(program)
        synced = await mirror._sync_root_mirror_async(wf, program, rows)
    except Exception as error:  # noqa: BLE001 — the seal stands; the next press repairs the mirror
        detail = " ".join(str(error).split())[:200]
        reply.warn(f"the root mirror could not be synced: {detail}")
        raise Refusal("transient", f"Sealed in Workflowy ({reply.data['seal']}), but the root mirror could not be "
                                   f"synced ({detail[:120]}). Press again to finish.") from None
    reply.wrote("registry")
    if held is not None:
        reply.note(f"Conductor {held.number:03d} ended sealed; the root mirror carries {synced['rows']} tenure row(s).")
    else:
        reply.note(f"No Conductor tenure was open; the root mirror carries {synced['rows']} tenure row(s).")


# ----------------------------------------------------------------------------- writes


async def capture(wf, parent: str, name: str, note: str, *, record_kind: str = "log") -> tuple[str, str]:
    """Capture a log-kind Seal or the caller's kind → (handle, error). A lost reply raises Refusal('uncertain')."""
    try:
        reply = await wf.call("anchor", "point.capture",
                              {"parent_handle": parent, "name": name, "content": note, "ap_id": "auto",
                               "record_kind": record_kind})
    except Exception as error:  # noqa: BLE001
        raise Refusal(write_class(error, lost=True),
                      f"Workflowy's reply to the seal capture was lost ({str(error)[:160]}); the next press looks "
                      "first.")
    j = note_json(reply)
    err = tool_error(j) if j is not None else {}
    if not j or err or j.get("success") is False:
        text = (json.dumps(err or j.get("error")) if j else str(reply))[:300]
        return "", WorkflowyErrorText(text, error=err or None)
    ap_id = str(find_yaml_key(j, "ap_id") or "")
    return (ap_id, "") if ap_id else ("", f"capture acknowledged without an AP-ID: {str(reply)[:200]}")


async def edit_note(wf, handle: str, search: str, replace: str) -> str:
    """One search/replace note edit → '' or the error text. A lost reply raises Refusal('uncertain')."""
    try:
        reply = await wf.call("node", "edit", {"node_handle": handle, "note_search": search,
                                               "note_replace": replace, "diff": "none"})
    except Exception as error:  # noqa: BLE001
        raise Refusal(write_class(error, lost=True),
                      f"Workflowy's reply to the edit of {handle} was lost ({str(error)[:160]}); the next press "
                      "looks first.")
    j = note_json(reply)
    err = tool_error(j) if j is not None else {}
    if j and (err or j.get("success") is False):
        return WorkflowyErrorText(json.dumps(err or j.get("error"))[:300], error=err or None)
    return ""


def pointer_line(root_note: str) -> str | None:
    """The exact `seal: null` line of the root's program_interface (raw text, so an escaped note still matches)."""
    m = re.search(r"^(\s*)seal:\s*(null|None|~)?\s*$", root_note, flags=re.M)
    return m.group(0) if m else None


def transition_edit(note: str, *, to: str, outcome: str | None, actor: str, authority: str,
                    reason: str) -> tuple[str, str]:
    """(old fenced program_seal block, new block): `state:` set to `to`, finalized `outcome:` updated, and one
    transition appended. Works on the raw note text; never re-serializes the YAML."""
    fences = list(re.finditer(r"```(?:yaml|yml)?[^\n]*\n(.*?)```", note, flags=re.S))
    fence = next((f for f in fences if re.search(r"^\s*program_seal\s*:", f.group(1), flags=re.M)), None)
    if fence is None:
        raise Refusal("conflict", "the seal note has no fenced program_seal block to edit; Ask a Manager.")
    old = fence.group(0)
    body = fence.group(1)
    states = list(re.finditer(r"^(\s*)state:\s*\S+\s*$", body, flags=re.M))
    if len(states) != 1:
        raise Refusal("conflict", f"the seal note has {len(states)} `state:` lines; Ask a Manager.")
    frm = re.sub(r"^\s*state:\s*", "", states[0].group(0)).strip()
    body = body[:states[0].start()] + f"{states[0].group(1)}state: {to}" + body[states[0].end():]
    if outcome:
        body = re.sub(r"^(\s+)outcome:\s*\S+\s*$", lambda m: f"{m.group(1)}outcome: {outcome}", body, count=1,
                      flags=re.M)
    q = lambda s: str(s).replace("\\", "\\\\").replace('"', "'")  # noqa: E731
    stamp = f"{datetime.now().strftime('%Y-%m-%d %H:%M')} (clock-read by oc_seal.py)"
    lines = body.rstrip("\n").split("\n")
    tr = next((i for i, ln in enumerate(lines) if re.match(r"^\s*transitions\s*:", ln)), None)
    if tr is None:
        indent = "  "
        lines += [f"{indent}transitions:"]
        tr, item_indent = len(lines) - 1, indent + "  "
    else:
        base = len(lines[tr]) - len(lines[tr].lstrip())
        first = next((ln for ln in lines[tr + 1:] if ln.lstrip().startswith("- ")), None)
        item_indent = " " * ((len(first) - len(first.lstrip())) if first is not None else base + 2)
        end = tr + 1
        while end < len(lines) and (not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > base
                                    or lines[end].lstrip().startswith("- ")):
            end += 1
        while end - 1 > tr and not lines[end - 1].strip():
            end -= 1
        tr = end - 1
    item = [f'{item_indent}- at: "{stamp}"', f"{item_indent}  from: {frm}", f"{item_indent}  to: {to}",
            f'{item_indent}  actor: "{q(actor)}"', f'{item_indent}  authority: "{q(authority)}"',
            f'{item_indent}  reason: "{q(reason)}"']
    lines[tr + 1:tr + 1] = item
    new = old.replace(fence.group(1), "\n".join(lines) + "\n", 1)
    return old, new


# ----------------------------------------------------------------------------- composing a seal


def actor_of(args) -> tuple[str, str, str]:
    """(actor, origin, authority) for the seal note."""
    if args.via == "daily":
        return "Daily archive", "Manager-Session-320 [ap:XEDMKE]", args.authority
    if args.via.startswith("app:"):
        device = args.via.split(":", 1)[1]
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        return ("Dan via the Manager App", "Manager App",
                args.authority or f"Dan's press in the Manager App ({device}), {stamp}")
    return f"program_manager {args.nnn}", f"Manager-Session{args.nnn.replace('(Manager-Session', '').replace(')', '')}", args.authority


def app_account(parsed: dict, card: dict | None, outcome: str, finished: bool, root_archived: bool,
                ledger: tuple[int, list[str]] = (0, []), *, daily: bool = False) -> str:
    """Compose the App or daily seal's account from the card and the record, without claiming a review."""
    opening = ("*The daily archive sealed this quiet, done quick program on Dan's word [ap:XEDMKE]; "
               "nobody reviewed the program for this seal.*" if daily else
               "*Composed by the Manager App at the moment of the press; nobody reviewed the program for this seal.*")
    out = [opening, ""]
    if card and card.get("purpose"):
        for key in ("purpose", "result"):
            part = card.get(key)
            if part:
                state = f" · {part.get('state')}" if key == "result" else ""
                out.append(f"**Card {key.title()}**{state}: {part.get('text', '').strip()}")
    if daily or (card and card.get("purpose")):
        owed = ((card or {}).get("owed") or {}).get("items") or []
        out.append("**Card Owed:** " + ("; ".join(owed) if owed else "none"))
    if parsed.get("kind") == "quick":
        qs = parsed.get("quick_state") or {}
        out.append(f"**quick_state** (left as it was): state `{qs.get('state')}`"
                   + (f" · result {qs.get('result')}" if qs.get("result") else "")
                   + (f" · question: {qs.get('question')}" if qs.get("question") else ""))
        if qs.get("record"):
            out.append(f"**Record:** {str(qs.get('record')).strip()}")
    else:
        rows = parsed.get("rows") or []
        newest = max(rows, key=lambda r: int(r.get("number") or 0), default=None)
        out.append(f"**Full program:** {len(rows)} registry row(s)"
                   + (f"; the newest, -{int(newest.get('number') or 0):03d}, reports {newest.get('report') or 'nothing'}"
                      if newest else "") + ". That, the card and its Ledger are all this press read.")
    total, unfated = ledger
    if total:
        out.append(f"**Ledger:** {total} item(s)" + (
            f"; {len(unfated)} have no fate and stay open: {', '.join(unfated)}. Named here so nothing is silently "
            "lost; a Manager can give them fates later." if unfated else "; every one has a fate."))
    if outcome == "stopped" and finished and not (card and card.get("result")):
        out.append("**Outcome:** the program's record says done; closed without review; no verdict.")
    elif outcome == "stopped" and not finished:
        out.append("**Outcome:** stopped. The record does not say finished, so this is a stop, never a verdict.")
    out.append("Worktrees were not assessed in this account." if daily else "Worktrees were not assessed by this press.")
    if root_archived:
        out.append("The program's root is Workflowy-archived (read-only): this seal lives in 🔒 Seals of archived "
                   "programs, the seal index line is the link, and the program can never run again.")
    return "\n\n".join(out)


# @beacon[
#   id=auto-beacon@compose_seal-6m4d,
#   role=compose_seal,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The Program Seal note: the Manager-direct App or daily actor and authority, resolved outcome, guidance, account and lifecycle history.,
# ]
def compose_seal(program: str, args: argparse.Namespace, rows: list[dict], account: str, outcome: str) -> str:
    """The seal YAML, guidance, account and history, including the unattended daily actor."""
    actor, origin, authority = actor_of(args)
    authority = authority.replace('"', "'")
    app = args.via.startswith("app:")
    daily = args.via == "daily"
    evidence = ", ".join(f'"{e}"' for e in (args.evidence or []))
    newest = sorted(rows, key=lambda r: int(r.get("number") or 0), reverse=True)
    planned = sum(1 for r in newest if r.get("state") in ("planned", "reserved"))
    finalized_actor = actor if app or daily else f"oc_seal.py {args.nnn}"
    reason = ("Dan's press in the Manager App; quiescence verified live immediately before." if app else
              "Daily archive on Dan's standing word; quiescence verified live immediately before." if daily else
              "Manager-direct seal of a finished program; quiescence verified live immediately before.")
    yaml_block = f"""```yaml
program_seal:
  schema_version: 1
  program: "{program}"
  state: sealed
  request:
    by_role: human
    origin: "{origin}"
    authority: "{authority}"
    human_present: {"false" if daily else "true"}
  finalized:
    by_role: program_manager
    actor: "{finalized_actor}"
    at: "{today()} (clock-read by oc_seal.py)"
    outcome: {outcome}
  evidence: [{evidence}]
  transitions:
    - at: "{today()} (clock-read by oc_seal.py)"
      from: none
      to: sealed
      actor: "{actor}"
      authority: "{authority}"
      reason: "{reason}"
```"""

    who = ("by **Dan's own press in the Manager App** (`oc_seal.py --via " + args.via + "`)" if app else
           "by the **daily archive** under Dan's standing word [ap:XEDMKE]" if daily else
           "**Manager-direct** by `oc_seal.py` on the human's word")
    guidance = f"""## Manager / human guidance

Sealed {who}, on the [ap:TE9FXV] recipe — no conductor invoked, no fabricated Conductor Report, no
`ConductorState` edit. Quiescence was checked **live** and not from stored words: {len(newest)} registry row(s)
read, every session and every worker descendant idle, every Claude Code session of the program quiet.

**Outcome recorded: `{outcome}`.** {'Work stopped or incomplete is sealed as such, on purpose — this is a stop on further execution, never a verdict that the work succeeded.' if outcome == 'stopped' else 'Every verdict this program reached stands as the conductor wrote it; this seal adds no new judgement.'}

**What this seal does not do.** It is not an evidence seal, and it changes no report. Read the program
root, its Conductor Report and its Ledger for the record itself; this page is the administrative stop.

**Reopening:** `oc.sh seal {program} --reopen` (the Manager App's 🔓 Unseal) sets `state: reopened` and appends a
transition here, then a reopen line in the seal index; nothing is deleted. Seal again puts this same note back.
"""
    warnings = ""
    if planned:
        warnings += (f"\n**⚠️ {planned} registry row(s) still read `planned`/`reserved`** — a seed that was "
                     f"never ignited. The seal does not launder that into execution.\n")
    if not app and not (args.evidence or []):
        warnings += "\n**⚠️ No `--evidence` handles were supplied.** The seal carries none. Say which records matter.\n"
    history = f"""## Lifecycle history

- **{today()}** · `none → sealed` · actor `{actor}` · authority: {authority} · outcome `{outcome}`.
"""
    body = "\n".join(x for x in [yaml_block, guidance, warnings, "## Sealing account", account.strip(), history] if x)
    return f"# {SEAL_NAME}\n\n{body}"


def title_of(root_name: str, program: str) -> str:
    """The program's plain title from its root's name line (no AP-ID, tags, decoration or PROGRAM prefix)."""
    from program_cards import program_title
    return program_short_name(program_title(re.sub(r"^\[name: not editable\]\s*", "", root_name or "")), program)


def seal_name(title: str, core: str) -> str:
    """Every seal AP is named with its program's core, so the seals Dock can be searched by it."""
    return f"{SEAL_NAME} · {title} ([ap:{core}])"


# @beacon[
#   id=oc_seal@strip_board_row,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Remove a sealed full program's Board row by an anchored match: a "- " row whose FIRST AP handle is the program's; more than one match is refused for a hand, never guessed.,
# ]
async def strip_board_row(wf, board: str, core: str) -> str:
    """Delete the program's `- … [ap:CORE] …` row from the Board note. Returns a detail line; raises on ambiguity."""
    node = await read_node(wf, board)
    if node["error"]:
        raise RuntimeError(f"{board}: not readable ({node['detail']})")
    hits = []
    for ln in node["note"].split("\n"):
        first = re.search(r"\[ap:[A-Z0-9]+\]", ln)
        if ln.lstrip().startswith("- ") and first and first.group(0) == f"[ap:{core}]":
            hits.append(ln)
    if not hits:
        return f"no row for [ap:{core}] on {board} (nothing removed)"
    if len(hits) > 1:
        raise RuntimeError(f"{board}: {len(hits)} rows start with [ap:{core}]; remove by hand, do not guess")
    error = await edit_note(wf, board, hits[0] + "\n", "")
    if error:
        raise RuntimeError(f"{board}: row removal failed: {error}")
    return f"row removed from {board}: {hits[0][:110]}…"


def start_archive_child(core: str) -> None:
    """Detached nice-19 History archive, with stdout/stderr drained into bounded diagnostics."""
    log = Path(oc_history_settings.load().archive_path).parent / "history.log"
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    subprocess.Popen([sys.executable, str(Path(__file__).with_name("diagnostic_log.py")), "--run", str(log),
                      "nice", "-n", "19", "bash", str(Path(__file__).with_name("oc.sh")),
                      "history", "archive", "--program", core],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)


# ----------------------------------------------------------------------------- seal


# @beacon[
#   id=oc_seal@resolve_outcome,
#   slice_labels=opc-history,opc-engine,
#   kind=ast,
#   comment=The seal's outcome, read off Program Core's one reading (R8 e of R8L9XH), never the card interpreted here: finished when its status reading says done (oc_seal_status.record_finished: the card's current Result, else quick_state); auto is rules.auto_outcome (completed when the card's current Result says done and it owes nothing; a typed seal request is not owed, so Dan's App press on a done card whose only open item is that request records completed). With --via app:* a completed request on a record that does not say finished is sealed stopped.,
# ]
def resolve_outcome(args, parsed: dict, card: dict | None, reply: Reply) -> tuple[str, bool]:
    """(outcome, finished). auto: Program Core's ``auto_outcome``, completed when the card's current Result says done
    and owes nothing (a typed seal request is not owed). With --via app:* a completed request on a record that does not
    say finished is sealed stopped."""
    from engine.meta import rules
    finished = oc_seal_status.record_finished(parsed, card)
    requested = args.outcome or ("auto" if args.via.startswith("app:") else "completed")
    if requested == "auto":
        return rules.auto_outcome(rules.card_records(card)), finished
    if requested == "completed" and args.via.startswith("app:") and not finished:
        reply.warn("the record does not say finished, so it is sealed stopped: unfinished work is never completed")
        return "stopped", finished
    return requested, finished


def ledger_open(children: list[dict]) -> tuple[int, list[str]]:
    """(items, ids needing a fate) of the root's #prog-ledger child, from the child read already made."""
    import oc_ledger
    for child in children:
        if re.search(r"#prog-ledger\b", child.get("name") or ""):
            items = oc_ledger.parse(oc_seal_status.unescape(child.get("note")))
            return len(items), [i["id"] for i in items if i["state"] == oc_ledger.NEEDS_FATE]
    return 0, []


async def existing_seals(wf, core: str, root: dict, parsed: dict, line: dict | None, reply: Reply,
                         children: list[dict]) -> list[dict]:
    """Every seal note this program has: the root pointer's, typed direct children, a seals-Dock child named with
    the core (archived roots), and the index line's. → [{handle, state, archived, under_root, error}] by handle."""
    found: dict[str, dict] = {}

    def add(handle, **facts):
        if handle and handle not in found:
            found[handle] = {"handle": handle, **facts}

    for child in children:
        block = seal_block(child.get("note") or "")
        if block is not None:
            add(handle_of(child.get("name") or "", child.get("id") or ""), state=block.get("state"),
                archived=root["archived"], under_root=True, error=None)
    if root["archived"]:
        dock = oc_history_settings.load().seals_dock
        try:
            for row in await dock_children(wf, dock):
                if f"[ap:{core}]" in (row.get("name") or ""):
                    add(handle_of(row.get("name") or "", row.get("uuid") or ""), under_root=False)
        except Exception as error:  # noqa: BLE001
            reply.warn(f"the seals Dock could not be read ({str(error)[:120]})")
    for handle in (parsed.get("pointer"), (line or {}).get("seal")):
        if handle:
            add(str(handle), under_root=None)
    for handle, facts in found.items():
        if "state" in facts and facts.get("state") is not None:
            continue
        node = await read_node(wf, handle)
        if node["error"] == "transient":
            raise Refusal("transient", f"Workflowy didn't answer the read of {handle}. Nothing written.")
        block = seal_block(node["note"]) if not node["error"] else None
        facts.update(state=(block or {}).get("state") if block is not None else None,
                     archived=node["archived"], error=node["error"] or (None if block is not None else "untyped"))
    return list(found.values())


# @beacon[
#   id=oc_seal@run_seal,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=With the caller's program lock held, parse_root supplies root identity and the daily route's same done-quick verdict as discovery and admission. An automatic (daily) seal of a program Dan's pause holds, or one whose pause Program Core cannot answer for, is refused there, under that lock (Paused, from oc_seal_status.pause_hold: asked fresh only for a root holding a pause block), so a pause that lands after discovery wins; Dan's own seal (the App, the CLI) is admitted paused and ends the pause. Read the whole registry and verify live quiescence before sealing; live child notes travel out of band and archived reads keep their daemon-supported route. Daily seals stay under live roots and never touch stars. CLI routes retain retries and the shared finalizer.,
# ]
async def run_seal(args, reply: Reply, *, workflowy=None, check_root=None) -> int:
    """Seal using the shared root reading, caller's lock and optional open client and live eligibility check. An
    automatic (daily) seal is refused while Dan's pause holds the program (U03 §6.5); Dan's own seal never is."""
    core, program = args.core, f"[ap:{args.core}]"
    daily = args.via == "daily"
    async with (contextlib.nullcontext(workflowy) if workflowy is not None else connected()) as wf:
        root = await read_node(wf, program)
        reply.data["root_archived"] = root["archived"]
        if root["error"] == "transient":
            raise Refusal("transient", f"Workflowy didn't answer ({root['detail']}). Nothing written.")
        if root["error"] == "unreadable":
            if not args.root_missing:
                raise Refusal("unreadable", "The program's root isn't in Workflowy or any archive file. Ask a "
                                            "Manager. Nothing written.")
            return await seal_root_missing(wf, args, reply)
        if args.root_missing:
            raise Refusal("usage", "--root-missing is for a root in no store; this root reads. Seal it normally.")
        if daily and root["archived"]:
            raise Refusal("archived", "The daily archive seals live quick programs only.")
        if check_root is not None:
            await check_root(root)
        parsed = oc_seal_status.parse_root(root["note"])
        if not parsed["program"]:
            raise Refusal("conflict", f"{program}: {parsed['identity_error']}. Ask a Manager.")
        if daily and not parsed["done_quick"]:
            raise Refusal("conflict", f"{program}: {parsed['quick_error']}.")
        if daily:   # never sealed by age while Dan's pause holds it: asked here, under the program's lock (§6.5)
            hold = await oc_seal_status.pause_hold(core, root["note"])
            if hold:
                raise Paused(f"{program}: {hold['why']}: not sealed by age; Dan's own seal still works. Nothing "
                             "written.", hold)
        # Every tenure the program ever had is in seats_tenures: quiescence and the seal's own counts never check
        # only what the root's two-row mirror still shows. One Room read, before outcome or quiescence.
        parsed["rows"] = await registry_history(wf, program)
        title = title_of(root["name"], program)
        reply.say(f"SEAL · {program}  {title}{' · 🗄️ record archived' if root['archived'] else ''}")
        latest = oc_seal_ledger.latest()
        line = latest.get(core)
        in_force = bool(line and line.get("state") != "reopened")
        try:
            children = await root_children(wf, core)
        except Exception as error:  # noqa: BLE001
            raise Refusal("transient", f"Workflowy didn't answer the child read ({str(error)[:160]}). Nothing written.")
        seals = await existing_seals(wf, core, root, parsed, line, reply, children)
        live = [s for s in seals if s.get("state") in ("sealed", "reopened") and not (
            s.get("state") == "reopened" and s.get("archived"))]
        odd = [s for s in seals if s.get("error") == "untyped"]
        if len(live) > 1 or odd:
            names = ", ".join(s["handle"] for s in live + odd)
            raise Refusal("conflict", f"This program has {len(live) + len(odd)} seal records ({names}): Ask a "
                                      "Manager. Nothing written.")
        card = None
        try:
            from program_cards import ProgramCards
            card = ProgramCards().load(core)
        except Exception:  # noqa: BLE001
            pass
        seal = live[0] if live else None
        if seal and seal["state"] == "sealed":
            return await finish_existing(wf, args, reply, core, root, parsed, seal, line, in_force)
        lost = None
        if not seal and in_force and line.get("seal"):
            lost = line["seal"]
            if not root["archived"]:
                raise Refusal("conflict", f"🔒 seal record missing: the index names {lost}, which can't be read. "
                                          "Ask a Manager. Nothing written.")
        elif not seal and parsed["pointer"]:
            if not (root["archived"] and parsed["pointer"] in {
                    s["handle"] for s in seals if s.get("state") == "reopened" and s.get("archived")}):
                raise Refusal("conflict", f"The root points at seal {parsed['pointer']}, which can't be read. Ask a "
                                          "Manager. Nothing written.")
            # Unsealed, then archived with its program: that note reads fine and seals nothing; a new seal goes into
            # the seals Dock, as for any archived root.
            reply.note(f"the earlier seal {parsed['pointer']} was archived reopened with the program; it stays as it is")

        outcome, finished = resolve_outcome(args, parsed, card, reply)
        clear, notes, blockers = quiescence(parsed["rows"], program)
        for n in notes:
            reply.note(n)
        if not clear:
            unknown = [b for b in blockers if any(m in b for m in ("cannot verify", "not sealing blind"))]
            if unknown and len(unknown) == len(blockers):
                raise Refusal("transient", f"Can't rule out a running worker: {unknown[0]}. Nothing written.")
            busy = [b for b in blockers if b not in unknown]
            raise Refusal("running", f"Running: {busy[0]}. Can't seal while it runs. Ask a Manager to stop it.")
        reply.data["outcome"] = outcome
        actor, _origin, authority = actor_of(args)

        if seal:   # Seal again: the same note goes back to sealed
            if seal.get("archived"):
                raise Refusal("archived", "This seal was archived with the program and can't be changed. Nothing "
                                          "written.")
            node = await read_node(wf, seal["handle"])
            old, new = transition_edit(node["note"], to="sealed", outcome=outcome, actor=actor, authority=authority,
                                        reason="Sealed again" + (" from the Manager App." if args.via.startswith("app:") else "."))
            if daily:
                new += "\n\n### Daily sealing account\n\n" + app_account(
                    parsed, card, outcome, finished, False, daily=True)
            if args.dry_run:
                reply.say("-" * 96 + "\n" + new + "\n" + "-" * 96)
                reply.say(f"DRY RUN — would seal {seal['handle']} again (the block above), then append an index line; "
                          "nothing written.")
                return await after_writes(wf, args, reply, core, seal["handle"], outcome, parsed, "resealed")
            error = await edit_note(wf, seal["handle"], old, new)
            if error:
                cls = write_class(error)
                raise Refusal("archived" if cls == "archived" else cls,
                              f"Seal again: the edit of {seal['handle']} was refused ({error[:160]}). Nothing written.")
            reply.wrote("note_edit")
            handle, placement = seal["handle"], "root" if seal.get("under_root") else (
                "dock" if root["archived"] else "root")
            result = "resealed"
        else:
            account = (read_text_source(args.account) if args.account else
                       app_account(parsed, card, outcome, finished, root["archived"], ledger_open(children), daily=daily)
                       if daily or args.via.startswith("app:")
                       else "*(no account supplied — `--account FILE` carries the sealing account)*")
            note = compose_seal(program, args, parsed["rows"], account, outcome)
            if args.dry_run:
                reply.say("-" * 96 + "\n" + note + "\n" + "-" * 96)
                reply.say("DRY RUN — nothing written. The root's seal: line and the Board row are untouched.")
                return await after_writes(wf, args, reply, core, None, outcome, parsed, "sealed")
            handle, placement = await capture_where(wf, reply, core, title, note, root, allow_dock=not daily)
            result = "sealed"
            if lost:
                reply.warn(f"the earlier seal record {lost} was lost from Workflowy; this is a new one")
        reply.data.update(seal=handle, placement=placement)

        if placement == "root" and not root["archived"] and not parsed["pointer"]:
            handle, placement = await set_pointer(wf, reply, core, title, root, handle, args, parsed, outcome, card,
                                                  finished)
            reply.data.update(seal=handle, placement=placement)
        return await after_writes(wf, args, reply, core, handle, outcome, parsed, result, notes_before=blockers)


async def capture_where(wf, reply: Reply, core: str, title: str, note: str, root: dict, *, allow_dock=True) -> tuple[str, str]:
    """Capture under the root; fall back to the seals Dock only for the ordinary seal routes."""
    if not root["archived"]:
        handle, error = await capture(wf, f"[ap:{core}]", seal_name(title, core), note)
        if handle:
            reply.wrote("capture")
            return handle, "root"
        if write_class(error) != "archived":
            raise Refusal(write_class(error), f"The seal capture was refused ({error[:160]}). Nothing written.")
        if not allow_dock:
            raise Refusal("archived", "The program was archived before the daily seal capture.")
        reply.note("the root refused the capture as archived: the seal goes into 🔒 Seals of archived programs")
        reply.data["root_archived"] = True
    return await capture_dock(wf, reply, core, title, note), "dock"


async def capture_dock(wf, reply: Reply, core: str, title: str, note: str) -> str:
    dock = oc_history_settings.load().seals_dock
    if not dock:
        raise Refusal("dock", "The seals Dock isn't configured (seals_dock). Ask a Manager. Nothing written.")
    handle, error = await capture(wf, dock, seal_name(title, core), note)
    if handle:
        reply.wrote("capture_dock")
        return handle
    if _unusable_dock_error(error):
        raise Refusal("dock", f"The seals Dock isn't writable ({error[:160]}). Ask a Manager.")
    cls = write_class(error)
    if cls in ("account", "transient"):
        raise Refusal(cls, f"The seal capture in the seals Dock was refused ({error[:160]}).")
    raise Refusal("dock", f"The seals Dock isn't writable ({error[:160]}). Ask a Manager.")


async def set_pointer(wf, reply: Reply, core, title, root, handle, args, parsed, outcome, card, finished):
    """Point program_interface.seal at the seal; after an archive keep a readable seal in place.

    Only ordinary seals can fall back to the seals Dock. Never retry the pointer.
    """
    old = pointer_line(root["note"])
    if old is None:
        reply.warn("no `seal: null` line in the root's program_interface: the pointer needs a hand")
        return handle, "root"
    new = re.sub(r"seal:.*$", f'seal: "{handle}"', old)
    error = await edit_note(wf, f"[ap:{core}]", old, new)
    if not error:
        reply.wrote("pointer")
        return handle, "root"
    cls = write_class(error)
    if cls != "archived":
        raise Refusal(cls, f"The seal note {handle} exists, but the root pointer write was refused ({error[:160]}). "
                           "Press again to finish.")
    reply.data["root_archived"] = True
    back = await read_node(wf, handle)
    if not back["error"]:
        reply.note(f"the root was archived after the capture; its seal {handle} reads back, so it stays (no pointer)")
        return handle, "root"
    if args.via == "daily":
        raise Refusal("archived", f"The program was archived after capture, and its seal {handle} does not read back.")
    reply.note("the root was archived after the capture and the seal did not survive: a new one goes into the seals Dock")
    account = app_account(parsed, card, outcome, finished, True) if args.via.startswith("app:") else \
        (read_text_source(args.account) if args.account else "*(no account supplied)*")
    note = compose_seal(f"[ap:{core}]", args, parsed["rows"], account, outcome)
    return await capture_dock(wf, reply, core, title, note), "dock"


async def finish_existing(wf, args, reply, core, root, parsed, seal, line, in_force) -> int:
    """An existing seal: finish missing writes, then retry development cleanup through the shared finalizer."""
    handle = seal["handle"]
    placement = "root" if seal.get("under_root") or (parsed["pointer"] == handle) else "dock"
    node = await read_node(wf, handle)
    outcome = ((seal_block(node["note"]) or {}).get("finalized") or {}).get("outcome") if not node["error"] else None
    outcome = outcome if outcome in ("completed", "stopped") else "completed"
    reply.data.update(seal=handle, placement=placement, outcome=outcome)
    if in_force and line.get("seal") in (None, handle) and (parsed["pointer"] or placement == "dock" or root["archived"]):
        if args.clear_star and args.dry_run:
            reply.say("DRY RUN — would clear the program ★; nothing written.")
        elif args.clear_star:
            clear_star(reply, core)
        return await after_writes(wf, args, reply, core, handle, outcome, parsed, "already_sealed",
                                  recheck=False, index=False)
    if args.dry_run:
        reply.say(f"DRY RUN — would finish the seal {handle}; nothing written.")
        return await after_writes(wf, args, reply, core, handle, outcome, parsed, "finished")
    if placement == "root" and not root["archived"] and not parsed["pointer"]:
        title = title_of(root["name"], f"[ap:{core}]")
        handle, placement = await set_pointer(wf, reply, core, title, root, handle, args, parsed, outcome, None,
                                              outcome == "completed")
        reply.data.update(seal=handle, placement=placement)
    index = not (in_force and line.get("seal") in (None, handle))
    return await after_writes(wf, args, reply, core, handle, outcome, parsed, "finished", recheck=False, index=index)


def _open_prog_records(store):
    """The program records one seal writes through: schemas ensured, the live Mail, the W3-A Docket and the roles.

    ``engine.dk`` is W3-A's package; when it is not joined this raises and the caller turns that into its existing
    transient refusal, never a seal that silently leaves an open Docket decision behind."""
    import engine.prog as prog
    from engine.dk import Docket
    from engine.msg import Mail
    from engine.seats import load as load_roles, tenures
    mail = Mail(store)
    prog.ensure(store)
    Mail.ensure(store)
    tenures.ensure(store)
    Docket.ensure(store)
    return prog.ProgRecords(store, mail=mail, docket=Docket(store, mail=mail), roles=load_roles())


def _say_seal_preview(core: str, reply: Reply) -> None:
    """Best-effort, read-only: what sealing would settle. A store pending its cutover is simply not previewed."""
    try:
        from engine.room import Room
        room = Room.open()
        try:
            answer = room.seal_preview(f"[ap:{core}]")
        finally:
            room.store.close()
    except Exception as error:  # noqa: BLE001 — a preview never blocks the dry run
        reply.say(f"Seal preview unavailable ({type(error).__name__}: {str(error)[:120]}).")
        return
    if not answer.get("ok"):
        problem = answer.get("error") or {}
        reply.say(f"Seal preview unavailable ({problem.get('code')}: {problem.get('message')}).")
        return
    data = answer.get("data") or {}
    counts = (("open_tenures", "open tenure(s)"), ("pending_messages", "pending message(s)"),
              ("pending_wakes", "pending wake(s)"), ("in_flight_messages", "in-flight message(s)"),
              ("open_decisions", "open decision(s)"), ("open_desk_cards", "open Desk card(s)"),
              ("open_waits", "open wait(s)"))
    reply.say("Seal preview — " + ", ".join(f"{len(data.get(key) or [])} {label}" for key, label in counts)
              + ("; already sealed." if data.get("already_sealed") else "."))


# @beacon[
#   id=oc-seal@after_writes,
#   slice_labels=opc-basic,opc-allocator-agent,
#   kind=ast,
#   comment=Finalize an acknowledged seal across CLI App and daily callers: remove its queue entry best effort, write the seal through ProgRecords.seal's atomic four-module transaction (seal record, open waits, tenure, mailbox return and Docket decisions) in the engine store, then retain existing archive stars quiescence development cleanup and reply behavior. Dry runs write nothing and print a read-only Seal preview.,
# ]
async def after_writes(wf, args, reply, core, handle, outcome, parsed, result, notes_before=(), recheck=True,
                       index=True, registry=True) -> int:
    """Remove the overlay entry after a real seal, then retain the existing cleanup and reply.

    registry=False is a root in no store: there are no rows to read or move."""
    if args.dry_run or result == "already_sealed":
        index, recheck = False, False
    if args.dry_run:
        _say_seal_preview(core, reply)
    if not args.dry_run:
        from oc_allocator_queue import event
        await event(f"[ap:{core}]", remove=True, fact="removed on seal")
    try:
        if index:
            with Store.open() as store:
                _open_prog_records(store).seal(f"[ap:{core}]", outcome=outcome, seal_ap=handle, by="oc_seal",
                                               via=args.via)
            reply.wrote("index")
    except Exception as error:  # noqa: BLE001 — the Workflowy seal stands; a press again finishes the record
        detail = str(error).replace("\n", " ").replace("\r", " ")
        reply.warn(f"seal record write failed: {detail}; the seal stands.")
        raise Refusal("transient", f"Sealed in Workflowy ({handle}), but the seal record couldn't be written "
                                   f"({detail[:120]}). Press again to finish.")
    # The sealed root keeps no session rows: closed rows go whole into the writable archive. A repeat press reaches
    # this too, so an interrupted move finishes there instead of leaving the root growing (or the rows lost).
    if registry:
        await archive_registry(wf, args, reply, core)
    if not args.dry_run and result != "already_sealed" and not args.no_archive:
        try:
            start_archive_child(core)
            reply.wrote("archive_child")
        except Exception as error:  # noqa: BLE001 — the seal stands; the next scheduled sweep takes the history
            detail = str(error).replace("\n", " ").replace("\r", " ")
            reply.warn(f"history archive not started: {detail}; the next sweep takes it")
    board = args.board or (oc_history_settings.load().seal_board if args.via.startswith("app:") else None)
    if not args.dry_run and result != "already_sealed" and board and parsed.get("kind") == "full":
        try:
            reply.note(await strip_board_row(wf, board, core))
            reply.wrote("board")
        except Exception as error:  # noqa: BLE001
            reply.warn(f"{error}. The seal stands; the Board row needs a hand.")
    if not args.dry_run and result != "already_sealed" and args.clear_star:
        clear_star(reply, core)
    if recheck:
        clear, _notes, blockers = quiescence(parsed["rows"], f"[ap:{core}]")
        busy = [b for b in blockers if b not in notes_before and not any(
            m in b for m in ("cannot verify", "not sealing blind"))]
        if busy:
            reply.warn(f"{busy[0]} started during the seal")
    from oc_dev_artifacts import cleanup_program
    await cleanup_program(wf, core, handle, reply, dry_run=args.dry_run, read_node=read_node,
                          root_children=root_children, edit_note=edit_note,
                          quiescence=lambda: quiescence(parsed["rows"], f"[ap:{core}]"))
    if args.dry_run:
        return 0
    word = {"sealed": "Sealed", "resealed": "Sealed again", "finished": "Seal finished",
            "already_sealed": "Already sealed"}[result]
    where = " in 🔒 Seals of archived programs" if reply.data["placement"] == "dock" else ""
    return reply.done(result, f"{word} ({outcome}) · {handle}{where}")


def clear_star(reply: Reply, core: str) -> None:
    """Remove the program ★ after a confirmed seal; the removed entry comes back for Undo."""
    try:
        from oc_pins import SessionPins
        removed = SessionPins().remove_many([f"program:{core}"])
    except Exception as error:  # noqa: BLE001
        reply.warn(f"the ★ could not be cleared ({str(error)[:120]}); the seal stands")
        return
    if removed:
        key, entry = next(iter(removed.items()))
        reply.data["star"] = {"key": key, "entry": entry}
        reply.wrote("star")


async def seal_root_missing(wf, args, reply: Reply) -> int:
    """Manager only: a root in neither Workflowy nor any archive. The seal note goes into the seals Dock, composed
    from the Manager's word and the Library's History; R6 keeps the conversations untrimmed."""
    core = args.core
    outcome = args.outcome if args.outcome in ("completed", "stopped") else "stopped"
    sessions = 0
    try:
        import oc_history
        con = oc_history.open_archive(oc_history_settings.load().archive_path, readonly=True)
        try:
            sessions = con.execute("SELECT count(*) FROM sessions WHERE program_core=?", (core,)).fetchone()[0]
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        pass
    account = (read_text_source(args.account) if args.account else "") + (
        f"\n\nThe program's root is in neither Workflowy nor any archive file. This seal was composed from the "
        f"Manager's word and the Library's History ({sessions} archived conversation(s)); nothing else was read.")
    note = compose_seal(f"[ap:{core}]", args, [], account, outcome)
    if args.dry_run:
        reply.say(note + "\nDRY RUN — nothing written.")
        return await after_writes(wf, args, reply, core, None, outcome, {"kind": "unknown", "rows": []}, "sealed",
                                  registry=False)
    reply.data.update(outcome=outcome, root_archived=None)
    handle = await capture_dock(wf, reply, core, core, note)
    reply.data.update(seal=handle, placement="dock")
    return await after_writes(wf, args, reply, core, handle, outcome, {"kind": "unknown", "rows": []}, "sealed",
                              recheck=False, registry=False)


# ----------------------------------------------------------------------------- reopen


# @beacon[
#   id=oc_seal@run_reopen,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Unseal through the existing note transition and one ProgRecords.reopen in the engine store (the current seal flips to reopened, the original sealed_at preserved and the transition appended to history). After a quick program reopens, lift only a resume-released queue hold unless keep-hold; overlay errors never change the Unseal. Existing archive checks and dry-run behavior remain.,
# ]
async def run_reopen(args, reply: Reply) -> int:
    """Unseal the record; a reopened quick program releases its resume hold unless keep-hold."""
    core, program = args.core, f"[ap:{args.core}]"
    line = oc_seal_ledger.latest().get(core)
    async with connected() as wf:
        handle = (line or {}).get("seal")
        if not handle:
            root = await read_node(wf, program)
            if root["error"] == "transient":
                raise Refusal("transient", f"Workflowy didn't answer ({root['detail']}). Nothing written.")
            handle = oc_seal_status.parse_root(root["note"])["pointer"] if not root["error"] else None
        if not line or line.get("state") == "reopened":
            reply.data["seal"] = handle
            return reply.done("already_open", "Not sealed: nothing to unseal")
        if not handle:
            raise Refusal("unreadable", "The seal index names no seal note and the root has no pointer. Ask a "
                                        "Manager. Nothing written.")
        reply.data["seal"] = handle
        node = await read_node(wf, handle)
        if node["error"] == "transient":
            raise Refusal("transient", f"Workflowy didn't answer ({node['detail']}). Nothing written.")
        if node["error"]:
            raise Refusal("unreadable", f"🔒 seal record missing: {handle} can't be read. Ask a Manager. Nothing "
                                        "written.")
        if node["archived"]:
            raise Refusal("archived", "This seal was archived with the program and can't be changed. Star it to "
                                      "keep its conversations. Nothing written.")
        block = seal_block(node["note"]) or {}
        if block.get("state") not in ("sealed", "reopened"):
            raise Refusal("conflict", f"The seal note {handle} says state {block.get('state')!r}. Ask a Manager.")
        if args.dry_run:
            reply.say(f"DRY RUN — would unseal {handle}: "
                      + ("its note to state reopened with a transition, then " if block.get("state") == "sealed" else "")
                      + "a reopen index line; nothing written.")
            return 0
        actor, _origin, authority = actor_of(args)
        if block.get("state") == "sealed":
            old, new = transition_edit(node["note"], to="reopened", outcome=None, actor=actor, authority=authority,
                                       reason="Unseal" + (" from the Manager App." if args.via.startswith("app:") else "."))
            error = await edit_note(wf, handle, old, new)
            if error:
                cls = write_class(error)
                raise Refusal(cls, ("This seal was archived with the program and can't be changed. Nothing written."
                                    if cls == "archived" else f"The Unseal edit was refused ({error[:160]}). Nothing written."))
            reply.wrote("note_edit")
        try:
            from engine.prog import ProgRecords
            with Store.open() as store:
                ProgRecords(store).reopen(program, by="oc_seal", via=args.via)
            reply.wrote("index")
        except Exception as error:  # noqa: BLE001
            raise Refusal("transient", f"The seal note says reopened, but the seal record couldn't be written "
                                       f"({str(error)[:120]}). Press Unseal again to finish.")
        root = await read_node(wf, program)
        archived_root = root.get("archived")
        if not root.get("error") and oc_seal_status.parse_root(root["note"])["kind"] == "quick":
            from oc_allocator_queue import event
            await event(program, args, resume=True, fact="quick program reopened")
        tail = " Its record is archived, so it can't run again; it just won't trim." if archived_root else ""
        return reply.done("reopened", f"Unsealed · {handle}.{tail}")


# ----------------------------------------------------------------------------- the listing


UNSEALED_FINISHED_LIMIT = 20
UNSEALED_WORD_ORDER = (
    oc_seal_status.RUNNING,
    oc_seal_status.STOPPED_MIDWAY,
    oc_seal_status.HALTED,
    oc_seal_status.PAUSED,
    oc_seal_status.NO_RESULT,
    oc_seal_status.UNKNOWN,
    oc_seal_status.UNREADABLE,
    oc_seal_status.FINISHED,
)


def _clip_title(text: str, limit: int = 90) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: max(limit - 1, 1)].rstrip() + "…"


def _card_recency(card: dict | None) -> float:
    if not isinstance(card, dict):
        return 0.0
    result = card.get("result") if isinstance(card.get("result"), dict) else {}
    stamps = [v for v in (result.get("at"), card.get("resumed_at"), card.get("updated_at"),
                          card.get("from_workflowy_at")) if isinstance(v, (int, float))]
    return float(max(stamps)) if stamps else 0.0


def render_unsealed(data: dict, *, under=(), show_all: bool = False, cards: dict | None = None) -> str:
    """Format `oc.sh seal --unsealed` text: group counts, every non-finished program, and newest/live finished capped."""
    from oc_common import cap_list

    rows = data["programs"]
    cards = cards or {}
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["word"], []).append(row)
    ordered_words = list(UNSEALED_WORD_ORDER) + [w for w in groups if w not in UNSEALED_WORD_ORDER]
    counts = " · ".join(f"{word} {len(groups[word])}" for word in ordered_words if groups.get(word))
    head = f"Unsealed programs{' under ' + ', '.join(under) if under else ''}: {len(rows)}"
    if counts:
        head += f" ({counts})"
    out = [head]
    for word in ordered_words:
        group = groups.get(word)
        if not group:
            continue
        out.append(f"\n{word} ({len(group)})" + ("  ← ask Dan before export: archived, these can never resume"
                                                 if word != oc_seal_status.FINISHED else ""))
        if word == oc_seal_status.FINISHED and not show_all:
            ordered = sorted(group, key=lambda r: (
                not r.get("finish"), bool(r.get("archived")), -_card_recency(cards.get(r["core"])), r["core"]
            ))
            shown, tail = cap_list(ordered, UNSEALED_FINISHED_LIMIT, flag="--all", noun="finished")
        else:
            shown, tail = group, None
        for r in shown:
            title = r["title"] if show_all else _clip_title(r["title"], 90)
            marks = (" 🗄️" if r["archived"] else "") + (" · Finish" if r["finish"] else "")
            out.append(f"  {r['root']} · {title}{marks}")
        if tail:
            out.append(f"  {tail}")
    out.extend(data["warnings"])
    if 'changed_since' in data:
        out.append(f"\nChanged since: {data['changed_since'] if data['changed_since'] is not None else 'unavailable (full scan)'}")
    return "\n".join(out)


# @beacon[
#   id=oc-seal@run_unsealed,
#   slice_labels=opc-history,opc-programs,
#   kind=ast,
#   comment=The unsealed CLI scan: optional --changed-since and --root-cache let the child retain Workflowy root reads by each program's version while every status and local input is recomputed. Forward only supplied new flags, preserving the legacy listing JSON envelope and exit codes; default text prints group counts, every non-finished program and the newest/live 20 finished rows capped via oc_common.cap_list (--all shows every finished row). A failed scan keeps the existing ok false and programs null answer.,
# ]
async def run_unsealed(args, out=None) -> int:
    """The listing. A failure answers ok: false, programs: null and the reason in warnings (exit 1), never a crash:
    a consumer keeps its last answer rather than reading an empty list. Revision flags are additive: only their
    callers receive the next MARK, and the root file is owned here in the child, never transported through the pane."""
    try:
        async with connected() as wf:
            revision = {key: value for key in ('changed_since', 'root_cache')
                        if (value := getattr(args, key, None)) is not None}
            data = await oc_seal_status.unsealed(wf, args.under or (),
                                                 seals_dock=oc_history_settings.load().seals_dock, **revision)
            if args.seal_notes:
                data["seal_notes"] = await oc_seal_status.seal_notes(oc_seal_ledger.read(), wf)
    except Exception as error:  # noqa: BLE001
        if not isinstance(error, Refusal):
            traceback.print_exc(file=sys.stderr)
        reason = (error.message if isinstance(error, Refusal) else
                  f"The listing failed ({type(error).__name__}: {str(error)[:200]}). Nothing written.")
        print(f"❌ {reason}", file=sys.stderr)
        if args.json:
            print(json.dumps({"schema": 1, "action": "list", "ok": False, "as_of": time.time(), "programs": None,
                              "warnings": [reason]}, ensure_ascii=False), file=out or sys.stdout)
        return 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False), file=out or sys.stdout)
        return 0
    show_all = bool(getattr(args, "all", False))
    cards = {}
    if not show_all:
        finished_cores = [r["core"] for r in data["programs"] if r.get("word") == oc_seal_status.FINISHED]
        if finished_cores:
            try:
                from program_cards import ProgramCards
                cards = ProgramCards().all(finished_cores)
            except Exception:  # noqa: BLE001 — card recency is advisory ordering only
                cards = {}
    print(render_unsealed(data, under=args.under or (), show_all=show_all, cards=cards), file=out or sys.stdout)
    return 0


# ----------------------------------------------------------------------------- run


def check_args(args) -> None:
    """Usage rules of the contract; raises Refusal('usage')."""
    app = args.via.startswith("app:")
    if args.unsealed:
        return
    if not args.program:
        raise Refusal("usage", "give the program, e.g. \"[ap:Y3DWY2]\" or Y3DWY2")
    m = re.fullmatch(r"(?:\[ap:([A-Z0-9]{6})\]|([A-Z0-9]{6}))", args.program.strip())
    if not m:
        raise Refusal("usage", f"give the program ROOT handle, e.g. \"[ap:Y3DWY2]\" (got {args.program!r})")
    args.core = m.group(1) or m.group(2)
    if app and (args.root_missing or args.dry_run):
        raise Refusal("usage", "--root-missing and --dry-run are the Manager's, never the Manager App's")
    if args.dry_run and args.json:
        raise Refusal("usage", "--dry-run prints the seal for a reader; it has no JSON reply")
    if not app and not args.authority:
        raise Refusal("usage", "--authority is required with --via manager (the human's words and where said)")
    if args.reopen and args.root_missing:
        raise Refusal("usage", "--reopen and --root-missing don't combine")


def unexpected(error: Exception, reply: Reply) -> Refusal:
    """An error no step expected: transient while nothing is written, uncertain (exit 3) once a write has landed."""
    detail = f"{type(error).__name__}: {str(error)[:160]}"
    if reply.data["writes"]:
        return Refusal("uncertain", f"Stopped by an unexpected error after {', '.join(reply.data['writes'])} landed "
                                    f"({detail}). Press again to finish: the next press looks first.")
    return Refusal("transient", f"Stopped by an unexpected error before anything was written ({detail}). Nothing "
                                "written; press again.")


async def run(args: argparse.Namespace) -> int:
    """One seal, unseal or listing; the contract's reply and exit code. With --json exactly one JSON object reaches
    stdout, whatever happens: every other print goes to stderr, and an unexpected error is a refusal. A Conductor that
    no longer holds the program is refused before any write (exit 5); `--unsealed` stays a read."""
    out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
        if args.unsealed:
            return await run_unsealed(args, out)
        reply = Reply("reopen" if args.reopen else "seal", "", args.via, args.json, out)
        try:
            check_args(args)
            reply.data.update(core=args.core, program=f"[ap:{args.core}]")
            if not args.dry_run:
                from conductor_fence import require_conductor_hold
                require_conductor_hold(f"[ap:{args.core}]")   # a retired Conductor seals or reopens nothing
            args.nnn = ""
            if not args.via.startswith("app:"):
                raw_session, session_source = ((args.session, "--session") if args.session is not None
                                               else (_primary_manager_session(), CONFIG_SOURCE))
                if raw_session is not None:   # the seal's actor is permanent: a stale config number is synced first
                    try:
                        await verify_manager_session(str(raw_session), session_source)
                    except SystemExit as stop:  # the sub-session guard: re-run with --session
                        raise Refusal("usage", str(stop.code)) from None
                args.nnn = session_number(args)
            async with program_lock(args.core):
                return await (run_reopen(args, reply) if args.reopen else run_seal(args, reply))
        except Refusal as refusal:
            return reply.refuse(refusal)
        except Exception as error:  # noqa: BLE001 — never a traceback in place of the reply
            traceback.print_exc(file=sys.stderr)
            return reply.refuse(unexpected(error, reply))


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="seal, finish, seal again or unseal a program; list unsealed programs "
                                             "(the locked contract is in this script's docstring)")
    ap.add_argument("program", nargs="?", help="program ROOT handle, [ap:CORE] or CORE")
    ap.add_argument("--via", default="manager", choices=["manager", "app:phone", "app:desktop"])
    prose_flag(ap, "--authority", help="the human's words and where they were said (required with --via manager)")
    ap.add_argument("--outcome", choices=["completed", "stopped", "auto"],
                    help="completed (Manager default) · stopped · auto (app default)")
    ap.add_argument("--evidence", action="append", help="record handle(s) the seal cites (repeatable)")
    ap.add_argument("--account", help="UTF-8 file holding the sealing account; '-' = stdin")
    ap.add_argument("--session", help="Manager session number NNN (a sub-session passes NNN-x)")
    ap.add_argument("--board", help="Board note handle, e.g. [ap:QHUADA]: remove a full program's row")
    ap.add_argument("--clear-star", action="store_true", help="remove the program ★ after a confirmed seal")
    ap.add_argument("--no-archive", action="store_true", help="do not start the History archive child")
    ap.add_argument("--reopen", action="store_true", help="Unseal")
    ap.add_argument("--keep-hold", action="store_true", help="keep a quick program's allocator hold when reopening")
    ap.add_argument("--root-missing", action="store_true", help="Manager only: the root is in no store")
    ap.add_argument("--unsealed", action="store_true", help="list unsealed programs (read-only)")
    ap.add_argument("--all", action="store_true", help="with --unsealed: list every finished program without capping")
    ap.add_argument("--changed-since", metavar="MARK",
                    help="with --unsealed: reuse unchanged root reads since the previous answer's opaque MARK")
    ap.add_argument("--root-cache", metavar="PATH",
                    help="with --unsealed: the child's root-read file; no MARK or an unreadable file scans fully")
    ap.add_argument("--under", action="append", help="with --unsealed: roots beneath this handle (repeatable)")
    ap.add_argument("--seal-notes", action="store_true", help="with --unsealed: also check every sealed program's seal note")
    ap.add_argument("--json", action="store_true", help="one JSON object on stdout; the transcript on stderr")
    ap.add_argument("--dry-run", action="store_true", help="Manager only: print the seal, write nothing")
    return ap


def main() -> None:
    sys.exit(asyncio.run(run(parser().parse_args())))


if __name__ == "__main__":
    main()
