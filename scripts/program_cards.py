"""One card writer and Room-only card projections; Workflowy is a one-way mirror."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import re
import sys
import textwrap
import time
from zoneinfo import ZoneInfo

from actors_vocab import format_owed_prefix, normalize_owed_owners
from engine import identity
from engine.prog.cards import CardsStore, OWED_ACTION_KINDS, OWED_STATES, OWED_URGENCIES, program_handle
from engine.room import Room
from engine.state import StateRefused, sessions
from engine.store import Store
import oc_seal

_UNSET = object()
_ALL_ROWS = 2**63 - 1
SCHEMA_VERSION = 2
CARD_TAG = "prog-card"
FOOTER = "Kept by oc.sh card · rendered one way from Room."
PARTS = ("purpose", "progress", "result", "seal_request", "reports", "owed")
TITLES = dict(purpose="Purpose", progress="Progress", result="Result", seal_request="Seal", reports="Reports", owed="Owed")
SEAL_REQUESTED = "requested"
WARN_CHARS, MAX_CHARS = 700, 1400
DONE_SUMMARY_CHARS, REPORT_LINES, NO_REPORT_CHARS = 240, 10, 200
DONE_NEEDS_REPORT = True
EASTERN = ZoneInfo("America/New_York")


def core_of(handle):
    return program_handle(handle)[4:-1]


def _stamp(at):
    return "time not recorded" if at is None else datetime.fromtimestamp(at, EASTERN).strftime("%Y-%m-%d %H:%M")


def _warn(message):
    print(f"⚠️ {message}", file=sys.stderr)


def _text(value, part, warn):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{part} needs non-empty text")
    value = value.strip()
    if len(value) > MAX_CHARS:
        raise ValueError(f"{part} is {len(value)} characters; maximum {MAX_CHARS}")
    if len(value) > WARN_CHARS:
        warn(f"{part} is {len(value)} characters (aim for {WARN_CHARS} or fewer)")
    return value


def _progress_text(value, warn):
    return _text(" ".join(value.split()), "Progress", warn)


def _clears(value):
    return isinstance(value, str) and value.strip().lower() == "none"


def _seal_why(value, warn):
    return _text(" ".join(value.split()), "Seal request", warn)


def _done_progress(text):
    text = " ".join(text.split())
    end = re.search(r'[.!?]["\'’”)\]]*(?=\s|$)', text)
    if end:
        text = text[:end.end()]
    summary = textwrap.shorten(text, width=DONE_SUMMARY_CHARS, placeholder="…",
                               break_long_words=False, break_on_hyphens=False)
    return "100% · done" + (f" — {summary}" if summary else "")


def structured_owed(value, *, warn=_warn):
    """Validate only caller-authored items; omission and an explicit empty list differ."""
    if _clears(value):
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("Owed needs structured records, or none")
    items, seen = [], set()
    for raw in value:
        item = deepcopy(raw)
        for key in ("owed_id", "text"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise ValueError(f"Owed {key} needs non-empty text")
        if item["owed_id"] in seen:
            raise ValueError(f"duplicate Owed id: {item['owed_id']}")
        seen.add(item["owed_id"])
        item["owners"] = list(normalize_owed_owners(item["owners"]))
        for key, allowed in (("action_kind", OWED_ACTION_KINDS), ("state", OWED_STATES), ("urgency", OWED_URGENCIES)):
            if item[key] not in allowed:
                raise ValueError(f"Owed {key} must be one of {', '.join(allowed)}")
        items.append(item)
    _text("\n".join(owed_line(i) for i in items) or "none", "Owed", warn)
    return items


def owed_line(item):
    return f"{format_owed_prefix(item['owners'])}: {item['text']}"


def dan_owed(owed):
    items = owed["items"] if isinstance(owed, dict) else owed
    return [i for i in items or () if i["state"] == "open" and "dan" in i["owners"]]


def _room_envelope(answer):
    if not isinstance(answer, Mapping):
        raise ValueError(f"malformed Room answer envelope: expected mapping, got {type(answer).__name__}")
    ok = answer.get("ok")
    if not isinstance(ok, bool):
        raise ValueError(f"malformed Room answer envelope: ok must be bool, got {ok!r}")
    if ok:
        if answer.get("error") is not None:
            raise ValueError(f"malformed Room success envelope carries error: {answer.get('error')!r}")
        return True, None, None
    err = answer.get("error")
    if "code" in answer:
        code = answer["code"]
    elif isinstance(err, Mapping):
        code = err.get("code")
    else:
        code = None
    if not isinstance(code, str) or not code.strip():
        raise ValueError(f"malformed Room error envelope: missing string code in {answer!r}")
    if "message" in answer:
        message = answer["message"]
    elif isinstance(err, Mapping):
        message = err.get("message")
    else:
        message = None
    if message is None:
        message = ""
    elif not isinstance(message, str):
        raise ValueError(f"malformed Room error envelope: message must be string, got {type(message).__name__}")
    return False, code, message


def room_data(answer, *, missing=False):
    ok, code, message = _room_envelope(answer)
    if ok:
        data = answer.get("data")
        if not isinstance(data, Mapping):
            raise ValueError(f"malformed Room data envelope: expected mapping data, got {type(data).__name__}")
        return data
    if missing and code == "not_found":
        return None
    raise StateRefused(code, message)


def room_items(answer):
    ok, code, message = _room_envelope(answer)
    if not ok:
        raise StateRefused(code, message)
    items = answer.get("items")
    if not isinstance(items, list):
        raise ValueError(f"malformed Room items envelope: expected list items, got {type(items).__name__}")
    return items


def index_reports(items):
    indexed = {}
    for item in items:
        programs = set([item["home_program"]]) if item["home_program"] is not None else set()
        programs.update(l["target_ap"] for l in item["links"] if l["link_kind"] == "also_program")
        for program in programs:
            indexed.setdefault(program, []).append(item)
    return indexed


# @beacon[
#   id=program-cards@typed_card,
#   slice_labels=opc-cards-reports,opc-basic,opc-pane,
#   kind=ast,
#   comment=Project retained Room card and Owed rows with home and also reports, preserving report provenance and explicit result references; no mirror or inferred state supplies a field.,
# ]
def typed_card(row, *, owed=None, reports=None):
    if row is None:
        return None
    card = deepcopy(row)
    card.update(schemaVersion=SCHEMA_VERSION, core=core_of(row["program"]), root=row["program"],
                card=row.get("card_ap"), source="room")
    for key in ("purpose", "progress", "result"):
        card[key] = (None if row.get(f"{key}_text") is None else
                     {k: row.get(f"{key}_{k}") for k in ("text", "at", "by")})
    if card["purpose"] is not None:
        card["purpose"].update(rev=row["purpose_rev"], why=row["purpose_why"])
    if card["result"] is not None:
        card["result"].update(state=row["result_state"], report_ap=row["result_report_ap"],
                              no_report_reason=row["result_no_report_reason"])
    card["seal_request"] = row.get("seal_request")
    if "seal_request" not in row:
        card["seal_request"] = (None if row.get("seal_request_why") is None else
                                {k: row[f"seal_request_{k}"] for k in ("why", "at", "by")})
    items = row.get("owed", {}).get("items", []) if owed is None else owed
    card["owed"] = dict(items=deepcopy(items), at=row.get("updated_at"), by=None)
    report_items = []
    for report in row.get("reports", []) if reports is None else reports:
        item = dict(report, id=core_of(report["report_ap"]), name=report["title"])
        briefs = report.get("briefs", [])
        if report["state"] == "landed":
            import phone_links_server
            item.update(address=phone_links_server.address(item["id"]), by=report["landed_by"], at=report["landed_at"])
        else:
            brief = max(briefs, key=lambda b: b["seq"]) if briefs else None
            at = report["created_at"] if brief is None else brief["opened_at"]
            item.update(since=datetime.fromtimestamp(at, EASTERN).strftime("%H:%M"),
                        by=None if brief is None else brief["opened_by"], at=at)
        report_items.append(item)
    report_items.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
    visible = report_items[:REPORT_LINES]
    if len(report_items) > REPORT_LINES:
        visible.append(dict(earlier=len(report_items) - REPORT_LINES))
    latest = max(report_items, key=lambda r: r["at"]) if report_items else None
    card["reports"] = None if latest is None else dict(items=visible, at=latest["at"], by=latest["by"])
    if card["result"] is not None:
        ref, why = row["result_report_ap"], row["result_no_report_reason"]
        if ref is not None:
            card["result"]["text"] += "\n\n" + _report_result_line(dict(items=report_items), ref)
        elif why is not None:
            card["result"]["text"] += "\n\nHTML report: none — " + why
    return card


def report_line(item):
    if "earlier" in item:
        return f"+{item['earlier']} earlier, tagged #prog-html under this program"
    target = item["address"] if "address" in item else "being written since " + item["since"]
    return f"{item['name']} · [ap:{item['id']}] · {target}"


def _report_result_line(reports, report):
    item = next((i for i in (reports or {}).get("items", []) if i.get("id") == core_of(report)), None)
    if item is None:
        raise ValueError(f"HTML report {report} is not on this card")
    import phone_links_server
    address = phone_links_server.address(item["id"])
    suffix = "" if "address" in item else " (being written)"
    return f"HTML report → {item['name']} · [ap:{item['id']}] · {address}{suffix}"


# @beacon[
#   id=program-cards@replace_parts,
#   slice_labels=opc-basic,opc-pane,opc-html-report,opc-cards-reports,
#   kind=ast,
#   comment=Merge supplied prose and typed Owed using caller-stated done or halted only; preserve omitted Owed, record initial purpose at birth and exact revision reasons thereafter, leave an unrecorded revision unknown, and keep the done-report policy.,
# ]
def replace_parts(parts, *, by, at, purpose=None, progress=None, result=None, owed=None, state=None,
                  why=None, warn=_warn, report=None, no_report=None, seal_request=None):
    """Pure merge of caller-authored parts; it never discovers a state or obligation."""
    updated = deepcopy(parts)
    if why is not None and why not in ("steered", "discovery", "backfill"):
        raise ValueError("invalid_argument: why must be steered, discovery or backfill")
    if (report is not None or no_report is not None) and result is None:
        raise ValueError("--report and --no-report accompany --result")
    if report is not None and no_report is not None:
        raise ValueError("--report or --no-report, not both")
    if purpose is not None:
        prior = parts.get("purpose")
        rev = 1 if prior is None else None if prior["rev"] is None else prior["rev"] + 1
        updated["purpose"] = dict(text=_text(purpose, "Purpose", warn), at=at, by=by, rev=rev,
                                  why="initial" if prior is None else why)
    if progress is not None:
        updated["progress"] = dict(text=_progress_text(progress, warn), at=at, by=by)
    if result is not None:
        if state not in ("done", "halted"):
            raise ValueError("Result needs explicit done or halted")
        if state == "done" and DONE_NEEDS_REPORT and report is None and no_report is None:
            raise ValueError("A done Result names its HTML report or says why there is none")
        body = _text(result, "Result", warn)
        if report is not None:
            _report_result_line(updated.get("reports"), report)
        if no_report is not None:
            no_report = " ".join(no_report.split())
            if not no_report or len(no_report) > NO_REPORT_CHARS:
                raise ValueError(f"--no-report needs 1 to {NO_REPORT_CHARS} characters")
        updated["result"] = dict(text=body, at=at, by=by, state=state,
                                 report_ap=None if report is None else program_handle(report),
                                 no_report_reason=no_report)
        if state == "done" and progress is None:
            updated["progress"] = dict(text=_done_progress(body), at=at, by=by)
    if owed is not None and owed is not _UNSET:
        updated["owed"] = dict(items=structured_owed(owed, warn=warn), at=at, by=by)
    if seal_request is not None:
        updated["seal_request"] = None if _clears(seal_request) else dict(
            why=_seal_why(seal_request, warn), at=at, by=by)
    return updated


def _paused_reason(program, *, now):
    until = program["paused_until"]
    if until is None:
        return None
    if until == "forever":
        label = "forever"
    else:
        moment = (datetime.fromtimestamp(float(until), timezone.utc) if isinstance(until, (float, int))
                  else datetime.fromisoformat(until.replace("Z", "+00:00")))
        if moment.timestamp() <= now:
            return None
        label = moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return (f"Paused · until {label} · why: {program['pause_why'] or 'not recorded'}"
            f" · ref: {program['pause_ref'] or 'not recorded'}")


# @beacon[
#   id=program-cards@display_card,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Project explicit program_row_present (True with Room pause_line, shows and title from program; False with None fields only when program is None after verified absence), raising ValueError on non-mapping program and inferring zero lifecycle or completion.,
# ]
def display_card(card, program=None, *, now=None):
    """Attach only Room's explicit pause fields, program presence, and display status."""
    if card is None:
        return None
    if program is not None and not isinstance(program, Mapping):
        raise ValueError(f"display_card program must be a mapping or None, got {type(program).__name__}")
    shown = deepcopy(card)
    if program is not None:
        shown["program_row_present"] = True
        shown["pause_line"] = _paused_reason(program, now=time.time() if now is None else now)
        shown["shows"] = program["shows"]
        shown["title"] = program["title"]
    else:
        shown["program_row_present"] = False
        shown["pause_line"] = None
        shown["shows"] = None
        shown["title"] = None
    return shown


