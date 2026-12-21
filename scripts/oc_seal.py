#!/usr/bin/env python3
"""oc_seal.py — single-door program seal, post-commit cohort executor, and stateless NEXUS transport (Unit 5 U5-P4 + CH-W).

Single seal act (`oc_seal.seal`): commits lifecycle='sealed', waiting returns, session closes (X6),
tenure ends, and bound X7 fillers inside one `Store.write(seal_write_modules())` transaction via
`engine.state.programs.seal`, then runs `oc_seal.finish` once for every door.

Stateless transport kept for Units 2, 4, 5, and 7: `SealClient`, `client`, `Reply`, `Refusal`,
`write_class`, `unexpected`, `read_note`, `edit_note`, `capture`, and `strip_board_row`.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
from datetime import datetime, timezone
import inspect
import json
import os
import re
import sys
import traceback
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from engine import identity
from engine.identity import IdentityRefused
from engine.room import Room
from engine.state import StateRefused, programs, seal_write_modules, sessions
from engine.store import Store, StoreError
from workflowy_invocation import WorkflowyErrorText, tool_error, tool_error_code
from workflowy_read import split_node_read

SEAL_NAME = "Program Seal"
ARCHIVED = "archived_node_read_only"
ACCOUNT_CODES = ("account_write_blocked", "rate_limited", "write_forbidden")

_BRACKETED_AP_RE = re.compile(r"^\[ap:([A-Z0-9]{3,16})\]$")
_FIRST_AP_RE = re.compile(r"\[ap:[A-Z0-9]+\]")

_SEAL_CLIENT_CLS: type | None = None


def _note_json(txt: Any) -> dict[str, Any] | None:
    if not isinstance(txt, str):
        return None
    try:
        parsed = json.loads(txt)
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_program(raw: Any) -> tuple[str, str]:
    if not isinstance(raw, str):
        raise Refusal("usage", f'give one bracketed program handle, e.g. "[ap:Y3DWY2]" (got {raw!r})')
    match = _BRACKETED_AP_RE.fullmatch(raw.strip())
    if match is None:
        raise Refusal("usage", f'give one bracketed program handle, e.g. "[ap:Y3DWY2]" (got {raw!r})')
    core = match.group(1)
    return f"[ap:{core}]", core


# ----------------------------------------------------------------------------- reply & refusal classes


class Refusal(Exception):
    """Typed refusal with class/code, plain message, and optional structured details."""

    def __init__(self, cls: str, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.cls = cls
        self.message = message
        self.details: dict[str, Any] = dict(details) if details is not None else {}


class Reply:
    """Structured JSON reply envelope plus human transcript (stderr when --json is set)."""

    def __init__(self, action: str, core: str, via: str, as_json: bool, out=None) -> None:
        self.data: dict[str, Any] = {
            "schema": 1,
            "action": action,
            "core": core,
            "program": f"[ap:{core}]" if core else "",
            "via": via,
            "ok": False,
            "result": "refused",
            "outcome": None,
            "seal": None,
            "placement": None,
            "root_archived": None,
            "writes": [],
            "warnings": [],
            "notes": [],
            "refusal": None,
            "star": None,
            "message": "",
        }
        self.as_json = as_json
        self.out = out or sys.stdout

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
        entry: dict[str, Any] = {"class": refusal.cls, "message": refusal.message}
        if refusal.details:
            entry["details"] = dict(refusal.details)
        self.data.update(ok=False, result="refused", refusal=entry, message=refusal.message)
        self.say(f"❌ REFUSED ({refusal.cls}) — {refusal.message}")
        return self.finish()

    def code(self) -> int:
        if self.data["ok"]:
            return 0
        if (self.data["refusal"] or {}).get("class") in ("usage", "invalid_argument"):
            return 2
        return 3 if self.data["writes"] else 1

    def finish(self) -> int:
        if self.as_json:
            print(json.dumps(self.data, ensure_ascii=False), file=self.out, flush=True)
        return self.code()


def write_class(error: Any, lost: bool = False) -> str:
    """Classify a NEXUS error strictly by its declared error code."""
    code = tool_error_code(error)
    if code == ARCHIVED:
        return "archived"
    if code in ACCOUNT_CODES:
        return "account"
    return "uncertain" if lost else "transient"


def _record_write(writes: list[str] | None, what: str) -> None:
    if writes is not None and what not in writes:
        writes.append(what)


def unexpected(error: Exception, reply: Reply) -> Refusal:
    """Turn an unexpected error into a refusal naming landed writes and stating outcome is not known."""
    detail = f"{type(error).__name__}: {str(error)[:160]}"
    if reply.data["writes"]:
        return Refusal(
            "uncertain",
            f"Stopped by an unexpected error after {', '.join(reply.data['writes'])} landed ({detail}); "
            "outcome is not known.",
        )
    return Refusal(
        "transient",
        f"Stopped by an unexpected error before anything was written ({detail}). Nothing written.",
    )


# ----------------------------------------------------------------------------- stateless NEXUS transport


# @beacon[
#   id=oc_seal@_seal_client_class,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Lazy PEP 562 builder for SealClient(WorkflowyHTTP) on a fresh HTTP connection per request with zero resends; preserves the public SealClient export without importing oc_common at module load.,
# ]
def _seal_client_class() -> type:
    from oc_common import WorkflowyHTTP

    class SealClient(WorkflowyHTTP):
        """WorkflowyHTTP on a fresh connection for every request; nothing is ever re-sent."""

        def _post(self, body):
            self._http.close()
            return super()._post(body)

        async def __aexit__(self, *exc):
            if self._pending:
                await asyncio.gather(*self._pending, return_exceptions=True)
            self._http.close()
            await super().__aexit__(*exc)

    return SealClient


def __getattr__(name: str) -> Any:
    global _SEAL_CLIENT_CLS
    if name == "SealClient":
        if _SEAL_CLIENT_CLS is None:
            _SEAL_CLIENT_CLS = _seal_client_class()
        return _SEAL_CLIENT_CLS
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def client():
    """Return a fresh SealClient instance; never retries a write."""
    cls = __getattr__("SealClient")
    return cls()


def unframe_note_read(text: str) -> str:
    """Drop at most one leading presentation newline kept by split_node_read / Workflowy.read_note."""
    return text[1:] if text.startswith("\n") else text


# @beacon[
#   id=oc_seal@read_note,
#   slice_labels=opc-basic,opc-cards-reports,
#   kind=ast,
#   comment=Stateless single node.read returning exact note bytes for content-preserving writes (board row, report head, human line), dropping at most one leading presentation newline via unframe_note_read; raises Refusal by declared NEXUS code or Refusal('uncertain') on lost/unreadable reply with zero swallows.,
# ]
async def read_note(wf: Any, handle: str) -> str:
    """Read one node's exact note text via node.read; raises Refusal by declared code or uncertain."""
    try:
        txt = await wf.call("node", "read", {"node_handle": handle, "with_line_numbers": False})
    except Exception as error:  # noqa: BLE001
        raise Refusal(
            "uncertain",
            f"Workflowy's reply to reading {handle} was lost ({str(error)[:160]}); outcome is not known.",
        ) from None
    if not isinstance(txt, str):
        raise Refusal(
            "uncertain",
            f"Workflowy's reply to reading {handle} was unreadable; outcome is not known.",
        )
    j = _note_json(txt)
    if j is not None and (tool_error(j) or j.get("success") is False):
        err = tool_error(j)
        code = tool_error_code(j) or "operation_failed"
        msg = err.get("message") if isinstance(err, dict) and err.get("message") else json.dumps(err or j.get("error"), ensure_ascii=False)[:240]
        raise Refusal(code, f"node.read refused for {handle} ({code}): {msg}")
    _archived, _name, note = split_node_read(txt)
    return unframe_note_read(note)


