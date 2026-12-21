#!/usr/bin/env python3
"""oc_ask.py — send one question through Mail.send and observe its answer in Room (U4-P1 + U4-P7).

Every ask is one keyed Mail.send(kind='ask') row in the one store, using the same next-pause
delivery default as steering; --queue explicitly requests turn-boundary delivery. Post-commit and
keyed-retry visibility reads Room.recipient_disposition and emits advisory program-holder context
without refusing. --wait and --wait-on run a bounded read-only observer over Room.message(root_id)
and Room.active_answer_for(root_id) without polling turns, reading transcripts, or calling any host.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import anchor_ids  # noqa: E402
import oc_claude  # noqa: E402
from engine import identity  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.msg import vocab, worker as msg_worker  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.state import sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402
from published_source import stable_entry  # noqa: E402

OC_SH = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
OC_ASK = f"{OC_SH} ask"
SPILL_DIR = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/ask")
SPILL_BYTES = 40_000
SPILL_HEAD = 4_000
POLL = 2.0
RECENT = 40
EXIT_ATTENTION = 4

_HEADS = ("Dan's question (relayed by", "Question from ")


class Refused(Exception):
    """CLI refusal or unsatisfied observation; does not imply that no Mail message committed."""

    def __init__(self, message: str, after: list[str] | None = None) -> None:
        super().__init__(message)
        self.after = list(after or [])


# @beacon[
#   id=oc_ask@combined,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Format one or more non-empty assistant answer texts in order; a single text stays plain and multiple texts carry *assistant message 0* ... *assistant message final* labels.,
# ]
def combined(texts: list[str]) -> str:
    """Format one or more answer texts in order, dropping blank entries."""
    cleaned = [t.strip() for t in texts if t and t.strip()]
    if len(cleaned) <= 1:
        return cleaned[0] if cleaned else ""
    labels = [f"*assistant message {n}*" for n in range(len(cleaned) - 1)] + ["*assistant message final*"]
    return "\n\n".join(f"{label}\n\n{text}" for label, text in zip(labels, cleaned))


def question_of(message: str) -> str:
    """Extract the plain question text out of a stored ask body."""
    head, sep, rest = (message or "").partition("\n\n")
    if sep and head.startswith(_HEADS):
        return rest.strip()
    return (message or "").strip()


def print_answer(text: str, sid: str, out: Callable[[str], Any] = print) -> str | None:
    """Print an answer whole, or spill answers larger than SPILL_BYTES to a scratch file."""
    if len(text.encode("utf-8")) <= SPILL_BYTES:
        out(text)
        return None
    SPILL_DIR.mkdir(parents=True, exist_ok=True)
    short = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in (sid or "target")[:16])
    path = SPILL_DIR / f"answer-{short}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text(text + "\n", encoding="utf-8")
    out(text[:SPILL_HEAD])
    out(f"… [{len(text):,} characters in all: the whole answer is in {path}]")
    return str(path)


def _valid_fraction(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if 0.0 < val <= 1.0 else None


# @beacon[
#   id=opc@ask_context_reading,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Build the ask/steer context reading from one evaluate_context_guard verdict, passing through refusal authority and raw profile provenance without another lookup. The explicit report path returns facts without state and cannot authorize a refusal.,
# ]
def context_reading(
    *,
    report: Mapping[str, Any] | None = None,
    messages: list[dict[str, Any]] | None = None,
    model: Mapping[str, Any] | None = None,
    session: Mapping[str, Any] | None = None,
    profiles_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Return report facts without a verdict, or project the Room session's G7 reading.

    Reuses `oc_claude.evaluate_context_guard` read-only over `Room.session` and strict exact-ids
    `config/context_profiles.json` with zero `match` regexes, zero `fallback: true`, and zero code defaults.
    """
    _ = (messages, model)
    if isinstance(report, Mapping):
        used = report.get("used")
        window = report.get("window")
        handoff = _valid_fraction(report.get("handoff"))
        land_by = _valid_fraction(report.get("land_by"))
        if (
            isinstance(used, bool)
            or not isinstance(used, int)
            or used < 0
            or isinstance(window, bool)
            or not isinstance(window, int)
            or window <= 0
            or handoff is None
            or land_by is None
        ):
            return None
        res: dict[str, Any] = {"used": used, "window": window, "handoff": handoff, "land_by": land_by}
        if "context_at" in report:
            res["context_at"] = report.get("context_at")
        return res

    if not isinstance(session, Mapping):
        return None

    ev = oc_claude.evaluate_context_guard(session, profiles_path=profiles_path)
    window_out = ev["effective_window"] if ev["effective_window"] is not None else ev["context_window"]
    return {
        "state": ev["state"],
        "reason": ev["reason"],
        "used": ev["context_tokens"],
        "window": window_out,
        "context_at": ev["context_at"],
        "handoff": ev["handoff"],
        "land_by": ev["land_by"],
        "refuse": ev["refuse"],
        "refusal_line": ev["refusal_line"],
        "profile_window": ev["profile_window"],
        "profile_name": ev["profile_name"],
        "fraction": ev["fraction"],
        "crossed_line": ev["crossed_line"],
        "model": ev["model"],
        "role": ev["role"],
    }