# @beacon[
#   id=program-cards@render_note,
#   slice_labels=opc-basic,opc-pane,opc-cards-reports,
#   kind=ast,
#   comment=Render a whole one-way card with explicit pause until why and ref, authored prose and report provenance; absent writer clock or result state stays visibly unrecorded and unknown purpose revisions are not filled while their authored reasons remain visible.,
# ]
def render_note(parts):
    """Render display parts or Room.card's flat record without reading a page."""
    if "purpose_text" in parts and not isinstance(parts.get("owed"), dict):
        parts = typed_card(parts)
    elif "purpose_text" in parts and "purpose" not in parts:
        parts = typed_card(parts)
    blocks = [parts["pause_line"]] if parts.get("pause_line") else []
    for key in PARTS:
        part = parts.get(key)
        if part is None:
            continue
        heading = f"**{TITLES[key]}** · {_stamp(part.get('at'))} · {part.get('by') or 'writer not recorded'}"
        if key == "purpose":
            if part.get("rev") is not None:
                heading += f" · rev {part['rev']}"
            if part.get("why") is not None:
                heading += f" · {part['why']}"
        elif key == "result":
            heading += f" · {part['state'] if part['state'] is not None else 'state not recorded'}"
        elif key == "seal_request":
            heading += f" · {SEAL_REQUESTED}"
        if key == "reports":
            body = "\n".join("- " + report_line(i) for i in part["items"])
        elif key == "owed":
            body = "\n".join("- " + owed_line(i) for i in part["items"] if i["state"] == "open") or "none"
        else:
            body = part["why"] if key == "seal_request" else part["text"]
        blocks.append(f"{heading}\n\n{body}")
    return "\n\n".join([*blocks, FOOTER])