# @beacon[
#   id=oc_seal@edit_note,
#   slice_labels=opc-basic,opc-cards-reports,
#   kind=ast,
#   comment=Stateless 4-argument NEXUS node.edit search/replace (diff=none): returns '' on matched edit, 'search_missed' from edit_results when unmatched, declared error text on refusal, and raises Refusal('uncertain') saying outcome is not known on lost or unreadable reply.,
# ]
async def edit_note(wf: Any, handle: str, search: str, replace: str) -> str:
    """Apply one search/replace note edit (diff='none') -> '' | 'search_missed' | error text; lost raises uncertain."""
    try:
        reply = await wf.call(
            "node",
            "edit",
            {
                "node_handle": handle,
                "note_search": search,
                "note_replace": replace,
                "diff": "none",
            },
        )
    except Exception as error:  # noqa: BLE001
        raise Refusal(
            write_class(error, lost=True),
            f"Workflowy's reply to editing {handle} was lost ({str(error)[:160]}); outcome is not known.",
        ) from None
    j = _note_json(reply)
    if j is None:
        raise Refusal(
            "uncertain",
            f"Workflowy's reply to editing {handle} could not be read; outcome is not known.",
        )
    err = tool_error(j)
    if err or j.get("success") is False:
        code = tool_error_code(j)
        if code and isinstance(err, dict) and err.get("message"):
            text = f"{code}: {err['message']}"
        else:
            text = json.dumps(err or j.get("error"), ensure_ascii=False)
        return WorkflowyErrorText(text[:300], error=err or None)
    if j.get("success") is not True:
        raise Refusal(
            "uncertain",
            f"Workflowy's reply to editing {handle} did not confirm success; outcome is not known.",
        )
    edits = j.get("edit_results")
    if isinstance(edits, list):
        if not edits or any(not isinstance(item, dict) or item.get("matched") is not True for item in edits):
            return "search_missed"
    elif j.get("edits_applied") == 0 or j.get("no_op") is True:
        return "search_missed"
    return ""