def _direct_context_reading(
    room: Room,
    to: str,
    target_sess: Mapping[str, Any],
    *,
    profiles_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Read G7 context for a direct target session, upgrading OpenCode rows missing live_context via Room.session(to, live=True)."""
    sess_for_guard: Mapping[str, Any] = target_sess
    if (
        str(target_sess.get("engine") or "").strip().lower() == "opencode"
        and target_sess.get("live_context") is None
    ):
        live_ans = room.session(to, live=True)
        if isinstance(live_ans, Mapping) and live_ans.get("ok") and isinstance(live_ans.get("data"), Mapping):
            sess_for_guard = live_ans["data"]
        else:
            code = live_ans.get("code") if isinstance(live_ans, Mapping) else "room_error"
            msg = live_ans.get("message") if isinstance(live_ans, Mapping) else "Room.session(live=True) failed"
            return {
                "state": "not_known",
                "reason": f"Room.session({to}, live=True) failed ({code}: {msg})",
                "used": None,
                "window": None,
                "context_at": None,
                "handoff": None,
                "land_by": None,
                "fraction": None,
                "crossed_line": None,
                "model": None,
                "role": str(target_sess.get("role") or "").strip().lower(),
            }
    return context_reading(session=sess_for_guard, profiles_path=profiles_path)


# @beacon[
#   id=oc_ask@context_guard,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Ask/steer adapter for the one G7 verdict: refuse only on state refuse unless --force-context, retain context_past_land_by exit 4 and cite crossed_line as the refusal line. Warn at the evaluator's handoff or strong-landing line as advice; absent state and not_known send with an explicit unknown reading.,
# ]
def context_guard(
    sid: str,
    reading: Mapping[str, Any] | None,
    *,
    force: bool = False,
    out: Callable[[str], Any] = print,
) -> None:
    """Obey the single G7 verdict; report facts without a state never authorize refusal."""
    if reading is None:
        out(f"context: {sid} reading is not known (sending anyway)")
        return
    state = reading.get("state")
    if state is None or state == "not_known":
        reason = reading.get("reason") or (
            "context verdict is not known" if state is None else "context reading is not known"
        )
        out(f"context: {sid} not known ({reason}); sending anyway")
        return
    used = reading.get("used")
    window = reading.get("window")
    if (
        isinstance(used, bool)
        or not isinstance(used, int)
        or used < 0
        or isinstance(window, bool)
        or not isinstance(window, int)
        or window <= 0
    ):
        out(f"context: {sid} not known (context_tokens or context_window is not known); sending anyway")
        return
    fraction = reading.get("fraction")
    if fraction is None:
        fraction = used / window
    when = oc_claude._format_context_at(reading.get("context_at"))
    at = f"{sid} is at {fraction:.0%} of its window ({used:,} / {window:,} tokens, context_at {when})"
    if state == "refuse":
        line = reading["crossed_line"]
        if line is None:
            raise ValueError("refuse reading has no crossed_line")
    if state == "refuse" and not force:
        raise Refused(
            f"context_past_land_by: {at}, past its refusal line ({line:.0%})",
            after=[
                "   An answer could be cut off mid-turn. Pass --force-context to send anyway.",
            ],
        )
    if state == "refuse":
        out(f"⚠️ {at}, past its refusal line ({line:.0%}): --force-context sends anyway")
        return
    if state == "warn":
        line = reading["crossed_line"]
        line_name = "strong-landing" if reading.get("reason") == "land_by_crossed" else "handoff"
        out(f"⚠️ {at}, at or past its {line_name} line ({line:.0%}) (advice, not a refusal): sending anyway")
        return


def build_parser() -> argparse.ArgumentParser:
    """Build the 4a oc.sh ask CLI parser (polling wake flags removed)."""
    ap = argparse.ArgumentParser(
        description="Put one correlated question through Mail.send with steering delivery and observe its answer.",
        allow_abbrev=False,
    )
    ap.add_argument(
        "target",
        nargs="?",
        default=None,
        help="session id, program root [ap:P], socket [ap:S], or standing seat (omit with --manager or --wait-on)",
    )
    ap.add_argument(
        "--manager",
        choices=("inbox", "desk", "primary"),
        default=None,
        help="address standing Manager seat role:inbox, role:desk, or role:primary",
    )
    ap.add_argument(
        "--file",
        default="-",
        help="UTF-8 question file (default: '-' reads stdin)",
    )
    ap.add_argument(
        "--key",
        metavar="K",
        default=None,
        help="caller-scoped idempotency key (namespaced as ask:<caller>:<K>)",
    )
    ap.add_argument(
        "--queue",
        action="store_true",
        help="explicitly wait for the current turn to end instead of using the steering delivery default",
    )
    ap.add_argument("--emergency", action="store_true", help="explicitly bypass only the Manager away hold")
    ap.add_argument(
        "--wait",
        action="store_true",
        help="observe Room until an answer row lands or --max seconds elapse",
    )
    ap.add_argument(
        "--max",
        type=float,
        default=540.0,
        help="read-only observation budget in seconds when --wait or --wait-on is active (default 540)",
    )
    ap.add_argument(
        "--wait-on",
        metavar="ID",
        default=None,
        help="re-attach read-only to an already-sent ask M-<n> without sending or recording anything",
    )
    ap.add_argument(
        "--force-context",
        action="store_true",
        help="send even if the target session is at or past its refusal line",
    )
    ap.add_argument(
        "--no-record",
        action="store_true",
        help="skip creating a Workflowy Q&A record",
    )
    ap.add_argument(
        "--socket",
        metavar="AP",
        default=None,
        help="explicit Anchor Point parent [ap:X] for the Q&A record",
    )
    return ap


def _read_question(path_arg: str) -> str:
    if not isinstance(path_arg, str) or not path_arg.strip():
        raise Refused("invalid_argument: --file must not be empty")
    if path_arg == "-":
        if sys.stdin.isatty():
            raise Refused("give the question on stdin (a heredoc) or with --file F")
        text = sys.stdin.read()
    else:
        try:
            text = Path(path_arg).read_text(encoding="utf-8")
        except OSError as err:
            raise Refused(f"cannot read --file {path_arg!r}: {err}") from None
    cleaned = text.strip()
    if not cleaned:
        raise Refused("question text must not be empty")
    return cleaned


def _qa_title(question: str) -> str:
    first = " ".join(question.splitlines()[0].split()) if question.splitlines() else "question"
    short = first[:60].rstrip()
    return f"💬 Q&A · {short}"


def _qa_body(title: str, to: str, question: str, caller_sid: str) -> str:
    return (
        f"# {title}\n\n"
        f"*Asked by `{caller_sid}` → `{to}` via `oc.sh ask`*\n\n"
        f"## Question\n\n{question}\n"
    )


def _capture_workflowy_qa(parent_ap: str, title: str, body: str) -> str:
    import oc_common
    from workflowy_invocation import WorkflowyToolError

    async def _do() -> str:
        async with oc_common.Workflowy() as wf:
            return await wf.call(
                "anchor",
                "point.capture",
                {
                    "parent_handle": parent_ap,
                    "name": title,
                    "content": body,
                    "ap_id": "auto",
                    "tags": ["prog-steer--expand"],
                },
            )

    raw = asyncio.run(_do())
    try:
        return oc_common.captured_ap(raw)
    except WorkflowyToolError as exc:
        raise Refused(f"capture_failed: {exc}") from None


# @beacon[
#   id=oc_ask@advisory_program_context_note,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Project the open program holder's one G7 verdict into an advisory-only receipt note: label crossed refusal, strong-landing or handoff lines from state and reason, without adding a refusal to program sends.,
# ]
def advisory_program_context_note(disp: Mapping[str, Any]) -> str | None:
    """Label the open holder's crossed G7 line truthfully; program sends remain advisory-only."""
    if disp.get("target_kind") != "program":
        return None
    holder_state = disp.get("holder_state")
    if not isinstance(holder_state, Mapping) or holder_state.get("purge_state") == "purged":
        return None
    ev = oc_claude.evaluate_context_guard(holder_state)
    state = ev.get("state")
    if state == "ok":
        return None
    holder_id = disp.get("holder") or holder_state.get("id") or disp.get("target")
    target = disp.get("target") or holder_id
    if state == "not_known":
        reason = ev.get("reason") or "context reading is not known"
        return f"context (advisory): {target} holder {holder_id} context is not known ({reason})"
    tokens = ev.get("context_tokens")
    eff_win = ev.get("effective_window")
    frac = ev.get("fraction")
    line = ev.get("crossed_line")
    if (
        isinstance(tokens, int)
        and isinstance(eff_win, int)
        and eff_win > 0
        and isinstance(frac, (int, float))
        and isinstance(line, (int, float))
    ):
        when = oc_claude._format_context_at(ev.get("context_at"))
        line_name = "refusal" if state == "refuse" else (
            "strong-landing" if ev.get("reason") == "land_by_crossed" else "handoff"
        )
        return (
            f"⚠️ context (advisory): {target} holder {holder_id} is at {frac:.0%} of its window "
            f"({tokens:,} / {eff_win:,} tokens, context_at {when}), at or past its {line_name} line "
            f"({line:.0%}); message stored (program send not refused)"
        )
    return None


def emit_delivery_and_context_notes(
    room: Room,
    row: Mapping[str, Any],
    *,
    out: Callable[[str], Any] = print,
) -> dict[str, Any] | None:
    """Read Room.recipient_disposition for a committed message row and emit truthful disposition & advisory notes."""
    to_addr = row.get("to")
    delivery = row.get("delivery")
    if not isinstance(to_addr, str) or not to_addr or not isinstance(delivery, str) or not delivery:
        return None
    disp_ans = room.recipient_disposition(to_addr, delivery=delivery, live=True)
    if not isinstance(disp_ans, Mapping) or not disp_ans.get("ok"):
        return None
    disp = disp_ans.get("data")
    if not isinstance(disp, Mapping):
        return None
    vis = msg_worker.format_delivery_disposition(disp, row)
    if vis is not None:
        out(vis["message"])
    if row.get("state") == "waiting":
        ctx_note = advisory_program_context_note(disp)
        if ctx_note is not None:
            out(ctx_note)
    return vis


def observe_answer(
    room: Room,
    root_id: int,
    budget_s: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
    out: Callable[[str], Any] = print,
) -> tuple[int, dict[str, Any] | None]:
    """Bounded read-only observer over Room.message + Room.active_answer_for (delegating chain walk to Room)."""
    deadline = clock() + max(0.0, float(budget_s))
    while True:
        root_ans = room.message(root_id)
        if not root_ans["ok"]:
            out(f"⚠️ NEEDS ATTENTION: M-{root_id}: {root_ans.get('code')}: {root_ans.get('message')}")
            return EXIT_ATTENTION, None
        root_row = root_ans["data"]
        if root_row["state"] == "returned":
            raw_why = root_row.get("returned_why")
            if raw_why:
                out(f"⚠️ NEEDS ATTENTION: M-{root_id} returned ({raw_why})")
            else:
                out(f"⚠️ NEEDS ATTENTION: M-{root_id} returned (returned_why: not recorded)")
            return EXIT_ATTENTION, None
        ans_res = room.active_answer_for(root_id)
        if not ans_res["ok"]:
            if ans_res.get("code") != "not_found":
                out(f"⚠️ NEEDS ATTENTION: M-{root_id}: {ans_res.get('code')}: {ans_res.get('message')}")
                return EXIT_ATTENTION, None
            active = None
        else:
            active = ans_res["data"]
        if active is not None:
            body = active.get("body")
            if body is None:
                if active.get("body_dropped_at") is not None:
                    out(f"⚠️ NEEDS ATTENTION: M-{root_id}: answer M-{active['id']} body_dropped (not retained)")
                else:
                    out(f"⚠️ NEEDS ATTENTION: M-{root_id}: answer M-{active['id']} body: not recorded")
                return EXIT_ATTENTION, None
            print_answer(body, root_row["to"], out=out)
            return 0, active
        now = clock()
        if now >= deadline:
            out(
                f"⏳ answer still waiting · NOT YET: M-{root_id} ({root_row['state']}; "
                f"re-attach: oc.sh ask --wait-on M-{root_id})"
            )
            return 2, None
        sleep(min(POLL, max(0.0, deadline - now)))


def _read_only_tx(store: Store) -> Any:
    class _Cursor:
        def __init__(self, rows: list[Any]) -> None:
            self._rows = rows

        def fetchone(self) -> Any:
            return self._rows[0] if self._rows else None

    class _Tx:
        def execute(self, sql: str, args: Any = ()) -> _Cursor:
            return _Cursor(list(store.read(sql, args)))

    return _Tx()


def _resolve_target(
    a: argparse.Namespace,
    room: Room,
) -> tuple[str, dict[str, Any] | None]:
    if a.manager is not None and a.target is not None:
        raise Refused("invalid_target: give either a target or --manager, not both")
    if a.manager is None and a.target is None:
        raise Refused("invalid_target: give a target or --manager inbox|desk|primary")

    if a.manager is not None:
        raw_mgr = str(a.manager).strip()
        if raw_mgr not in ("inbox", "desk", "primary"):
            raise Refused(
                f"invalid_argument: --manager must be one of inbox, desk, primary, got {a.manager!r}"
            )
        return f"role:{raw_mgr}", None

    raw = str(a.target).strip()
    if not raw:
        raise Refused("invalid_argument: target must not be empty")
    if raw in vocab.STANDING_SEATS:
        return raw, None
    if raw.startswith("program:"):
        try:
            return vocab.parse_recipient(raw), None
        except vocab.InvalidRecipient as err:
            raise Refused(str(err)) from None

    if raw.lower().startswith("[ap:") and raw.endswith("]"):
        parsed = anchor_ids.try_parse_handle(raw)
        if parsed is None or parsed.kind != "ap":
            raise Refused(f"invalid_target: malformed Anchor Point handle {raw!r}")
        ap = parsed.canonical
        prog_ans = room.program(ap, live=False)
        if prog_ans["ok"]:
            return f"program:{ap}", None
        if prog_ans.get("code") != "not_found":
            raise Refused(f"{prog_ans.get('code')}: {prog_ans.get('message')}")
        open_ans = room.running_sessions(socket=ap, live=False)
        if not open_ans["ok"]:
            raise Refused(f"{open_ans.get('code')}: {open_ans.get('message')}")
        items = open_ans["items"]
        if len(items) == 0:
            raise Refused(f"no_session_for_socket: no open session recorded with socket {ap}")
        if len(items) > 1:
            raise Refused(f"ambiguous_socket: multiple open sessions recorded with socket {ap}")
        return items[0]["id"], items[0]

    try:
        sid = vocab.parse_recipient(raw)
    except vocab.InvalidRecipient as err:
        raise Refused(str(err)) from None
    sess_ans = room.session(sid, live=False)
    if not sess_ans["ok"]:
        if sess_ans.get("code") == "not_found":
            raise Refused(f"no_session_row: session {sid!r} has no row")
        raise Refused(f"{sess_ans.get('code')}: {sess_ans.get('message')}")
    return sid, sess_ans["data"]


# @beacon[
#   id=oc_ask@ask,
#   slice_labels=opc-basic,opc-addressing,opc-mail,
#   kind=ast,
#   comment=Send a correlated ask with existing admission, context and recording behavior. Explicit --emergency prechecks the attested caller's canonical emergency_key before capture and sends that same caller key with wake now; ordinary asks retain scheduled wakes. Read-only wait-on preserves answer custody.,
# ]
def ask(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    capture: Callable[[str, str, str], str] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
    out: Callable[[str], Any] = print,
) -> int:
    """Send one correlated ask using Mail's steering default, or observe it with --wait-on."""
    wait_on_id: int | None = None
    if a.wait_on is not None:
        if not isinstance(a.wait_on, str) or not a.wait_on.strip():
            raise Refused("invalid_argument: --wait-on must not be empty")
        try:
            wait_on_id = vocab.parse_message_id(a.wait_on)
        except vocab.InvalidEnvelope as err:
            raise Refused(f"invalid_argument: --wait-on: {err}") from None

    if a.key is not None and (not isinstance(a.key, str) or not a.key.strip()):
        raise Refused("invalid_argument: --key must not be empty")

    explicit_socket_ap: str | None = None
    if a.socket is not None:
        if not isinstance(a.socket, str) or not a.socket.strip():
            raise Refused("invalid_argument: --socket must not be empty")
        try:
            explicit_socket_ap = vocab.parse_record_ap(a.socket)
        except vocab.InvalidEnvelope as err:
            raise Refused(f"invalid_argument: --socket: {err}") from None

    if wait_on_id is None:
        if not isinstance(a.file, str) or not a.file.strip():
            raise Refused("invalid_argument: --file must not be empty")
        if a.target is not None and (not isinstance(a.target, str) or not a.target.strip()):
            raise Refused("invalid_argument: target must not be empty")
        if a.manager is not None and (
            not isinstance(a.manager, str) or a.manager.strip() not in ("inbox", "desk", "primary")
        ):
            raise Refused(
                f"invalid_argument: --manager must be one of inbox, desk, primary, got {a.manager!r}"
            )

    owned_store: Store | None = None
    if store is None:
        owned_store = Store.reader() if wait_on_id is not None else Store.open()
        cur_store = owned_store
    else:
        cur_store = store

    try:
        room = Room.over(cur_store)

        if wait_on_id is not None:
            msg_ans = room.message(wait_on_id)
            if not msg_ans["ok"]:
                if msg_ans.get("code") == "not_found":
                    raise Refused(f"no_message: message M-{wait_on_id} not found")
                raise Refused(f"{msg_ans.get('code')}: {msg_ans.get('message')}")
            msg_row = msg_ans["data"]
            if msg_row["kind"] != "ask":
                raise Refused(f"not_an_ask: message M-{wait_on_id} has kind {msg_row['kind']!r}, expected 'ask'")
            rc, _ans = observe_answer(room, wait_on_id, a.max, clock=clock, sleep=sleep, out=out)
            return rc

        try:
            caller_sid = identity.session_identity(env)
            state_sessions.check_caller(_read_only_tx(cur_store), None, env)
        except (IdentityRefused, StateRefused) as err:
            raise Refused(f"{err.code}: {err.message}") from None

        from engine.state.messages import emergency_key
        emergency = bool(getattr(a, "emergency", False))
        try:
            caller_key = (
                vocab.namespace_key("ask", caller_sid, a.key)
                if a.key is not None else f"ask:{caller_sid}:{uuid.uuid4().hex}"
            )
            full_key = emergency_key(caller_sid, caller_key) if emergency else caller_key
        except vocab.InvalidEnvelope as err:
            raise Refused(f"invalid_argument: --key: {err}") from None
        if a.key is not None:
            hit = room.message_by_key(full_key)
            if hit["ok"]:
                existing = hit["data"]
                mid = int(existing["id"])
                out(f"📨 sent → {existing['to']} ({existing['state']}) · message M-{mid}")
                emit_delivery_and_context_notes(room, existing, out=out)
                if not a.wait:
                    return 0
                rc, _ans = observe_answer(room, mid, a.max, clock=clock, sleep=sleep, out=out)
                return rc
            if hit.get("code") != "not_found":
                raise Refused(f"{hit.get('code')}: {hit.get('message')}")

        question = _read_question(a.file)
        to, target_sess = _resolve_target(a, room)

        if target_sess is not None:
            context_guard(
                to,
                _direct_context_reading(room, to, target_sess),
                force=bool(a.force_context),
                out=out,
            )

        record_ap: str | None = None
        if not a.no_record:
            if explicit_socket_ap is not None:
                parent_ap = explicit_socket_ap
            else:
                caller_ans = room.session(caller_sid, live=False)
                if not caller_ans["ok"]:
                    if caller_ans.get("code") == "not_found":
                        raise Refused(f"no_session_row: caller session {caller_sid!r} has no row")
                    raise Refused(f"{caller_ans.get('code')}: {caller_ans.get('message')}")
                parent_ap = caller_ans["data"].get("socket")
                if not parent_ap:
                    raise Refused(
                        f"no_caller_socket: caller {caller_sid} has no recorded socket; "
                        "pass --socket [ap:X] or --no-record"
                    )
            qa_title = _qa_title(question)
            qa_body = _qa_body(qa_title, to, question, caller_sid)
            raw_ap = capture(parent_ap, qa_title, qa_body) if capture is not None else _capture_workflowy_qa(
                parent_ap, qa_title, qa_body
            )
            try:
                record_ap = vocab.parse_record_ap(raw_ap)
            except vocab.InvalidEnvelope as err:
                raise Refused(str(err)) from None

        try:
            row, _created = Mail(cur_store).send(
                kind="ask",
                body=question,
                key=caller_key,
                to=to,
                delivery="queue" if a.queue else None,
                record=record_ap,
                wake="now" if emergency else None,
                emergency=emergency,
                env=env,
            )
        except (StateRefused, vocab.MailError) as err:
            raise Refused(str(err)) from None

        mid = int(row["id"])
        out(f"📨 sent → {row['to']} ({row['state']}) · message M-{mid}")
        emit_delivery_and_context_notes(room, row, out=out)
        if not a.wait:
            return 0
        rc, _ans = observe_answer(room, mid, a.max, clock=clock, sleep=sleep, out=out)
        return rc
    finally:
        if owned_store is not None:
            owned_store.close()


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    a = ap.parse_args(argv)
    try:
        return ask(a)
    except Refused as err:
        print(f"⛔ REFUSED: {err}.", file=sys.stderr)
        for line in err.after:
            print(line, file=sys.stderr)
        return EXIT_ATTENTION


if __name__ == "__main__":
    sys.exit(main())