# @beacon[
#   id=program-cards@ProgramCards,
#   slice_labels=opc-basic,opc-pane,opc-data-map,opc-cards-reports,
#   kind=ast,
#   comment=Room-only card loader and retained prose writer: load and all accept optional already-verified program row or None (program=_UNSET reads Room.program(handle, live=False) by PK with missing=True so unread presence never becomes None), raise StateRefused on read failures and ValueError on malformed envelopes; _mirror still requires a programs row when no card exists, and whole one-way pages use recorded handles or an act-created handle recorded once with no scan local cache flock or page readback.,
# ]
class ProgramCards:
    def __init__(self, *, store=None, clock=time.time, warn=_warn):
        self.store, self.clock, self.warn = store, clock, warn

    @contextmanager
    def _writer(self):
        owned = self.store is None
        store = Store.open() if owned else self.store
        try:
            yield CardsStore(store, clock=self.clock)
        finally:
            if owned:
                store.close()

    # @beacon[
    #   id=program-cards@ProgramCards.load,
    #   slice_labels=opc-basic,opc-pane,opc-cards-reports,
    #   kind=ast,
    #   comment=Single shared card-without-program Room loader: reads Room.card plus full Room.owed and Room.reports with briefs on the supplied or opened Room, accepts optional already-verified program row or None (program=_UNSET reads Room.program(handle, live=False) by PK with missing=True so unread presence never becomes None), projects through display_card, returns None on missing card, raises StateRefused on Room failures and ValueError on malformed envelopes, and closes only a Room it opened itself.,
    # ]
    def load(self, root, *, store=None, room=None, program=_UNSET):
        opened = Room.open() if room is None and store is None and self.store is None else None
        room = room or (Room.over(store or self.store, clock=self.clock) if opened is None else opened)
        try:
            handle = program_handle(root)
            raw = room_data(room.card(handle), missing=True)
            if raw is None:
                return None
            card = typed_card(raw, owed=room_items(room.owed(program=handle, limit=_ALL_ROWS)),
                              reports=room_items(room.reports(program=handle, include_also=True,
                                                               include_briefs=True, limit=_ALL_ROWS)))
            if program is _UNSET:
                program = room_data(room.program(handle, live=False), missing=True)
            return display_card(card, program, now=self.clock())
        finally:
            if opened is not None:
                opened.store.close()

    def all(self, cores=None, *, store=None, room=None):
        opened = Room.open() if room is None and store is None and self.store is None else None
        room = room or (Room.over(store or self.store, clock=self.clock) if opened is None else opened)
        try:
            handles = None if cores is None else [program_handle(c) for c in cores]
            rows = room_items(room.program_cards(programs=handles, limit=_ALL_ROWS))
            return {core_of(r["program"]): self.load(r["program"], room=room) for r in rows}
        finally:
            if opened is not None:
                opened.store.close()

    # @beacon[
    #   id=program-cards@ProgramCards.set_card_page,
    #   slice_labels=opc-basic,opc-cards-reports,
    #   kind=ast,
    #   comment=Record the caller-named existing card page once with I-3, env threading, and unified CardsStore._authorize_write (program or primary hold) checked inside the same prog transaction; never discover a page or overwrite an existing handle.,
    # ]
    def set_card_page(self, program, page, *, caller, env=None):
        with self._writer() as writer:
            recorded, wrote = writer.record_card_page(program, page, caller=caller, env=env, require_hold=True)
        if not wrote and recorded != program_handle(page):
            self.warn(f"card_page_duplicate: {program} already records {recorded}; named page {page} left untouched")
        return recorded

    async def _mirror(self, wf, program, *, caller, env=None):
        card = self.load(program)
        if card is None:
            opened = Room.open() if self.store is None else Room.over(self.store, clock=self.clock)
            try:
                view = room_data(opened.program(program, live=False))
                owed = room_items(opened.owed(program=program, limit=_ALL_ROWS))
                reports = room_items(opened.reports(program=program, include_also=True,
                                                    include_briefs=True, limit=_ALL_ROWS))
            finally:
                if self.store is None:
                    opened.store.close()
            card = typed_card(dict(program=program, card_ap=None), owed=owed, reports=reports)
            card = display_card(card, view, now=self.clock())
        note = render_note(card)
        page = card.get("card_ap")
        if page is None:
            page, error = await oc_seal.capture(wf, program, "📇 Card", note)
            if error:
                raise RuntimeError(str(error))
            try:
                with self._writer() as writer:
                    recorded, wrote = writer.record_card_page(program, page, caller=caller, env=env)
            except Exception as error:
                raise RuntimeError(f"card_page_not_recorded: created {page}; name it with --card-page: {error}") from error
            if not wrote:
                self.warn(f"card_page_duplicate: created {page}, but {program} records {recorded}; page kept")
                page = recorded
                await self._whole_page(wf, page, note)
            else:
                await self._move_page(wf, page, program)
        else:
            await self._whole_page(wf, page, note)
        return page

    @staticmethod
    async def _whole_page(wf, page, note):
        from workflowy_invocation import tool_error, tool_error_code
        import json
        answer = await wf.call("node", "edit", dict(node_handle=page, note=note, diff="none"))
        answer = json.loads(answer) if isinstance(answer, str) else answer
        if tool_error(answer) or answer.get("success") is False:
            raise RuntimeError(f"{tool_error_code(answer)}: {tool_error(answer)}")

    @staticmethod
    async def _move_page(wf, page, program):
        from workflowy_invocation import tool_error, tool_error_code
        import json
        answer = await wf.call("node", "move", dict(node_handle=page, parent_handle=program, position="top"))
        answer = json.loads(answer) if isinstance(answer, str) else answer
        if tool_error(answer) or answer.get("success") is False:
            raise RuntimeError(f"{tool_error_code(answer)}: {tool_error(answer)}")

    # @beacon[
    #   id=program-cards@ProgramCards.write,
    #   slice_labels=opc-basic,opc-pane,opc-cards-reports,
    #   kind=ast,
    #   comment=Merge explicit retained prose and Owed then commit through CardsStore.commit_card (unified _authorize_write gate, threading env through commit_card and _mirror -> record_card_page); after commit render the recorded card page whole one way and warn on Workflowy failure without rollback.,
    # ]
    async def write(self, wf, root, *, by, env=None, purpose=None, progress=None, result=None, owed=None, state=None,
                    why=None, report=None, no_report=None, seal_request=None, owed_close=None, expected_version=None):
        handle = program_handle(root)
        previous = self.load(handle)
        updated = replace_parts(previous or {}, by=by, at=self.clock(), purpose=purpose, progress=progress,
                                result=result, owed=owed, state=state, why=why, report=report,
                                no_report=no_report, seal_request=seal_request, warn=self.warn)
        values = {}
        for key, supplied in (("purpose", purpose), ("progress", progress), ("result", result)):
            if supplied is not None or (key == "progress" and result is not None and state == "done"):
                part = updated[key]
                values.update({f"{key}_{f}": part[f] for f in ("text", "at", "by")})
                if key == "purpose":
                    values.update(purpose_rev=part["rev"], purpose_why=part["why"])
                if key == "result":
                    values.update(result_state=part["state"], result_report_ap=part["report_ap"],
                                  result_no_report_reason=part["no_report_reason"])
        if seal_request is not None:
            values["seal_request"] = updated["seal_request"]
        current = {i["owed_id"]: i for i in (previous or {}).get("owed", {}).get("items", [])}
        clears, puts, closes = [], [], []
        if owed is not None and owed is not _UNSET:
            items = updated["owed"]["items"]
            if not items:
                clears = [dict(owed_id=i["owed_id"], expected_version=i["version"])
                          for i in current.values() if i["state"] == "open"]
            else:
                for item in items:
                    old = current.get(item["owed_id"])
                    puts.append({k: item[k] for k in ("owed_id", "text", "action_kind", "owners", "state", "urgency")})
                    puts[-1].update(source_ref=item.get("source_ref"),
                                    expected_version=item.get("version") if old is None else old["version"])
        for closing in owed_close or ():
            ident = closing["owed_id"] if isinstance(closing, dict) else closing
            closes.append(dict(owed_id=ident, expected_version=(
                closing.get("version") if isinstance(closing, dict) else
                current[ident]["version"] if ident in current else None)))
        with self._writer() as writer:
            writer.commit_card(handle, caller=by, env=env, expected_version=expected_version,
                               clear_open_owed=clears, owed_puts=puts, owed_closes=closes, **values)
        try:
            await self._mirror(wf, handle, caller=by, env=env)
        except Exception as error:
            if str(error).startswith("card_page_not_recorded:"):
                raise
            self.warn(f"card_sync_failed: {handle}: {error}")
        return self.load(handle)

    # @beacon[
    #   id=program-cards@ProgramCards.sync,
    #   slice_labels=opc-basic,opc-pane,opc-cards-reports,
    #   kind=ast,
    #   comment=Refresh the whole card page from Room after checking the session caller (threading env into check_caller and _mirror -> record_card_page), or accepting the calling act's already attested App identity; needs no seat and writes no prose or Owed, only a missing page handle once.,
    # ]
    async def sync(self, wf, program, *, caller, env=None):
        handle = program_handle(program)
        if not caller.startswith("app:"):
            owned = self.store is None
            store = Store.reader() if owned else self.store
            try:
                with store.read_snapshot() as tx:
                    sessions.check_caller(_CallerRead(tx), caller, env)
            finally:
                if owned:
                    store.close()
        return await self._mirror(wf, handle, caller=caller, env=env)


class _CallerRead:
    """Adapt the store's read-only snapshot to I-3's single-row cursor interface."""
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def execute(self, sql, args=()):
        return _CallerRow(self.snapshot.read(sql, args))


class _CallerRow:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None