# @beacon[
#   id=oc_seal@capture,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Stateless anchor.point.capture wrapper: reads the minted AP handle strictly from detail.ap_id, refuses capture_unacknowledged when absent, and raises Refusal('uncertain') stating outcome is not known on lost reply.,
# ]
async def capture(wf: Any, parent: str, name: str, note: str) -> tuple[str, str]:
    """Capture one child note under parent -> (handle, error); missing detail.ap_id refuses capture_unacknowledged."""
    try:
        reply = await wf.call(
            "anchor",
            "point.capture",
            {
                "parent_handle": parent,
                "name": name,
                "content": note,
                "ap_id": "auto",
            },
        )
    except Exception as error:  # noqa: BLE001
        raise Refusal(
            write_class(error, lost=True),
            f"Workflowy's reply to capture under {parent} was lost ({str(error)[:160]}); outcome is not known.",
        ) from None
    j = _note_json(reply)
    if j is None:
        raise Refusal(
            "uncertain",
            f"Workflowy's reply to capture under {parent} could not be read; outcome is not known.",
        )
    err = tool_error(j)
    if err or j.get("success") is False:
        text = json.dumps(err or j.get("error"), ensure_ascii=False)[:300]
        return "", WorkflowyErrorText(text, error=err or None)
    detail = j.get("detail")
    ap_id = detail.get("ap_id") if isinstance(detail, dict) else None
    if j.get("success") is not True or not isinstance(ap_id, str) or _BRACKETED_AP_RE.fullmatch(ap_id) is None:
        raise Refusal(
            "capture_unacknowledged",
            f"capture under {parent} returned no acknowledged detail.ap_id: {str(reply)[:200]}",
        )
    return ap_id, ""


# @beacon[
#   id=oc_seal@strip_board_row,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Remove one sealed program's Board row via read_note plus 4-arg edit_note: matches '- ' lines whose first AP handle equals [ap:CORE], refuses multi-match ambiguity with zero writes, and handles middle, last, and sole lines cleanly.,
# ]
async def strip_board_row(wf: Any, board: str, core: str) -> str:
    """Remove the unique '- ... [ap:CORE] ...' row from board via read_note + edit_note."""
    note = await read_note(wf, board)
    target = f"[ap:{core}]"
    lines = note.split("\n")
    hits: list[tuple[int, str]] = []
    for idx, ln in enumerate(lines):
        if ln.lstrip().startswith("- "):
            first = _FIRST_AP_RE.search(ln)
            if first is not None and first.group(0) == target:
                hits.append((idx, ln))
    if not hits:
        return f"no row for {target} on {board} (nothing removed)"
    if len(hits) > 1:
        raise Refusal(
            "conflict",
            f"{board}: {len(hits)} rows start with {target}; remove by hand, do not guess",
        )
    idx, row = hits[0]
    if len(lines) == 1:
        search = row
    elif idx == len(lines) - 1:
        search = "\n" + row
    else:
        search = row + "\n"
    error = await edit_note(wf, board, search, "")
    if error:
        raise Refusal(write_class(error), f"{board}: row removal failed: {error}")
    return f"row removed from {board}: {row[:110]}"


# ----------------------------------------------------------------------------- I-8 engine stop helper


# @beacon[
#   id=oc-seal@stop_session_engine,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Consume a committed member's original Core receipt through the shared actuator. Immediate effects settle passing writes; exact self-close returns deferred or OpenCode no abort without waiting for its own final turn. No latest-receipt lookup or new stop decision is made.,
# ]
def stop_session_engine(
    store: Any,
    session_id: str,
    generation: int | None,
    *,
    engine_stop: Callable[[str, int | None], Any] | None = None,
    room: Any = None,
    stop_receipt: Mapping[str, Any] | None = None,
) -> None:
    """Carry the admitted member's receipt to its one post-commit consumer."""
    deferred = stop_receipt is not None and stop_receipt["finish_mode"] == "after_turn"
    if store is not None and not deferred:
        sessions.wait_for_no_passing(store, session=session_id)
    if engine_stop is not None and not deferred:
        engine_stop(session_id, generation)
        return
    active_room = room if room is not None else Room.over(store)
    ans = active_room.session(session_id, live=False)
    if not ans.get("ok"):
        raise RuntimeError(
            f"cannot read engine for closed session {session_id}: {ans.get('code')}: {ans.get('message')}"
        )
    import oc_seat

    oc_seat._stop_session_engine(
        ans["data"]["engine"], session_id, generation, store=store,
        stop_receipt=stop_receipt, entry_point="oc_seal.stop_session_engine",
    )


# @beacon[
#   id=oc-seal@stop_cohort,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Consume each closed cohort pair with its original stop receipt, other members before the own member. The own after_turn receipt is registered without synchronous self-signal; there is no subscriber registry, native prompt shadow or second stop authority.,
# ]
def stop_cohort(
    store: Any,
    pairs: Sequence[tuple[str, int | None]],
    *,
    caller: str,
    engine_stop: Callable[[str, int | None], Any] | None = None,
    room: Any = None,
    stop_receipts: Sequence[Mapping[str, Any]] = (),
) -> None:
    """Consume receipt-bearing Core pairs; explicit native-only test seams retain pair callbacks."""
    receipts = {row["session_id"]: row for row in stop_receipts}
    others = [(sid, gen) for sid, gen in pairs if sid != caller]
    own = [(sid, gen) for sid, gen in pairs if sid == caller]
    for sid, gen in others:
        stop_session_engine(
            store, sid, gen, engine_stop=engine_stop, room=room, stop_receipt=receipts.get(sid),
        )
    for sid, gen in own:
        stop_session_engine(
            store, sid, gen, engine_stop=engine_stop, room=room, stop_receipt=receipts.get(sid),
        )


# ----------------------------------------------------------------------------- seal account composition


def _iso_utc(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(float(value), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "not recorded"


# @beacon[
#   id=oc_seal@compose_seal,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Compose one-way seal account Markdown strictly from SealAnswer, Room.program(P) (stance, sealed_at, sealed_by), Room.seat(role:primary) seat_number, Room.dev_artifacts(program=P), and caller prose; zero Workflowy reads or removals.,
# ]
def compose_seal(
    program: str,
    answer: Mapping[str, Any],
    *,
    program_row: Mapping[str, Any] | None = None,
    manager_seat_number: Any = None,
    dev_roots: Sequence[Any] | None = None,
    door: str | None = None,
    authority: str | None = None,
    evidence: Sequence[str] | None = None,
    account: str | None = None,
) -> str:
    """Compose one-way seal account prose from committed SealAnswer and Room facts."""
    row = program_row or {}
    title = row.get("title") or program
    stance = row.get("stance") or "not recorded"
    sealed_at = _iso_utc(row.get("sealed_at"))
    sealed_by = row.get("sealed_by") or "not recorded"
    returned = answer["returned"]
    closed = answer["closed"]
    tenures_ended = answer["tenures_ended"]

    lines = [
        f"# {SEAL_NAME} · {title} ({program})",
        "",
        f"- **Program:** {program}",
        f"- **Outcome (stance):** `{stance}`",
        f"- **Sealed at:** {sealed_at}",
        f"- **Sealed by:** `{sealed_by}`",
    ]
    if door:
        lines.append(f"- **Door:** `{door}`")
    if manager_seat_number is not None:
        lines.append(f"- **Primary seat:** `-{manager_seat_number}`")
    if authority:
        lines.append(f"- **Authority:** {authority}")
    if evidence:
        lines.append(f"- **Evidence:** {', '.join(str(e) for e in evidence)}")

    lines.extend(
        [
            "",
            "## Seal cohort",
            f"- **Returned waiting messages ({len(returned)}):** "
            + (", ".join(str(m) for m in returned) if returned else "none"),
            f"- **Closed sessions ({len(closed)}):** "
            + (", ".join(f"{sid} (gen {gen})" for sid, gen in closed) if closed else "none"),
            f"- **Tenures ended ({len(tenures_ended)}):** "
            + (", ".join(str(seat) for seat in tenures_ended) if tenures_ended else "none"),
            "",
            "## Development artifacts (listed only; not removed by seal)",
        ]
    )
    if dev_roots is None:
        lines.append("- *(unreadable)*")
    elif not dev_roots:
        lines.append("- none")
    else:
        for item in dev_roots:
            if isinstance(item, Mapping):
                path = item.get("path") or item.get("root") or str(item)
                need = item.get("need") or ""
                lines.append(f"- `{path}`" + (f" · {need}" if need else ""))
            else:
                lines.append(f"- `{item}`")

    if account:
        lines.extend(["", "## Sealing account", "", account.strip()])
    return "\n".join(lines)


# ----------------------------------------------------------------------------- single finish executor & single seal act


# @beacon[
#   id=oc_seal@finish,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=The one post-commit seal consumer carries each original Core stop receipt, keeps immediate stop failures as warnings without skipping account, board or star writes, then registers the own deferred/no-abort effect. No native completion wait, receipt replay or second stop decision is added; the committed seal stands.,
# ]
async def finish(
    answer: Mapping[str, Any],
    *,
    program: str,
    caller: str,
    wf: Any = None,
    store: Any = None,
    room: Any = None,
    door: str | None = None,
    authority: str | None = None,
    evidence: Sequence[str] | None = None,
    account: str | None = None,
    clear_star: bool = False,
    board: str | None = None,
    engine_stop: Callable[[str, int | None], Any] | None = None,
    mark_store: Any = None,
    out_meta: dict[str, Any] | None = None,
    landed_writes: list[str] | None = None,
) -> list[str]:
    """Finish the fresh seal once, preserving writes and original receipts without self-signal."""
    prog_id, core = _parse_program(program)
    closed_pairs = list(answer["closed"])
    stop_receipts = {row["session_id"]: row for row in answer.get("stop_receipts", ())}
    others = [(sid, gen) for sid, gen in closed_pairs if sid != caller]
    own = [(sid, gen) for sid, gen in closed_pairs if sid == caller]
    warnings: list[str] = []

    def _stop_pair(sid: str, gen: int | None) -> None:
        try:
            stop_session_engine(
                store, sid, gen, engine_stop=engine_stop, room=room, stop_receipt=stop_receipts.get(sid),
            )
        except Exception as err:  # noqa: BLE001 — every failed stop receipt must leave the committed seal's writes reachable
            warnings.append(
                f"engine stop failed for {sid}: status={getattr(err, 'status', None)!r}, "
                f"code={getattr(err, 'code', None)!r}, pids={getattr(err, 'pids', None)!r}, "
                f"detail={getattr(err, 'detail', str(err))!r}; committed seal stands"
            )

    # Step (1): I-8 engine stop for every closed cohort member except caller.
    for sid, gen in others:
        _stop_pair(sid, gen)

    # Step (2): one-way writes; operational failures become named warnings and never roll back the seal.
    active_room = room if room is not None else (Room.over(store) if store is not None else None)

    async def _run_workflowy_writes(active_wf: Any) -> None:
        # (a) Seal account: composed from SealAnswer + Room.program + Room.seat + Room.dev_artifacts, captured once.
        try:
            program_row: Mapping[str, Any] | None = None
            manager_seat_number: Any = None
            dev_roots: Sequence[Any] | None = []
            if active_room is not None:
                prog_res = active_room.program(prog_id, live=False)
                if prog_res.get("ok"):
                    program_row = prog_res["data"]
                else:
                    warnings.append(
                        f"seal account Room.program({prog_id}) failed: {prog_res.get('code')}: {prog_res.get('message')}"
                    )
                seat_res = active_room.seat("role:primary")
                if seat_res.get("ok") and seat_res["data"].get("status") == "held":
                    manager_seat_number = seat_res["data"].get("seat_number")
                dev_res = active_room.dev_artifacts(program=prog_id)
                if dev_res.get("ok"):
                    dev_roots = dev_res["items"]
                else:
                    dev_roots = None
                    warnings.append(
                        f"seal account Room.dev_artifacts({prog_id}) failed: {dev_res.get('code')}: {dev_res.get('message')}"
                    )
            note = compose_seal(
                prog_id,
                answer,
                program_row=program_row,
                manager_seat_number=manager_seat_number,
                dev_roots=dev_roots,
                door=door,
                authority=authority,
                evidence=evidence,
                account=account,
            )
            title = (program_row or {}).get("title") or prog_id
            handle, cap_err = await capture(active_wf, prog_id, f"{SEAL_NAME} · {title} ({prog_id})", note)
            if cap_err:
                warnings.append(f"seal account capture refused ({cap_err}); committed seal stands")
            else:
                _record_write(landed_writes, "capture")
                if out_meta is not None:
                    out_meta["seal_ap"] = handle
        except (Refusal, OSError, RuntimeError, StoreError) as err:
            warnings.append(f"seal account capture failed ({type(err).__name__}: {err}); committed seal stands")

        # (b) Optional Board row removal via read_note + 4-arg edit_note.
        if board:
            try:
                note_msg = await strip_board_row(active_wf, board, core)
                if note_msg.startswith("row removed"):
                    _record_write(landed_writes, "board")
                if out_meta is not None:
                    out_meta["board_note"] = note_msg
            except (Refusal, OSError, RuntimeError) as err:
                warnings.append(f"board {board}: {err}; committed seal stands")

    if wf is not None:
        await _run_workflowy_writes(wf)
    else:
        try:
            async with client() as live_wf:
                await _run_workflowy_writes(live_wf)
        except (Refusal, OSError, RuntimeError) as err:
            warnings.append(f"Workflowy client failed ({type(err).__name__}: {err}); committed seal stands")

    # (c) Optional ★ clear via Unit 8 MarkStore (never SessionPins).
    if clear_star:
        try:
            if mark_store is not None:
                ms = mark_store
            else:
                from engine.mark.store import MarkStore

                ms = MarkStore(store)
            removed = ms.clear_mark(f"program:{prog_id}", "star")
            if removed is not None:
                _record_write(landed_writes, "star")
                if out_meta is not None:
                    out_meta["star"] = {
                        "subject": removed.subject,
                        "kind": removed.kind,
                        "value": removed.value,
                        "meta": dict(removed.meta),
                        "version": removed.version,
                    }
        except (StoreError, ValueError, RuntimeError, OSError) as err:
            warnings.append(f"clear_star {prog_id}: {type(err).__name__}: {err}; committed seal stands")

    # Step (3): caller's own engine stop LAST (ends caller's own turn when caller is in the cohort).
    for sid, gen in own:
        _stop_pair(sid, gen)

    return warnings


# @beacon[
#   id=oc_seal@seal,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=One seal door for CLI, App and Room: preview only the selected program's running/stopped Room members before projection; commit Core seal and its existing F5 retirement/act stops, then record landed writes before engine stops and account. Already-sealed readback stays on its stopped member pages.,
# ]
async def seal(
    *,
    program: str,
    caller: str | None = None,
    door: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
    authority: str | None = None,
    evidence: Sequence[str] | None = None,
    account: str | None = None,
    clear_star: bool = False,
    board: str | None = None,
    dry_run: bool = False,
    store: Any = None,
    db_path: str | os.PathLike[str] | None = None,
    room: Any = None,
    wf: Any = None,
    engine_stop: Callable[[str, int | None], Any] | None = None,
    mark_store: Any = None,
    landed_writes: list[str] | None = None,
) -> dict[str, Any]:
    """Preview one program's selected Room members or execute its unchanged Core seal and finish acts."""
    prog_id, _core = _parse_program(program)

    owned = store is None
    try:
        active_store = (Store.reader(db_path) if dry_run else Store.open(db_path)) if owned else store
    except StoreError as err:
        raise Refusal("store_error", f"engine store unreadable: {err}") from None

    try:
        active_room = room if room is not None else Room.over(active_store)

        if dry_run:
            prog_res = active_room.program(prog_id, live=False)
            if not prog_res.get("ok"):
                raise Refusal(
                    str(prog_res.get("code") or "unknown_coverage"),
                    str(prog_res.get("message") or f"Room.program refused for {prog_id}"),
                )
            open_res = active_room.running_sessions(program=prog_id, live=False)
            if not open_res.get("ok"):
                raise Refusal(
                    str(open_res.get("code") or "unknown_coverage"),
                    str(open_res.get("message") or f"Room.running_sessions refused for {prog_id}"),
                )
            stopped_members: list[dict[str, Any]] = []
            cursor = None
            while True:
                page = active_room.stopped_sessions(program=prog_id, limit=200, cursor=cursor, live=False)
                if not page.get("ok"):
                    raise Refusal(
                        str(page.get("code") or "unknown_coverage"),
                        str(page.get("message") or "Room.stopped_sessions refused"),
                    )
                stopped_members.extend(page["items"])
                if not page["has_more"]:
                    break
                if not page["next_cursor"] or page["next_cursor"] == cursor:
                    raise Refusal("unknown_coverage", "Room.stopped_sessions signalled has_more without an advancing cursor")
                cursor = page["next_cursor"]
            return {
                "dry_run": True,
                "program": prog_id,
                "program_state": prog_res["data"],
                "running_sessions": open_res["items"],
                "stopped_sessions": stopped_members,
            }

        resolved_caller = caller
        if not attested_actor and resolved_caller is None:
            try:
                resolved_caller = identity.session_identity(env)
            except IdentityRefused as err:
                raise Refusal(err.code, err.message) from None

        try:
            with active_store.write(seal_write_modules()) as tx:
                answer = programs.seal(
                    tx,
                    id=prog_id,
                    caller=None if attested_actor else resolved_caller,
                    door=door,
                    env=env,
                    attested_actor=attested_actor,
                )
        except StateRefused as err:
            raise Refusal(err.code, err.message) from None
        except StoreError as err:
            raise Refusal("store_error", f"engine store write failed: {err}") from None

        # Locked packet-u5e SealAnswer shape (CQ-U5-1): no presence check, no default, no shim.
        sealed = answer["sealed"]
        already_sealed = answer["already_sealed"]
        returned = answer["returned"]
        closed = answer["closed"]
        tenures_ended = answer["tenures_ended"]

        if already_sealed:
            not_gone, cursor = [], None
            while True:
                sess_res = active_room.sessions(program=prog_id, live_state="stopped", cursor=cursor)
                if not sess_res.get("ok"):
                    raise Refusal(
                        str(sess_res.get("code") or "unknown_coverage"),
                        str(sess_res.get("message") or f"Room.sessions refused for {prog_id}"),
                    )
                not_gone.extend(row for row in sess_res["items"] if row["process"] != "gone")
                if not sess_res["has_more"]:
                    break
                cursor = sess_res["next_cursor"]
            raise Refusal(
                "already_sealed",
                f"{prog_id} is already sealed ({len(not_gone)} stopped session(s) not gone)",
                details={"program": prog_id, "stopped_sessions_not_gone": not_gone},
            )

        _record_write(landed_writes, "programs.seal")

        actor = resolved_caller
        if actor is None:
            prog_after = active_room.program(prog_id, live=False)
            actor = prog_after["data"]["sealed_by"] if prog_after.get("ok") else ""

        meta: dict[str, Any] = {}
        warnings = await finish(
            answer,
            program=prog_id,
            caller=str(actor),
            wf=wf,
            store=active_store,
            room=active_room,
            door=door,
            authority=authority,
            evidence=evidence,
            account=account,
            clear_star=clear_star,
            board=board,
            engine_stop=engine_stop,
            mark_store=mark_store,
            out_meta=meta,
            landed_writes=landed_writes,
        )
        return {
            "program": prog_id,
            "sealed": sealed,
            "already_sealed": already_sealed,
            "returned": returned,
            "closed": closed,
            "tenures_ended": tenures_ended,
            "seal_ap": meta.get("seal_ap"),
            "star": meta.get("star"),
            "board_note": meta.get("board_note"),
            "warnings": warnings,
        }
    finally:
        if owned:
            active_store.close()


# ----------------------------------------------------------------------------- CLI


def parser() -> argparse.ArgumentParser:
    from oc_common import prose_flag

    ap = argparse.ArgumentParser(
        prog="oc.sh seal",
        description="Seal a program through engine.sqlite3 and run the post-commit cohort stop and one-way account.",
    )
    ap.add_argument("program", help='bracketed program handle, e.g. "[ap:Y3DWY2]"')
    prose_flag(ap, "--authority", help="display prose for the seal account: the human's words and where said")
    ap.add_argument("--evidence", action="append", help="record handle(s) cited in the seal account (repeatable)")
    ap.add_argument("--account", help="UTF-8 file holding the sealing account prose; '-' = stdin")
    ap.add_argument("--clear-star", action="store_true", help="remove the program ★ via engine.mark after commit")
    ap.add_argument("--board", help="Board note handle whose matching program row is removed via edit_note")
    ap.add_argument("--db", help="explicit engine store path")
    ap.add_argument("--json", action="store_true", help="one JSON object on stdout; transcript on stderr")
    ap.add_argument("--dry-run", action="store_true", help="read the program and its running and stopped members; write nothing")
    return ap


# @beacon[
#   id=oc_seal@run,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=CLI seal runner validates the program handle, reads optional account prose, delegates to the single seal owner and presents running and stopped preview counts or the committed result honestly.,
# ]
async def run(
    args: argparse.Namespace,
    *,
    store: Any = None,
    db_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, Any] | None = None,
    room: Any = None,
    wf: Any = None,
    engine_stop: Callable[[str, int | None], Any] | None = None,
    mark_store: Any = None,
    out=None,
) -> int:
    """Run one CLI seal invocation and return exit code."""
    dest = sys.stdout if out is None else out
    with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
        reply = Reply("seal", "", "", bool(args.json), dest)
        try:
            prog_id, core = _parse_program(getattr(args, "program", None))
            reply.data.update(core=core, program=prog_id)
            account_text: str | None = None
            if getattr(args, "account", None):
                from oc_common import read_text_source

                account_text = read_text_source(args.account)
            res = await seal(
                program=prog_id,
                env=env,
                authority=getattr(args, "authority", None),
                evidence=getattr(args, "evidence", None),
                account=account_text,
                clear_star=bool(getattr(args, "clear_star", False)),
                board=getattr(args, "board", None),
                dry_run=bool(getattr(args, "dry_run", False)),
                store=store,
                db_path=db_path if db_path is not None else getattr(args, "db", None),
                room=room,
                wf=wf,
                engine_stop=engine_stop,
                mark_store=mark_store,
                landed_writes=reply.data["writes"],
            )
            if res.get("dry_run"):
                reply.data["dry_run"] = res
                return reply.done(
                    "dry_run",
                    f"DRY RUN · {prog_id} · {len(res['running_sessions'])} running session(s) and "
                    f"{len(res['stopped_sessions'])} stopped session(s); nothing written.",
                )
            _record_write(reply.data["writes"], "programs.seal")
            if res.get("seal_ap"):
                reply.data["seal"] = res["seal_ap"]
                _record_write(reply.data["writes"], "capture")
            if res.get("board_note"):
                reply.note(res["board_note"])
                if str(res["board_note"]).startswith("row removed"):
                    _record_write(reply.data["writes"], "board")
            if res.get("star") is not None:
                reply.data["star"] = res["star"]
                _record_write(reply.data["writes"], "star")
            for warn in res.get("warnings") or ():
                reply.warn(warn)
            reply.data["seal_answer"] = {
                "sealed": res["sealed"],
                "already_sealed": res["already_sealed"],
                "returned": res["returned"],
                "closed": res["closed"],
                "tenures_ended": res["tenures_ended"],
            }
            return reply.done("sealed", f"Sealed {prog_id} · {len(res['closed'])} closed · {len(res['returned'])} returned")
        except Refusal as refusal:
            return reply.refuse(refusal)
        except Exception as error:  # noqa: BLE001
            if isinstance(error, (AttributeError, KeyError, TypeError, ModuleNotFoundError)):
                raise
            traceback.print_exc(file=sys.stderr)
            return reply.refuse(unexpected(error, reply))


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(run(parser().parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
