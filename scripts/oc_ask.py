#!/usr/bin/env python3
"""oc_ask.py — put one question to any agent and print its answer, in one call.

    oc.sh ask ‹cc-… | ses_… | "[ap:SOCKET]" | "[ap:PROG]"› [--max 540] [--when-idle SECONDS] [--check-answer
              [--check-model MODEL[:EFFORT]]] [--force-context] [--no-record] <<'EOF'
    ‹the question›
    EOF
    (or --file F)

  who      an id as given (no Workflowy read before the send); a socket → its newest session (oc_seat.socket_rows); a
           program root → its current Conductor (oc_common.current_conductor). A Manager conversation is refused (a
           Conductor asks the Manager with `oc.sh steer --manager --asks`). The question opens with who asks, from
           the asker's own session (oc_managers.caller_identity): a Manager, or no session id, `Dan's question
           (relayed by Manager-Session-NNN).`; anyone else `Question from ‹sender› (not Dan).` (a worker asking its
           Conductor: `Question from worker on [ap:S] (not Dan).`), then the fixed wording ANSWER ([ap:GMOCN3] C.1).
  busy     never into a turn in progress ([ap:GMOCN3] §9, contract [ap:547BDB] §4): an agent whose own turn is open is
           refused before anything is sent (exit 4: `⛔ REFUSED: ‹id› is in the middle of a turn. Nothing sent.`, then
           the same command with --when-idle 300 and a --max of at least 540 ready to run, asking its Conductor to
           relay, and reading its history).
           Idle, or waiting on background tasks with its turn closed (a Conductor in its wait), is askable.
           --when-idle SECONDS polls the gate every 2 s for up to SECONDS (within --max) and sends the moment the turn
           closes. Claude: the steer path's gate (oc_steer.claude_gate: `open` or `resume` sends; anything else is
           busy); on a host advertising send_only_if_idle both sends (oc_claude.follow_up when idle or ended,
           oc_steer.claude_send when waiting in background) pass only_if_idle, so the host refuses atomically
           (oc_backend.SeatBusy) and writes the question with priority "later"; an older host gets the ordinary Send
           behind this client-side gate. OpenCode: busy = listed in /api/session/active; the question goes with delivery
           "queue" (never taken inside a running turn) under its own msg_ id, a lost reply read back by that id.
  context  before the send, the target's measured context against its profile (context_guard, [ap:1WSNYO]): at its
           handoff line one ⚠️ line, then it sends; at its land-by line refused (exit 4) unless --force-context.
  send     ONCE, never resent, never an interrupt.
  digest   a question to an adopted program's current Conductor (conductor_return_rules.return_loop_adopted: switch
           stage 2 live first, then policy `return_loop: adopted`) carries its program's queued Switchboard lines inside
           that one input (QuestionDigest, contract [ap:YTGG90] §6.7: `oc.sh switchboard return-message` just before the
           send, `return-message-receipt` after it under the question's own receipt; a --wait-on repeats a lost one).
           Unadopted, missing or unreadable: the question goes unchanged with no ledger `attachment` field and no ⚠️
           line. Adopted but digest unavailable: the question goes unchanged and its lines stay queued (the gap in the
           ledger only).
  answer   the window rule: from the question's own message (Claude: the receipt's message_uuid; OpenCode: its msg_
           in the history, never the send time) to the end of the turn it opened (Claude: the receipt's result;
           OpenCode: the next idle marker) or the next genuine prompt or steer, whichever comes first; a tool result or
           a background-task notification inside it is a step, never a boundary. The answer is every assistant text
           in the window, oldest first, labelled by `combined` (`*assistant message 0*` … `*assistant message final*`).
           Claude: the transcript's texts up to the receipt's result, the result last (the result alone when the
           transcript holds nothing more). A re-wait from History reads the first reply.
  checker  --check-answer: while the window is still open 300 s after the send (the ledger's sent_at), and every 300 s
           after, and only when the question may have landed in a running turn (opened_turn not true) or a
           notification arrived inside the window, a small sealed model (check_answer: --check-model,
           OC_ASK_CHECK_MODEL, default claude-haiku-5-5:xhigh) says whether the agent has finished answering; if so,
           exactly the replies it names are the answer, with a line pointing at the --wait-on for its later messages.
  print    the moment the question is sent, one flushed compact line (`📨 sent → ‹sid› (‹state›) · receipt|message ‹id›`).
           When the answer lands: one compact header line, the answer whole, one compact footer line (`── 💬 Q&A …`).
           Above SPILL_BYTES the answer goes to a file under oc-scratch/ and the call prints its start and the path.
  exit     0 answered · 2 not yet (one re-wait line, `--wait-on ‹receipt | msg_…›`: the same question, never resent) ·
            4 refused or needs attention · 5 UNKNOWN. A stalled OpenCode session is reported, never resent or interrupted.
            A proven Manager caller instead gets exit 0 for not yet or a typed mid-turn deferral (nothing sent);
            its outcome line says what to re-arm. Other refusals, attention and UNKNOWN remain non-zero.
  record   one `💬 Q&A · ‹first words›` node through oc_steer.record_steer, written when the question is sent, marked
           as waiting (its receipt and re-attach line), and filled in with the answer by whoever collects it first:
           this call or a later --wait-on (the ledger under ask_dir() maps the receipt to its Q&A). An asker OUTSIDE
           the program it asks (another program's agent, or none: a Manager's fork, a quick worker; [ap:NO3P6I] §2.8)
           files it in that program: the target's socket, else the program's 📁 Working notes or its root; one line
           `💬 Q&A [ap:…] · asked [ap:PROG] · "‹first words›"` is appended to the asker's own socket or fork Result, once,
           at send (a failed line warns and never fails the ask). Otherwise it goes under the ASKER's socket (a worker
           asking its Conductor), else a fork's own 🍴 Result, else the target's socket, else (a program root asked)
           that program's 📁 Working notes or its root, else the asking Manager's session Dock (a fork without its
           Result: its Manager's). A Manager whose Q&A lands inside a program also gets a one-line pointer in its
           session Dock. --no-record turns it all off. No gate-record line: a question changes nothing.
  ledger   every send writes its entry under ask_dir() (with or without a Q&A): the state at send, sent_at,
           opened_turn (true · false · null), whenIdle and check ({model, effort} or null), so a --wait-on keeps them.

Every answer names its copy. A gone-live conversation is refused before any send, never restored to ask it;
--wait-on after trimming reads the existing question by native id and its first non-blank assistant reply from History.

In the foreground: Bash timeout 600000 with --max 540 (a busy target is refused at once unless --when-idle).
Design and build: [ap:TKRX60] (the contract), [ap:WOUQP0]; the tool mode's changes [ap:GMOCN3] §9, [ap:547BDB] §4.
Doctrine: [ap:UP7YVO] §2.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shlex
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_agy  # noqa: E402
import oc_backend  # noqa: E402
import oc_claude  # noqa: E402
import oc_claude_view  # noqa: E402
import oc_doorbell  # noqa: E402
import oc_steer  # noqa: E402
import seat_turn  # noqa: E402
from oc_backend import EXIT_ATTENTION, EXIT_NO_HOST, EXIT_RUNNING, EXIT_UNKNOWN, SeatBusy, SeatError  # noqa: E402
from oc_client import (OpenCodeError, model_ref_str, msg_error, msg_text, msg_tokens, msg_tools,  # noqa: E402
                       msg_type, new_message_id, oc_messages, oc_recent_messages, oc_session, prompt_evidence)
from oc_common import (Workflowy, WorkflowyHTTP, confirm_prompt, context_profile,  # noqa: E402
                       find_yaml_key, load_config, normalize_session_id, note_json, oc_prompt, oc_sessions, oc_status,
                       profile_target, read_text_source, run_bounded, today)
from published_source import stable_entry  # noqa: E402

OC_SH = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
OC_ASK = f"{OC_SH} ask"
SPILL_DIR = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/ask")
SPILL_BYTES = 40_000   # inside both callers' limits: a Claude Code Bash call 128,000 characters, OpenCode's guard 51,200 bytes
SPILL_HEAD = 4_000     # how much of a spilled answer is printed
POLL = 2.0
LEDGER_DAYS = 30       # how long a sent question's ledger entry is kept for a later --wait-on
DOCK_WAIT = 20.0       # seconds the cache-only session-Dock lookup may take before the Q&A goes without it
RECENT = 40           # OpenCode messages read per look; the whole history only when the question lies further back
WHEN_IDLE_RETRY = 300  # the --when-idle that the busy refusal's ready-to-run retry line adds
RETRY_MAX = 540        # that line's least --max: --when-idle waits within --max, so 300 s of waiting plus the answer
CHECK_EVERY = 300.0    # the answer checker's first look, seconds after the send (the ledger's sent_at), and its rhythm
CHECK_MODEL = "claude-haiku-5-5:xhigh"   # the checker's default (OC_ASK_CHECK_MODEL, --check-model)
ANSWER = ("A question only: answer it here, in chat, in a few sentences or more if the question needs them, not in an "
          "Anchor Point. It is meant to reach you when you are not busy. If it reaches you in the middle of making "
          "tool calls, answer it in your very first reply after it, then carry on with the work you were doing. It "
          "changes nothing in your job.")   # [ap:GMOCN3] Appendix C.1, verbatim
WORDING = "Dan's question (relayed by {by}). " + ANSWER
WORDING_FROM = "Question from {sender} (not Dan). " + ANSWER
HEADS = ("Dan's question (relayed by", "Question from ")   # question_of reads both
ENDED = ("uncertain", "cancelled", "stale", "withheld")   # receipt states no reply will ever follow
MANAGER_HINT = ("to ask a Manager, steer it: `oc.sh steer --manager --asks --file q.md` (no number: the Manager on "
                "duty; it answers by steering you back)")
CHECK_SYSTEM = ("You decide whether an AI agent has already answered a question it was asked, or is still working "
                "toward the answer. You select; you never write or rewrite an answer.")   # [ap:GMOCN3] C.3
CHECK_PROMPT = ("An agent was asked the question below{raced}{notified}. Its replies since the question follow, "
                "numbered, with what happened between them (a tool call, a notification). Has the agent finished "
                "answering and moved on to other work, or is it still working on the answer (looking things up, asking "
                "someone, saying it will report back)? Only when it has clearly finished, name the replies that make "
                "up its answer. Reply with one JSON object and nothing else: `{{\"verdict\": \"waiting\"}}` or "
                "`{{\"verdict\": \"answered\", \"messages\": [the numbers, in order]}}`.")   # C.3, verbatim
CHECK_RACED = "; it reached the agent in the middle of other work"
CHECK_NOTIFIED = "; since then a notification of other work has arrived"


class Refused(Exception):
    """Nothing was sent, or nothing can be: exit 4. `after`: the lines printed below the refusal (its ways forward)."""

    def __init__(self, message: str, after: list[str] | None = None):
        super().__init__(message)
        self.after = list(after or [])


class BusyRefused(Refused):
    """A typed mid-turn deferral, not a launch, context, target or answer failure."""


class Busy(Exception):
    """The target is in a turn of its own (or not taking messages yet) and --when-idle ran out, or was 0: nothing was
    sent. ask() turns it into the busy refusal, with its three ways forward."""

    def __init__(self, sid: str, why: str, turn: bool = True, *, program: str | None = None, conductor: bool = False):
        super().__init__(why)
        self.sid, self.why, self.turn, self.program, self.conductor = sid, why, turn, program, conductor


def asker() -> dict:
    """Who is asking (oc_managers.caller_identity): the asker's own session, never a flag."""
    import oc_managers
    return oc_managers.caller_identity()


def compose(question: str, who: dict | None = None) -> str:
    """The fixed wording (never a steer's label), then the question. A Manager asker, or one with no session id
    (who None, unknown): Dan's question, relayed by the configured Manager-Session number where known; any other known
    asker: `Question from ‹its label› (not Dan).`"""
    import oc_managers
    if oc_managers.kind_of(who) in oc_managers.NON_MANAGER:
        return f"{WORDING_FROM.format(sender=who['label'])}\n\n{question}"
    raw = load_config().get("manager_session")
    try:
        by = f"Manager-Session-{normalize_session_id(raw)}" if raw else "the Manager"
    except ValueError:
        by = "the Manager"
    return f"{WORDING.format(by=by)}\n\n{question}"


def question_of(message: str) -> str:
    """The question out of a sent message, under either head (a re-wait reads it back off the receipt or the
    history), without the Switchboard digest a question to a program's Conductor carried (QuestionDigest)."""
    head, sep, rest = (message or "").partition("\n\n")
    text = rest.strip() if sep and head.startswith(HEADS) else (message or "").strip()
    try:
        from engine.switchboard.digest import HEADER, HELD
    except Exception:  # noqa: BLE001 - no engine here: the text as sent
        return text
    for marker in (HEADER, HELD):
        cut = text.find("\n\n" + marker)
        text = text[:cut] if cut != -1 else text
    return text.strip()


# @beacon[
#   id=oc_ask@QuestionDigest,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=The question boundary's digest (contract YTGG90 §6.7), gated on adoption by the one rule conductor_return_rules.return_loop_adopted (digest_adopted): a question to an adopted program's current Conductor carries the program's queued Switchboard lines inside its one native input. prepare() runs once, immediately before the actual send (after the gate and the context guard): it checks adoption switch-first (oc.sh switchboard return-status --program P --json via oc_switchboard.run_verb, reading policy through return_lanes._policy_map only when return_loop_live(switch)), and for an unadopted, missing or unreadable program leaves the message unchanged with no ledger attachment field and no ⚠️ line; for an adopted program its stable attachment id is persisted in the ask ledger first, then return-message returns the engine's own prepared message; take_digest sends return-message-receipt with the actual native message key after the send, and a --wait-on repeats an unacknowledged one. Adopted but unavailable: the question goes unchanged and the gap stays in the ledger only; a worker's question gets no digest and no verb. No formatter, taken writer or second prompt here.,
# ]
class QuestionDigest:
    """One question attempt's digest attachment (contract [ap:YTGG90] §6.7), gated on adoption by
    ``conductor_return_rules.return_loop_adopted`` (``digest_adopted``). ``prepare(message, conductor=, program=)`` →
    the message to send: the engine's prepared message when the target is an adopted program's Conductor and lines are
    queued, else ``message`` unchanged (no verb at all for a worker; no ledger ``attachment`` field or ``⚠️`` line for
    an unadopted program). A repeat (a busy look, then the send) reuses the first answer. ``record()`` is what the ask
    ledger keeps (None when no attachment was tried); ``take_digest`` marks exactly the attached snapshot through
    ``return-message-receipt`` once the native outcome is known."""

    def __init__(self, sid: str, program: str | None = None):
        self.sid, self.hint = sid, program
        self.id = "ask-" + uuid.uuid4().hex
        self.program: str | None = None
        self.adopted: bool | None = None
        self.receipt: dict | None = None
        self.gap: str | None = None

    def prepare(self, message: str, *, conductor: bool, program: str | None) -> str:
        if self.receipt is not None:
            return self.receipt["message"] if self.receipt.get("digest_ids") else message
        target_program = program or self.hint
        if self.gap is not None or self.adopted is False or not target_program or not (conductor or self.hint):
            return message
        if self.adopted is None:
            self.adopted = digest_adopted(target_program)
            if not self.adopted:
                return message
        self.program = target_program
        ledger_save({"sid": self.sid, "mid": self.id, "attachment": self.record()})   # persisted before the send
        code, got = digest_verb("return-message", {"schema_version": 1, "attachment_id": self.id,
                                                   "program": self.program, "session": self.sid, "text": message})
        if code != 0 or not isinstance(got, dict) or got.get("attachment_id") != self.id \
                or not isinstance(got.get("message"), str):
            self.gap = f"return-message exit {code}: {' '.join(str(got).split())[:200]}"
            return message
        self.receipt = got
        return got["message"] if got.get("digest_ids") else message

    def record(self) -> dict | None:
        """The ledger's view: the attachment id, its program, the attached ids and state, or the gap (None when no
        attachment was tried: a worker, no program, or an unadopted program)."""
        if self.program is None:
            return None
        got = self.receipt or {}
        return {"id": self.id, "program": self.program, "digest_ids": list(got.get("digest_ids") or []),
                "state": got.get("state") or ("unattached" if self.gap else "preparing"), "gap": self.gap,
                "acknowledged": None}


def digest_adopted(program: str) -> bool:
    """Whether ``program`` has adopted the return loop (contract [ap:YTGG90] §6.3, ruled [ap:53GJN0]), by the one
    rule ``conductor_return_rules.return_loop_adopted(policy, switch)``: read the switch first through
    ``oc_switchboard.run_verb`` (``return-status --program P --json``), and read the program's policy (U1's own
    lookup, ``return_lanes._policy_map``) only when ``return_loop_live(switch)`` holds. Anything missing, unreadable
    or unknown reads as not adopted, with no refusal or warning."""
    try:
        import conductor_return_rules
        import oc_switchboard
        code, out = oc_switchboard.run_verb(["return-status", "--program", str(program), "--json"])
        if code != 0:
            return False
        parsed = json.loads(out)
        switch = parsed.get("switch") if isinstance(parsed, dict) else None
        if not conductor_return_rules.return_loop_live(switch):
            return False
        from engine.switchboard import return_lanes
        policy, _ = return_lanes._policy_map(str(program))
        return conductor_return_rules.return_loop_adopted(policy, switch)
    except Exception:  # noqa: BLE001 - anything missing, unreadable or unknown reads as not adopted
        return False


def digest_verb(name: str, request: dict) -> tuple[int | None, dict | str]:
    """One ``oc.sh switchboard NAME --file F`` through ``oc_switchboard.run_verb`` (never the engine store) → (exit
    code, its parsed JSON or its words); a child that cannot run is (None, why)."""
    import tempfile
    import oc_switchboard
    handle, path = tempfile.mkstemp(prefix=f"oc-ask-{name}-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(request, out, ensure_ascii=False)
        code, text = oc_switchboard.run_verb([name, "--file", path])
    except Exception as e:  # noqa: BLE001 - an unavailable digest never holds the question
        return None, str(e)
    finally:
        Path(path).unlink(missing_ok=True)
    try:
        return code, json.loads(text)
    except (TypeError, ValueError):
        return code, text


def take_digest(attachment: dict | None, state: str, key: str) -> dict | None:
    """The attached snapshot taken under the actual native message key (``return-message-receipt``): exactly its ids,
    on ``delivered`` or ``pending``. → the attachment with ``acknowledged`` (and ``state_sent``, ``message_key``); an
    attachment with no ids sends nothing. A lost acknowledgement stays False for a later --wait-on to repeat."""
    if not attachment or not attachment.get("digest_ids"):
        return attachment
    code, got = digest_verb("return-message-receipt", {"schema_version": 1, "attachment_id": attachment["id"],
                                                       "state": state, "message_key": key})
    ok = code == 0 and isinstance(got, dict) and got.get("attachment_id") == attachment["id"]
    return {**attachment, "state_sent": state, "message_key": key, "acknowledged": ok,
            **({} if ok else {"receipt_gap": f"exit {code}: {' '.join(str(got).split())[:200]}"})}


class _TargetMoved(Exception):
    """Raised during --when-idle wait when pre-admission revalidation moves the target onto another backend."""

    def __init__(self, resolved):
        super().__init__(resolved.session or "")
        self.resolved = resolved


def _open_resolver():
    """Open (Seats, Meta, close_fn) for unified address resolution (read-only engine store, closed by caller)."""
    import oc_meta
    from engine.seats import Seats
    meta = oc_meta.open_meta()
    seats = getattr(meta, "seats", None) or Seats(meta.store)

    def close():
        try:
            meta.store.close()
        except Exception:  # noqa: BLE001
            pass

    return seats, meta, close


def _resolve_full(handle: str):
    """Resolve any ask target through the single unified Seats.resolve(..., meta=meta, fresh=True) entry point.
    Raises SeatError(EXIT_UNKNOWN) on UNKNOWN, or Refused on terminal non-live / unheld / sealed / conflict."""
    from engine.seats import ResolveStatus
    h = (handle or "").strip().strip("`'\"")
    if not h:
        raise Refused("give a target handle or session id")
    seats, meta, close = _open_resolver()
    try:
        resolved = seats.resolve(h, meta=meta, fresh=True)
    finally:
        close()
    if resolved.status == ResolveStatus.LIVE and resolved.session:
        return resolved
    if resolved.status == ResolveStatus.UNKNOWN:
        raise SeatError(f"❓ UNKNOWN: {h}: {resolved.reason or 'target could not be resolved'}", EXIT_UNKNOWN)
    raw = h[len("session:"):].strip() if h.lower().startswith("session:") else h
    if raw.startswith(("cc-", "agy-", "ses_")):
        gone = gone_refusal(raw)
        if gone:
            raise Refused(gone)
    why = resolved.reason or resolved.status.value
    raise Refused(f"{h}: {why}")


def _how_for_resolved(res) -> str:
    if res.redirect:
        return res.redirect
    if res.kind == "role":
        return f"the {res.role} ({res.holder.title})" if res.holder else f"the {res.role}"
    if res.kind == "socket":
        return f"the current live session on {res.socket}"
    if res.kind == "program":
        return f"the current Conductor of {res.program}"
    return ""


# @beacon[
#   id=oc_ask@resolve,
#   slice_labels=opc-basic,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=Resolves oc.sh ask targets through the single unified Seats.resolve(..., meta=meta, fresh=True) engine resolver across roles, manager, programs, sockets, and session/page records; redirects retired standing holders and superseded workers visibly and refuses terminal non-live or UNKNOWN targets.,
# ]
def resolve(handle: str) -> tuple[str, str, str | None, str | None]:
    """→ (session id, how it was found, the socket named, the program root named), via unified Seats.resolve."""
    res = _resolve_full(handle)
    return res.session, _how_for_resolved(res), res.socket, res.program


_DEFAULT_RESOLVE = resolve


def _resolve_target(handle: str):
    """Resolve an ask target via unified _resolve_full, preserving test monkeypatches on oc_ask.resolve."""
    if resolve is _DEFAULT_RESOLVE:
        return _resolve_full(handle)
    sid, how, sock, prog = resolve(handle)
    from engine.seats import ResolveStatus, address as addr_mod
    return addr_mod.Resolved(
        handle, "program" if prog else "socket" if sock else "session",
        target=prog or sock or sid, status=ResolveStatus.LIVE, session=sid,
        canonical=f"program:{prog}" if prog else f"socket:{sock}" if sock else f"session:{sid}",
        program=prog, socket=sock,
        redirect_note=how if any(tok in (how or "") for tok in ("→", "routed", "held by")) else None,
    )


# ----------------------------------------------------------------------------- Claude Code

def question_stamp(asking: dict | None) -> dict:
    """The question's send stamp (contract [ap:CLOD2S] §1c): kind question, sent by the asker (its identity, already
    read); at most one ⚠️ line, never a refusal."""
    import oc_stamp
    sender, sender_kind = oc_stamp.sender_of(asking)
    stamp, warnings = oc_stamp.send_stamp(kind="question", sender=sender, sender_kind=sender_kind)
    if line := oc_stamp.warning_line(warnings, "send stamp"):
        print(line, flush=True)
    return stamp


def waited(state: str, seconds: float, laps: int) -> str:
    """The state at send, with how long --when-idle waited for the turn to close (nothing when it did not wait)."""
    return f"{state} (after {seconds:.0f}s of --when-idle)" if laps else state


def send_claude(host, eid: str, message: str, *, deadline: float, when_idle: float = 0.0, clock=time.monotonic,
                sleep=time.sleep, stamp: dict | None = None, check_context=None, attach=None,
                revalidate=None, on_retarget=None):
    """Send the question ONCE, never into a turn in progress → (receipt uuid, state at send, record, notes).
    The steer path's gate (oc_steer.claude_gate) decides: `open` (idle, or its own turn closed while background tasks
    run) or `resume` (its process ended) sends; anything else (its own turn open, an input pending, starting, closing,
    a recovery's `continue` or a native retry in flight) is busy: refused at once (Busy), or with `when_idle` looked at
    again every POLL seconds for up to that long, within the deadline. On a host advertising send_only_if_idle both
    sends pass only_if_idle (the host refuses atomically, SeatBusy, and writes the question with priority "later"); an
    older host gets the ordinary Send behind this client-side gate. A turn that begins between the look and the send
    is refused with nothing delivered, and counts as busy. `check_context(record)` (the context guard) runs once,
    before the first send. `attach` (QuestionDigest.prepare) gives the message actually sent, immediately before the
    send, for a Conductor record its program's digest inside it. `stamp` rides on whichever send it takes when the host
    takes it. `revalidate` re-resolves logical targets across `--when-idle` laps and right before admission so a
    handover/retirement never receives a send on the superseded instance. Raises Refused, Busy or SeatError; a
    delivered message is never sent twice."""
    notes: list[str] = []
    only = oc_claude.host_sends_only_if_idle(host)
    t0 = clock()
    until = min(deadline, t0 + max(0.0, when_idle))
    record = host.call("state", execution_id=eid, wait=True)
    first, reason, turn, checked, laps = record, "", True, False, 0

    def _recheck():
        nonlocal eid, record, first, checked
        if revalidate is None:
            return False
        fresh_res = revalidate()
        if fresh_res.session == eid:
            return False
        note = fresh_res.redirect or f"target changed while waiting: {eid} → {fresh_res.session}"
        notes.append(note)
        print(f"↪️  {note}", flush=True)
        if not fresh_res.session.startswith("cc-"):
            raise _TargetMoved(fresh_res)
        eid = fresh_res.session
        if on_retarget is not None:
            on_retarget(fresh_res)
        record = host.call("state", execution_id=eid, wait=False)
        first = record or first
        checked = False
        return True

    while True:
        if record is not None:
            if record.get('archived'):
                raise Refused(gone_refusal(eid, record))
            verdict, reason = oc_steer.claude_gate(record, oc_steer.claude_recovery(host, eid, record),
                                                   steers=oc_claude.host_steers(host),
                                                   records_escalations=oc_claude.host_records_escalations(host))
            if verdict == "refuse" and record.get("role") == "Manager":
                raise Refused(f"{eid} is a Manager conversation, which `oc.sh ask` never asks: {MANAGER_HINT}")
            if verdict == "refuse":
                raise Refused(f"{eid}: {reason}")
            turn = verdict == "steer"   # `steer`: its own turn is open; `wait`: starting, closing, a recovery or retry
            if verdict in ("open", "resume"):
                if laps > 0 and _recheck():
                    continue
                if check_context and not checked:
                    check_context(record)
                    checked = True
                text = attach(message, conductor=record.get("role") == "conductor",
                              program=record.get("program")) if attach else message
                try:
                    if verdict == "open" and oc_backend.seat_busy({**record, "pending_recovery": None}):
                        receipt = oc_steer.claude_send(host, eid, "open", record, text, out=notes.append,
                                                       stamp=stamp, **({"only_if_idle": True} if only else {}))
                        return (receipt["message_uuid"], waited("waiting in background", clock() - t0, laps), record,
                                notes)
                    sent = oc_claude.follow_up(eid, text, host=host, force=True, out=notes.append,
                                               ready_budget=max(60.0, deadline - clock()), stamp=stamp,
                                               **({"only_if_idle": True} if only else {}))
                    state = "idle" + (", its process had ended: resumed" if sent["resumed"] else "")
                    return sent["message_uuid"], waited(state, clock() - t0, laps), record, notes
                except SeatError as e:
                    from claude_headless.errors import BUSY_CODES
                    if e.lost or not (isinstance(e, SeatBusy) or e.code in BUSY_CODES or e.exit_code == EXIT_RUNNING):
                        raise
                    # Nothing was delivered: a turn began between the look and the send. Busy, like any open turn.
                    reason, turn = str(e).splitlines()[0][:200], True
        if clock() >= until:
            info = record or first or {}
            raise Busy(eid, reason, turn, program=info.get("program"), conductor=info.get("role") == "conductor")
        sleep(POLL)
        laps += 1
        if _recheck():
            continue
        try:
            record = host.call("state", execution_id=eid, wait=False) or first
        except SeatError as e:
            record, reason, turn = None, f"the Claude host does not answer ({str(e).splitlines()[0][:160]})", False


# @beacon[
#   id=oc_ask@claude_answer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The window rule on Claude, one look at the question's receipt: the question's turn (it opened it; a legacy mid-turn steer receipt, the turn it landed in) ends at the receipt's result, and the answer is every reply text of the window (turn_answer: the transcript's texts after the question's own message, a background-task notification being a step, up to the receipt's result, the result last; the result alone when the transcript holds nothing more), labelled by combined. No first-reply rule. How that turn ended is seat_turn.turn_end's, given the receipt (that input's turn, nothing read): ended on an error or without a reply → attention; never resends.,
# ]
def claude_answer(eid: str, receipt: dict, read_messages, mid: str | None = None) -> tuple[str, str] | None:
    """One look → ("answered", text) · ("attention", why) · None (the turn on the question is still open)."""
    status = receipt.get("status")
    if status in ENDED or oc_claude.released(receipt):
        return "attention", f"the question's receipt is {status} before any reply (it was not resent)"
    if not receipt.get("completed"):
        return None
    turn = seat_turn.turn_end(eid, receipt=receipt)   # the question's own turn: its receipt, never a wake-up's
    if turn.phase != "done":                          # failed or interrupted alike: no answer came
        return "attention", "; ".join(turn.reasons)
    text = str((turn.evidence.get("result") or {}).get("result") or "").strip()
    answer = turn_answer(read_messages, mid or receipt.get("message_uuid"), text)
    return ("answered", answer) if answer else ("attention", "its turn ended with no text in chat")


def cut_window(after: list[dict]) -> tuple[list[dict], str | None]:
    """The question's window out of the messages after it, oldest first: up to the end of the turn it opened
    (OpenCode's idle marker) or the next genuine prompt or steer (`user`), whichever comes first → (window, how it
    ended: "idle" · "prompt" · None while it is open). A tool result or a background-task notification (`synthetic`)
    inside it is a step, never a boundary (the boom's round rule, oc_view_reports.rounds)."""
    for n, m in enumerate(after):
        if msg_type(m) in ("user", "idle"):
            return after[:n], "idle" if msg_type(m) == "idle" else "prompt"
    return list(after), None


def window_of(messages: list[dict], mid: str | None) -> list[dict] | None:
    """The question's window (cut_window) out of an oldest-first history, from the question's own message (by id);
    None while the question is not there (yet)."""
    start = next((n for n, m in enumerate(messages) if mid and m.get("id") == mid), None)
    return None if start is None else cut_window(messages[start + 1:])[0]


def turn_texts(messages: list[dict], mid: str | None) -> list[str]:
    """Every assistant reply text in the question's window (window_of), oldest first: the agent's whole turn on it,
    through any notification inside it. Thinking and tool output are not text. [] if the question is not there (yet)."""
    return [msg_text(m).strip() for m in window_of(messages, mid) or []
            if msg_type(m) == "assistant" and msg_text(m).strip()]


def window_steps(window: list[dict]) -> tuple[list[dict], bool]:
    """The answer checker's view of a window → (steps, notification_seen): each reply text numbered as turn_texts
    numbers it ({"kind": "reply", "index", "text"}), and what came between (a tool call, a notification)."""
    steps, seen = [], False
    for m in window:
        kind = msg_type(m)
        if kind == "assistant":
            text = msg_text(m).strip()
            if text:
                steps.append({"kind": "reply", "index": sum(s["kind"] == "reply" for s in steps), "text": text})
            if msg_tools(m):
                steps.append({"kind": "tool"})
        elif kind == "synthetic":
            seen = True
            steps.append({"kind": "notification", "text": " ".join(msg_text(m).split())[:300]})
    return steps, seen


# @beacon[
#   id=oc_ask@combined,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one labelling of an answer's assistant messages, for `ask` and the boom's answering adapter (contract [ap:547BDB] §4): one text as it is; several each under a label line and a blank line, *assistant message 0*, *assistant message 1*, …, the last *assistant message final*, separated by a blank line.,
# ]
def combined(texts: list[str]) -> str:
    """Every assistant message of an answer as one text, oldest first: a single text as it is; several each preceded
    by a label line and a blank line, `*assistant message 0*`, `*assistant message 1*`, …, the last
    `*assistant message final*`, the texts separated by a blank line. Blank texts are dropped."""
    texts = [t.strip() for t in texts if t and t.strip()]
    if len(texts) <= 1:
        return texts[0] if texts else ""
    labels = [f"*assistant message {n}*" for n in range(len(texts) - 1)] + ["*assistant message final*"]
    return "\n\n".join(f"{label}\n\n{text}" for label, text in zip(labels, texts))


# ----------------------------------------------------------------------------- the answer checker and the context guard

def check_choice(value: str | None) -> tuple[str, str]:
    """Explicit value and environment precede the crunch checker choice; retain Refused for bad choices."""
    from claude_crunch import sealed_model
    from oc_view_summary import sealed_choice
    text = value or os.environ.get("OC_ASK_CHECK_MODEL") or sealed_model("checker", CHECK_MODEL)
    try:
        return sealed_choice(text, "xhigh")
    except ValueError as error:
        from claude_crunch import policy
        if policy().get("sealed_opencode") is not True:
            raise Refused(f"--check-model {text!r} is not a Claude model id with a Claude Code level (MODEL[:EFFORT], "
                          f"for example {CHECK_MODEL}): the answer checker runs on Max only") from None
        raise Refused(f"--check-model {text!r}: {error}") from None


def checker_gate(opened_turn: bool | None, notification_seen: bool) -> bool:
    """Whether the answer checker may look at an open window ([ap:GMOCN3] §9.4): the question may have landed in a
    running turn (opened_turn false, or unknown on an older host), or a notification arrived inside the window."""
    return (opened_turn is not True
            or notification_seen)  # Dan's open question 1 ([ap:FQ7MAY] *Left for you*): delete this term for his raced case only


# @beacon[
#   id=oc_ask@check_answer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Select whether the numbered reply window answers the question through the shared one-shot writer on the selected model; retain the existing raced and notified context and return only waiting or valid existing reply numbers.,
# ]
def check_answer(question: str, steps: list[dict], *, model: str, effort: str, write=None, raced: bool = False,
                 notified: bool = False, limit: float | None = None) -> dict:
    """Has the agent finished answering? `steps` are window_steps' (each reply numbered, a tool call or a notification
    between) → {"verdict": "waiting"} · {"verdict": "answered", "messages": [the reply numbers, in order]}. The model
    selects, never writes; a reply that cannot be read, or names no reply that exists, is "waiting". `write` is the
    sealed writer (default the boom's, oc_view_summary._writer().write); its errors propagate."""
    import oc_view_summary
    parts = [CHECK_PROMPT.format(raced=CHECK_RACED if raced else "", notified=CHECK_NOTIFIED if notified else ""),
             "### The question\n" + (question or "").strip()]
    for step in steps:
        parts.append(f"### Reply {step['index']}\n{step['text']}" if step["kind"] == "reply" else "[tool call]"
                     if step["kind"] == "tool" else f"[notification: {step.get('text') or 'a background task ended'}]")
    prompt = "\n\n".join(parts)
    reply = (write or oc_view_summary._writer().write)(CHECK_SYSTEM, prompt, model, effort,
                                                         limit=limit or oc_view_summary.call_limit(prompt, effort))
    match = re.search(r"\{.*\}", str((reply or {}).get("text") or ""), re.S)
    try:
        verdict = json.loads(match.group(0)) if match else None
    except ValueError:
        verdict = None
    replies = {s["index"] for s in steps if s["kind"] == "reply"}
    chosen = verdict.get("messages") if isinstance(verdict, dict) and verdict.get("verdict") == "answered" else None
    if isinstance(chosen, list) and chosen and all(type(i) is int and i in replies for i in chosen):
        return {"verdict": "answered", "messages": sorted(set(chosen))}
    return {"verdict": "waiting"}


def checked_answer(check: dict | None, read_window, opened_turn: bool | None, *, wall=time.time,
                   room: float = float("inf"), out=print) -> str | None:
    """--check-answer's look inside one wait: due CHECK_EVERY seconds after the send (`check["sent_at"]`, the ledger's)
    and every CHECK_EVERY after (`check["slot"]` keeps the rhythm across this call's looks), on an open window
    (`read_window()`, read only when due), and only through checker_gate. → the answer it names: exactly those replies,
    relabelled by combined, with the line pointing at the agent's later messages (`check["later"]`, the --wait-on);
    None to keep waiting (not due, gated, waiting, unreadable, a failed call, or under 20 s left before --max)."""
    if not check:
        return None
    slot = int((wall() - check["sent_at"]) // CHECK_EVERY)
    if slot < 1 or slot <= check.get("slot", 0) or room < 20:
        return None
    check["slot"] = slot
    try:
        window = read_window()
    except Exception:  # noqa: BLE001 - an unreadable history only postpones the look
        window = None
    steps, seen = window_steps(window or [])
    texts = [s["text"] for s in steps if s["kind"] == "reply"]
    if not texts or not checker_gate(opened_turn, seen):
        return None
    import oc_view_summary
    try:
        verdict = check_answer(check["question"], steps, model=check["model"], effort=check["effort"],
                               write=check.get("write"), raced=opened_turn is False, notified=seen,
                               limit=min(room, oc_view_summary.call_limit(json.dumps(steps), check["effort"])))
    except Exception as e:  # noqa: BLE001 - the checker only shortens a wait; --max stays the backstop
        if not check.get("failed"):
            out(f"⚠️ the answer checker did not run ({str(e).splitlines()[0][:160] if str(e) else type(e).__name__}); "
                "still waiting for the turn to end")
        check["failed"] = True
        return None
    if verdict.get("verdict") != "answered":
        return None
    return (combined([texts[i] for i in verdict["messages"]]) + "\n\n*the agent was still working when this was "
            f"taken; its later messages: `{check['later']}`*")


# @beacon[
#   id=opc@ask_context_reading,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Builds the existing question guard reading from measured usage and session identity across a stored card/1.context for BOTH Claude and Neon, the legacy host-fresh reports, and OpenCode (Neon 498,303-token planning reference, preparing at context_target/90%, strong landing at 95%, no 65% cutoff); Conductors use their own target and launch overrides remain authoritative.,
# ]
def context_reading(*, report: dict | None = None, messages: list[dict] | None = None,
                    model: dict | None = None, session: dict | None = None) -> dict | None:
    """The target's measured context, the measure context_status uses → {"used", "window", "handoff", "land_by"}, or
    None when unknown. A stored card/1.context (``source`` ``claude_host`` or ``neon_host``): its measured
    ``occupancy_tokens`` against its positive ``window_tokens`` (Neon without one falls back to its planning reference,
    never a Claude window), an unknown state or a bad used count reading None. Claude: the host's context report
    (oc_claude.context_report). Antigravity: the host's context report (occupancy against Neon's 498,303-token
    planning_reference, preparing at context_target/90%, strong landing at 95% — no 65% cutoff). OpenCode: its last
    completed assistant message's tokens (oc_seat.seat_context) against oc_common.context_profile, the window from the
    catalog.
    Conductors use their effective role target for both existing guard lines, never a lower worker land-by.
    Primary and worker defaults retain the handoff/land-by pair; a launch target takes precedence."""
    from oc_common import context_role
    if isinstance(report, dict) and report.get("source") in ("claude_host", "neon_host"):
        # P3b §6.6.3 / rev 3 A1: the ONE stored card/1.context, for BOTH host runtimes, tested before the legacy
        # host-fresh forms. No ``ok`` or ``occupancy`` is required; an unknown state or a bad used count is unread.
        if report.get("state") != "measured":
            return None
        used = report.get("occupancy_tokens")
        if type(used) is not int or used < 0:
            return None
        if report["source"] == "neon_host":
            raw_window = report.get("window_tokens")
            if type(raw_window) is int and raw_window > 0:
                window = raw_window
            else:
                ref = report.get("planning_reference")
                window = ref.get("tokens") if isinstance(ref, dict) else (ref if type(ref) is int else None)
                if type(window) is not int or window <= 0:
                    window = 498303
            advisory = report.get("advisory") if isinstance(report.get("advisory"), dict) else {}
            prep = advisory.get("preparation_fraction")
            if type(prep) not in (int, float) or isinstance(prep, bool) or not 0 < float(prep) <= 1:
                prep = 0.90
            strong = advisory.get("strong_landing_fraction")
            if type(strong) not in (int, float) or isinstance(strong, bool) or not 0 < float(strong) <= 1:
                strong = 0.95
            raw_target = advisory.get("target_fraction")
            if raw_target is None:
                raw_target = (session or {}).get("context_target")
            try:
                target = float(raw_target) if raw_target is not None else float(prep)
                if not 0 < target <= 1:
                    target = float(prep)
            except (TypeError, ValueError):
                target = float(prep)
            return {"used": used, "window": window, "handoff": target, "land_by": max(target, float(strong))}
        window = report.get("window_tokens")
        if type(window) is not int or window <= 0:      # a Claude card without a positive window is unread
            return None
        role = report.get("profile_role") or context_role(session or report or {})
        profile = report.get("profile") or context_profile(str(report.get("model") or ""))
    else:
        is_agy = (report is not None and (
            report.get("backend") == "antigravity"
            or "planning_reference" in report
            or oc_backend.is_agy_handle((session or {}).get("execution_id"))
        ))
        if is_agy:
            if not report.get("ok"):
                return None
            used = report.get("occupancy")
            if type(used) is not int or used < 0:
                return None
            ref = report.get("planning_reference")
            window = ref.get("tokens") if isinstance(ref, dict) else (ref if type(ref) is int else None)
            if type(window) is not int or window <= 0:
                window = 498303
            advisory = report.get("advisory") if isinstance(report.get("advisory"), dict) else {}
            prep = advisory.get("preparation_fraction")
            if type(prep) not in (int, float) or not 0 < float(prep) <= 1:
                prep = 0.90
            strong = advisory.get("strong_landing_fraction")
            if type(strong) not in (int, float) or not 0 < float(strong) <= 1:
                strong = 0.95
            raw_target = advisory.get("target_fraction")
            if raw_target is None:
                raw_target = (session or {}).get("context_target")
            try:
                target = float(raw_target) if raw_target is not None else float(prep)
                if not 0 < target <= 1:
                    target = float(prep)
            except (TypeError, ValueError):
                target = float(prep)
            return {"used": used, "window": window, "handoff": target, "land_by": max(target, float(strong))}
        role = (report or {}).get("profile_role") or context_role(session or report or {})
        if report is not None:
            window, used = report.get("window_tokens"), report.get("occupancy_tokens")
            if not report.get("ok") or type(window) is not int or window <= 0 or type(used) is not int:
                return None
            profile = report.get("profile") or context_profile(str(report.get("model") or ""))
        else:
            import oc_seat
            mid, provider = (model or {}).get("id"), (model or {}).get("providerID")
            if not mid:
                return None
            used, window, _ = oc_seat.seat_context(messages or [], mid, provider_id=provider)
            if not used:
                return None
            profile = context_profile(mid)
    raw_target = ((report or {}).get("target") or {}).get("fraction")
    if raw_target is None:
        raw_target = (session or {}).get("context_target", ((session or {}).get("metadata") or {}).get("context_target"))
    try:
        override = float(raw_target)
        if not 0 < override <= 1:
            override = None
    except (TypeError, ValueError):
        override = None
    handoff = profile_target(profile, window, worker=False)
    land_by = profile_target(profile, window, worker=True)
    if role == "conductor":
        handoff = land_by = override if override is not None else profile_target(profile, window, role=role)
    elif override is not None:
        if role == "worker":
            land_by = override
        else:
            handoff, land_by = override, max(override, land_by)
    return {"used": used, "window": window, "handoff": handoff, "land_by": land_by}


# @beacon[
#   id=oc_ask@context_guard,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The existing question guard uses context_reading role-aware lines; warns at handoff and refuses at land-by unless --force-context while unknown usage never refuses and Conductors never inherit a lower worker cutoff.,
# ]
def context_guard(sid: str, reading: dict | None, *, force: bool = False, out=print) -> None:
    """At or above the target's land-by fraction: Refused (exit 4), with Dan's remedy, unless `force` (--force-context)
    says ask anyway; at or above its handoff fraction: one ⚠️ line, and the question goes. An answer cut off mid-turn is
    what this protects against. An unknown reading (context_reading None) is no reason to refuse."""
    if not reading:
        return
    fraction = reading["used"] / reading["window"]
    at = f"{sid} is at {fraction:.0%} of its window"
    if fraction >= reading["land_by"] and not force:
        raise Refused(f"{at}, past its land-by line ({reading['land_by']:.0%})", after=[
            "   An answer could be cut off mid-turn. Dan's remedy: curate what matters from it with the Manager and "
            "begin a new quick worker; for a program's agent, read its history instead "
            f"(`oc.sh peek --sid {sid} --index`). --force-context asks it anyway."])
    if fraction >= reading["handoff"]:
        out(f"⚠️ {at} ({reading['used']:,} of {reading['window']:,} tokens), at or past its handoff line "
            f"({reading['handoff']:.0%})" + (": --force-context asks it anyway" if fraction >= reading["land_by"]
                                             else ": asking anyway"))


def turn_answer(read_messages, mid: str | None, final: str) -> str:
    """A Claude own-turn answer: the transcript's reply texts of the question's turn, cut at the receipt's result
    (`final`, the turn's last text), with the result last. The transcript may trail the receipt (the result is
    appended) or be unreadable (the result alone): it adds to the result, never replaces it."""
    try:
        texts = turn_texts(read_messages(), mid) if mid else []
    except Exception:  # noqa: BLE001 - the transcript only completes the answer; the result stands without it
        texts = []
    keys = [t.strip() for t in texts]
    if final and final in keys:
        texts = texts[:len(keys) - 1 - keys[::-1].index(final)]   # the texts before the result
    return combined(texts + ([final] if final else []))


def opened_of(receipt: dict) -> bool | None:
    """Whether the question opened its own turn, as its receipt says: the only-if-idle Send's opened_turn (None until
    known, and on an older host's receipt, which never carries it); False for a legacy mid-turn steer receipt."""
    return False if receipt.get("kind") == "steer" else receipt.get("opened_turn")


def wait_claude(host, eid: str, mid: str, *, deadline: float, clock=time.monotonic, sleep=time.sleep,
                read_messages=None, check: dict | None = None, wall=time.time, out=print,
                on_opened=None) -> tuple[str, str]:
    """Look at the question's receipt (one fast host attempt each) until claude_answer decides, the answer checker
    (`check`, checked_answer) names the answer, or the deadline → ("answered", text) · ("attention" | "not yet" |
    "unknown", why). `on_opened(value)` hears the receipt's opened_turn once it is known (the ledger keeps it)."""
    read_messages = read_messages or (lambda: oc_claude_view.messages(eid))
    receipt = {}
    while True:
        gap, got = None, None
        try:
            receipt = host.call("receipt", execution_id=eid, message_uuid=mid, wait=False) or {}
            got = claude_answer(eid, receipt, read_messages, mid)
        except (SeatError, RuntimeError, OSError) as e:
            gap = str(e).splitlines()[0][:200]
        opened = opened_of(receipt)
        if on_opened and opened is not None:
            on_opened(opened)
        if got:
            return got
        if receipt and not gap:
            text = checked_answer(check, lambda: window_of(read_messages(), mid), opened, wall=wall,
                                  room=deadline - clock(), out=out)
            if text:
                return "answered", text
        if clock() >= deadline:
            if gap:
                return "unknown", f"the question was sent, but its receipt cannot be read now ({gap})"
            if receipt.get("kind") == "steer" and not receipt.get("delivered"):
                return "not yet", "queued, not yet delivered: it lands when its running command finishes"
            if receipt.get("kind") == "steer":
                return "not yet", "delivered into a running turn, which is still running"
            return "not yet", "its turn on the question is still running"
        sleep(POLL)


# ----------------------------------------------------------------------------- Antigravity (Neon)

AGY_ENDED = ("consumption_unknown", "not admitted", "never written", "uncertain", "cancelled", "stale", "withheld")


def _agy_call(host, operation: str, *, wait: bool | None = None, **params):
    """Call an Antigravity host operation, applying wait=False fast-observer policy on real HostConnections
    without breaking strict-param mock hosts."""
    if wait is not None and isinstance(host, oc_backend.HostConnection):
        return host.call("antigravity", operation=operation, wait=wait, **params)
    return oc_agy.call(host, operation, **params)


def agy_describe(record: dict) -> str:
    return oc_steer._agy_describe(record)


def agy_context_report(host, eid: str, record: dict) -> dict | None:
    """Read the host's Antigravity context report; fall back to record['context'] when already embedded."""
    try:
        report = _agy_call(host, "context", execution_id=eid, generation=record.get("generation"))
        if isinstance(report, dict):
            return report
    except SeatError:
        pass
    embedded = record.get("context")
    return embedded if isinstance(embedded, dict) else None


def agy_context_line(host, eid: str, record: dict) -> str:
    report = agy_context_report(host, eid, record)
    reading = context_reading(report=report, session=record) if report else None
    if not reading:
        return ""
    used, window = reading["used"], reading["window"]
    return f"context: {used:,} / {window:,} ({used / window:.0%})"


# @beacon[
#   id=oc_ask@send_agy,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Send one question to a live Antigravity (Neon) session with only_if_idle=True, --when-idle polling with pre-admission target revalidation across handover, Neon context guard, and typed SendBusy -> BusyRefused; never resends on a lost reply.,
# ]
def send_agy(host, eid: str, message: str, *, deadline: float, when_idle: float = 0.0, clock=time.monotonic,
             sleep=time.sleep, stamp: dict | None = None, check_context=None, attach=None,
             revalidate=None, on_retarget=None):
    """Send the question ONCE to a live Antigravity session with only_if_idle=True, never into a turn in progress ->
    (message_uuid, state at send, record, notes). Uses oc_steer.agy_gate and oc_agy.deliver(..., only_if_idle=True);
    a typed SendBusy refusal becomes Busy (turn=True -> BusyRefused) when --when-idle expires or is 0. `attach`
    (QuestionDigest.prepare) gives the message actually sent, immediately before the send. `revalidate` re-resolves
    logical targets across --when-idle waits and right before admission.
    Raises Refused, Busy or SeatError; a delivered message is never sent twice."""
    notes: list[str] = []
    if not oc_agy.supports_only_if_idle(host):
        raise Refused(f"{eid}: the running Antigravity host does not yet advertise only_if_idle send "
                      "(Piece C host activation pending)")
    t0 = clock()
    until = min(deadline, t0 + max(0.0, when_idle))
    record = oc_agy.state(host, eid)
    if record is None:
        raise Refused(f"no Antigravity host session {eid}")
    first, reason, turn, checked, laps = record, "", True, False, 0

    def _recheck():
        nonlocal eid, record, first, checked
        if revalidate is None:
            return False
        fresh_res = revalidate()
        if fresh_res.session == eid:
            return False
        note = fresh_res.redirect or f"target changed while waiting: {eid} → {fresh_res.session}"
        notes.append(note)
        print(f"↪️  {note}", flush=True)
        if not fresh_res.session.startswith("agy-"):
            raise _TargetMoved(fresh_res)
        eid = fresh_res.session
        if on_retarget is not None:
            on_retarget(fresh_res)
        record = oc_agy.state(host, eid)
        if record is None:
            raise Refused(f"no Antigravity host session {eid}")
        first = record
        checked = False
        return True

    while True:
        if record is not None:
            verdict, reason = oc_steer.agy_gate(record)
            if verdict == "refuse" and record.get("role") == "Manager":
                raise Refused(f"{eid} is a Manager conversation, which `oc.sh ask` never asks: {MANAGER_HINT}")
            if verdict == "refuse":
                raise Refused(f"{eid}: {reason}")
            turn = verdict == "wait" and reason.startswith(("own_turn", "pending_input", "wake_due", "retry"))
            if verdict == "open":
                if laps > 0 and _recheck():
                    continue
                if check_context and not checked:
                    check_context(record)
                    checked = True
                mid = str(uuid.uuid4())
                text = attach(message, conductor=oc_steer._is_agy_conductor(record),
                              program=record.get("program")) if attach else message
                try:
                    receipt = oc_agy.deliver(host, eid, record["generation"], text, mid, stamp=stamp,
                                             only_if_idle=True)
                    from claude_headless import antigravity
                    base = "waiting in background" if antigravity.has_background_work(record) else "idle"
                    return receipt["message_uuid"], waited(base, clock() - t0, laps), record, notes
                except SeatError as e:
                    from claude_headless.errors import BUSY_CODES
                    if e.lost or not (isinstance(e, SeatBusy) or e.code in BUSY_CODES or e.exit_code == EXIT_RUNNING):
                        raise
                    # Nothing was delivered: atomic SendBusy refusal -> BusyRefused once --when-idle expires.
                    reason = oc_steer._agy_busy_detail(e)
                    turn = True
        if clock() >= until:
            info = record or first or {}
            raise Busy(eid, reason, turn, program=info.get("program"),
                       conductor=oc_steer._is_agy_conductor(info))
        sleep(POLL)
        laps += 1
        if _recheck():
            continue
        try:
            raw = _agy_call(host, "state", wait=False, execution_id=eid)
            if raw is not None and (not isinstance(raw, dict) or raw.get("execution_id") != eid):
                raise SeatError(f"❓ {eid}: host state has an unmatched identity", EXIT_UNKNOWN)
            record = raw or first
        except SeatError as e:
            record, reason, turn = None, f"the Antigravity host does not answer ({str(e).splitlines()[0][:160]})", False


# @beacon[
#   id=oc_ask@agy_answer,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Evaluate one Antigravity question receipt and read its reply exclusively through oc_agy.turn_reply (committed host Store PLANNER_RESPONSE rows; never reads ~/.gemini directly), returning at CF-32 Stop(fullyIdle=False) own_turn_stopped and bounding steps by own_turn_stop_step + 1 even after a later wake turn.,
# ]
def agy_answer(host, eid: str, receipt: dict, mid: str, *, record: dict | None = None) -> tuple[str, str] | None:
    """One look at an Antigravity question receipt -> ("answered", text) | ("attention", why) | None (still open).
    Reads committed assistant text exclusively through oc_agy.turn_reply (never ~/.gemini), returning once wire
    completed or CF-32 own_turn_stopped (bounded by own_turn_stop_step + 1 without concatenating a later wake)."""
    rstate = oc_agy.receipt_state(receipt)
    if rstate in AGY_ENDED or receipt.get("status") in AGY_ENDED:
        extra = receipt.get("consumption_unknown") or receipt.get("reason")
        why = f"{rstate}: {extra}" if extra else rstate
        return "attention", f"the question's receipt is {why} before any reply (it was not resent)"
    stop_step = receipt.get("own_turn_stop_step")
    if type(stop_step) is not int:
        stop_step = None
    own_stopped = bool(receipt.get("own_turn_stopped") and receipt.get("consumed") and stop_step is not None)
    if rstate == "completed" or own_stopped:
        reply = oc_agy.turn_reply(host, eid, mid)
        if not isinstance(reply, dict):
            return "attention", f"no committed turn reply found for {mid}"
        if not reply.get("completed") and not (own_stopped and reply.get("own_turn_stopped")):
            return None
        if stop_step is None:
            raw_stop = reply.get("own_turn_stop_step")
            if type(raw_stop) is int:
                stop_step = raw_stop
        steps = reply.get("steps")
        if isinstance(steps, list) and steps:
            bounded_steps = [
                s for s in steps if isinstance(s, dict)
                and (stop_step is None or type(s.get("step_index")) is not int or s["step_index"] < stop_step + 1)
            ]
            per_step = ["\n".join(t for t in (s.get("texts") or []) if isinstance(t, str) and t).strip()
                        for s in bounded_steps]
            answer = combined(per_step)
        else:
            texts = reply.get("texts")
            if isinstance(texts, list) and texts:
                answer = combined([t for t in texts if isinstance(t, str)])
            else:
                answer = str(reply.get("text") or "").strip()
        return ("answered", answer) if answer else ("attention", "its turn ended with no assistant text in committed host rows")
    if isinstance(record, dict) and record.get("owner") == "gone":
        return "attention", (f"the Antigravity process ended ({record.get('state') or 'gone'}) before completing the "
                             "question (it was not resent)")
    return None


# @beacon[
#   id=oc_ask@wait_agy,
#   slice_labels=opc-basic,opc-claude-seats,opc-host-callers,
#   kind=ast,
#   comment=Follow one stored card version while reading the question's exact receipt and committed turn_reply; no state read or timer sleep. Immediate-deadline keeper calls still inspect once, and receipt gaps retain the existing unknown answer without resending.,
# ]
def wait_agy(host, eid: str, mid: str, *, deadline: float, clock=time.monotonic,
             sleep=time.sleep) -> tuple[str, str]:
    """Follow the stored card until agy_answer decides (reading committed rows via oc_agy.turn_reply)
    or the deadline expires -> ("answered", text) | ("attention" | "not yet" | "unknown", why)."""
    receipt: dict = {}
    gap = None
    with seat_turn._watch_holds(None, host=host, clock=clock):
        for current in seat_turn.follow(eid, deadline=deadline):
            gap, got = None, None
            try:
                receipt = _agy_call(host, "receipt", wait=False, execution_id=eid, message_uuid=mid) or {}
                record = None
                if oc_agy.receipt_state(receipt) != "completed":
                    record = seat_turn.turn_end(eid, host=host, record=current).evidence.get("record")
                got = agy_answer(host, eid, receipt, mid, record=record)
            except (SeatError, RuntimeError, OSError) as e:
                gap = str(e).splitlines()[0][:200]
            if got:
                return got
    if gap:
        return "unknown", f"the question was sent, but its receipt cannot be read now ({gap})"
    rstate = oc_agy.receipt_state(receipt) if receipt else "unknown"
    return "not yet", f"its turn on the question is still running (receipt state: {rstate})"


# ----------------------------------------------------------------------------- OpenCode

def send_opencode(sid: str, message: str, *, deadline: float = float("inf"), when_idle: float = 0.0,
                  clock=time.monotonic, sleep=time.sleep, stamp: dict | None = None,
                  check_context=None, attach=None, revalidate=None, on_retarget=None) -> tuple[str, str, dict]:
    """Send the question ONCE, never into a turn in progress → (msg_ id, state at send, session). Busy = listed in
    /api/session/active (a session waiting on its own background shell is not, so it is askable): refused at once
    (Busy), or with `when_idle` looked at again every POLL seconds for up to that long, within the deadline. The send is
    delivery "queue" (OpenCode never takes it inside a running turn: it opens a turn of its own), under its own msg_ id
    chosen first (new_message_id), `stamp` in its metadata; a lost reply is read back by that id (prompt_evidence),
    never resent. `check_context(session)` (the context guard) runs before the send; `attach` (QuestionDigest.prepare)
    then gives the message actually sent (a Conductor session's: its program's digest inside it). `revalidate`
    re-resolves logical targets across `--when-idle` waits and right before admission."""
    from oc_running import is_manager_session

    def _load_session(target_sid):
        try:
            sess = oc_session(target_sid)
        except OpenCodeError as error:
            if error.status == 404:
                refusal = gone_refusal(target_sid)
                if refusal:
                    raise Refused(refusal) from None
            raise
        if is_manager_session(sess):
            raise Refused(f"{target_sid} is a Manager conversation, which `oc.sh ask` never asks: {MANAGER_HINT}")
        return sess

    session = _load_session(sid)
    t0, laps = clock(), 0
    until = min(deadline, t0 + max(0.0, when_idle))

    def _recheck():
        nonlocal sid, session
        if revalidate is None:
            return False
        fresh_res = revalidate()
        if fresh_res.session == sid:
            return False
        note = fresh_res.redirect or f"target changed while waiting: {sid} → {fresh_res.session}"
        print(f"↪️  {note}", flush=True)
        if fresh_res.session.startswith(("cc-", "agy-")):
            raise _TargetMoved(fresh_res)
        sid = fresh_res.session
        if on_retarget is not None:
            on_retarget(fresh_res)
        session = _load_session(sid)
        return True

    while True:
        ok, status = oc_status()
        if not ok or sid not in status:   # unreadable: the queue still keeps it out of any running turn
            if laps > 0 and _recheck():
                continue
            break
        if clock() >= until:
            md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
            raise Busy(sid, "working on its own turn", program=md.get("program"), conductor=md.get("kind") == "conductor")
        sleep(POLL)
        laps += 1
        _recheck()
    state = waited("idle" if ok else "status unknown (queued: it opens a turn of its own)", clock() - t0, laps)
    if check_context:
        check_context(session)
    md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    text = attach(message, conductor=md.get("kind") == "conductor", program=md.get("program")) if attach else message
    mid = new_message_id(time.time() * 1000)
    try:
        code, item = oc_prompt(sid, text, delivery="queue", id=mid, **({"metadata": {"stamp": stamp}} if stamp
                                                                        else {}))
    except OSError as error:   # the reply was lost: the question may be in; read it back by its own id
        where, _ = prompt_evidence(sid, mid)
        if where == "missing":
            raise SeatError(f"❓ UNKNOWN: the server's reply to the question was lost ({str(error)[:120]}), and {mid} "
                            f"is in neither {sid}'s history nor its inbox; the question was NOT resent",
                            EXIT_UNKNOWN) from None
        code, item = 200, {"id": mid}
    got = item.get("id") if isinstance(item, dict) else None
    if code != 200 or not got:
        raise Refused(f"the OpenCode server did not accept the question (HTTP {code}: {str(item)[:200]})")
    mid = got   # the id it was admitted under: ours (an id already admitted is the same input, never a second one)
    where, detail = confirm_prompt(sid, mid)
    if where == "missing":
        raise SeatError(f"❓ UNKNOWN: {detail}; the question was NOT resent", EXIT_UNKNOWN)
    return mid, state, session


def gone_refusal(sid, record=None):
    """Metadata-only facts for the specified gone-live refusal; an unreadable body does not hide its copy."""
    import oc_history as history
    import oc_history_settings
    settings = oc_history_settings.load()
    con, row = None, None
    try:
        con = history.open_archive(settings.archive_path, readonly=True)
        if con is not None:
            key = ('claude:' if sid.startswith('cc-') else 'antigravity:' if sid.startswith('agy-') else 'opencode:') + sid
            row = next((r for r in history.conversation_rows(con) if r['key'] == key), None)
    except Exception:
        pass  # Preserve today's error for OpenCode when History cannot establish this key.
    finally:
        if con is not None:
            con.close()
    if row is None and not (record or {}).get('archived'):
        return None
    if row is not None:
        when = ('trimmed on ' + oc_claude_view._date(row['pruned_at']) if row['pruned_at'] else
                'not trimmed, but its live copy is missing')
        remains = ("History's reduced copy and its full original remain" if history.original_path(settings, row).is_file()
                   else "History's reduced copy remains; full original: none")
    else:
        archived = record.get('archived')
        when = 'trimmed on ' + oc_claude_view._date(archived.get('at')) if isinstance(archived, dict) else 'trimmed'
        remains = 'History availability and its full original could not be confirmed'
    return (f'{sid} is no longer live: {when}; {remains}, and a question cannot reach them. '
            f'Read it: oc.sh peek --sid {sid} --index')


def history_answer(sid, mid):
    """A re-wait's native question id and first non-blank assistant text; CF-06 stays unchanged."""
    try:
        read = oc_claude_view.conversation(sid)
    except oc_claude_view.CopyUnavailable as error:
        return 'attention', str(error), '', "History's reduced copy unavailable"
    label = read['copy']
    if label == 'History':
        row = read['row']
        label = "History's reduced copy (" + ('trimmed ' + oc_claude_view._date(row['pruned_at'])
                    if row['pruned_at'] else 'not live') + ')'
    messages = read['messages']
    for n, message in enumerate(messages):
        if message.get('id') == mid:
            question = question_of(msg_text(message))
            answer = next((m for m in messages[n + 1:] if msg_type(m) == 'assistant' and msg_text(m).strip()), None)
            if answer:
                return 'answered', msg_text(answer).strip(), question, label
            return 'attention', f'{label}: no reply follows question {mid}', question, label
    return 'attention', f'{label}: question {mid} is not in that copy', '', label


def opencode_after(sid: str, mid: str) -> tuple[list[dict] | None, list[dict]]:
    """(the messages after the question, oldest first — None while it is pending in the inbox; the newest few)."""
    recent = list(reversed(oc_recent_messages(sid, n=RECENT)))
    ids = [m.get("id") for m in recent]
    if mid in ids:
        return recent[ids.index(mid) + 1:], recent
    where, _ = prompt_evidence(sid, mid)
    if where == "pending":
        return None, recent
    if where == "missing":
        raise SeatError(f"❓ UNKNOWN: {mid} is in neither {sid}'s history nor its inbox", EXIT_UNKNOWN)
    full = oc_messages(sid)                    # delivered, but further back than RECENT messages
    ids = [m.get("id") for m in full]
    return full[ids.index(mid) + 1:], recent


def wait_opencode(sid: str, mid: str, *, deadline: float, clock=time.monotonic, sleep=time.sleep,
                  check: dict | None = None, opened: bool | None = True, wall=time.time,
                  out=print) -> tuple[str, str, dict | None]:
    """Read the history after the question until its window has closed, the answer checker (`check`, checked_answer)
    names the answer, or the deadline → (verdict, text or why, the last reply message). The window (cut_window) starts
    at the question's own msg_, never at the send time, and runs to the turn's idle marker or the next prompt or steer,
    a notification inside it being a step; a history with no idle marker closes on a finished last reply while the
    session is not busy, twice. The answer is every reply text in the window, combined. `opened`: the question opened
    its own turn (the queue's promise; None for a question sent before it). Pending at the deadline is reported as a
    possible stall: never resent, never interrupted."""
    ended, recent, after, window = 0, [], None, []
    while True:
        gap = None
        try:
            after, recent = opencode_after(sid, mid)
        except SeatError:
            raise
        except Exception as e:  # noqa: BLE001 - the server is restarting or unreachable: look again
            gap = str(e)[:200]
        if after is not None and not gap:
            window, end = cut_window(after)
            said = [m for m in window if msg_type(m) == "assistant" and msg_text(m).strip()]
            last = window[-1] if window else None
            finished = end is None and bool(last and msg_type(last) == "assistant"
                                            and ((last.get("time") or {}).get("completed") or msg_error(last)))
            ok, status = oc_status() if finished else (False, {})
            ended = ended + 1 if finished and ok and sid not in status else 0
            if end or ended >= 2:   # the question's turn is over
                if said:
                    return "answered", combined([msg_text(m) for m in said]), said[-1]
                error = next((msg_error(m) for m in reversed(window) if msg_error(m)), "")
                return "attention", ("its turn ended with no reply in chat" + (f" ({error[:200]})" if error else "")), None
            text = checked_answer(check, lambda: window, opened, wall=wall, room=deadline - clock(), out=out)
            if text:
                return "answered", text, said[-1] if said else None
        if clock() >= deadline:
            if gap:
                return "unknown", f"the question was sent, but the OpenCode server does not answer ({gap})", None
            if after is None:
                newest = (recent[-1].get("time") or {}) if recent else {}
                at = newest.get("completed") or newest.get("created")
                since = time.strftime("%H:%M:%S", time.localtime(at / 1000)) if at else "?"
                return "not yet", f"queued in its inbox behind its running turn, no step boundary since {since}", None
            if any(msg_type(m) == "assistant" and msg_text(m).strip() for m in window):
                return "not yet", "replying; its turn on the question is still running", None
            return "not yet", "delivered; no reply in chat yet", None
        sleep(POLL)


# ----------------------------------------------------------------------------- printing and the record

def print_answer(text: str, sid: str, out=print) -> str | None:
    """The answer whole; above SPILL_BYTES it goes to a file and its start is printed → the file's path, or None."""
    if len(text.encode("utf-8")) <= SPILL_BYTES:
        out(text)
        return None
    SPILL_DIR.mkdir(parents=True, exist_ok=True)
    short = sid[3:11] if sid.startswith("cc-") else sid[4:12] if sid.startswith("agy-") else sid[:12]
    path = SPILL_DIR / f"answer-{short}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text(text + "\n", encoding="utf-8")
    out(text[:SPILL_HEAD])
    out(f"… [{len(text):,} characters in all: the whole answer is in {path}]")
    return str(path)


def manager_dock(who: dict | None) -> tuple[str | None, str]:
    """The asking Manager's session Dock → (uuid, where), or (None, why). A Manager, or a caller with no session id:
    the configured Manager-Session, only while it is the newest Dock; a Manager's fork: the session it was forked from
    (its stamp). Cache-only (oc_seat.receipt_dock, the fork receipts' own lookup), through the light stdlib client,
    hard-bounded by DOCK_WAIT."""
    import oc_managers
    import oc_seat
    if oc_managers.kind_of(who) in ("manager", "unknown"):
        raw, deliberate = load_config().get("manager_session"), False
    elif (who or {}).get("fork"):
        raw, deliberate = who.get("stamp"), True
    else:
        return None, "no socket"
    try:
        session = normalize_session_id(raw)
    except ValueError:
        return None, "no socket, and no Manager-Session number"

    async def find():
        async with WorkflowyHTTP() as wf:
            return await oc_seat.receipt_dock(wf, session, deliberate)
    try:
        dock = run_bounded(find, DOCK_WAIT)
    except Exception as e:  # noqa: BLE001 — a record home is never the reason a question fails
        return None, f"no socket, and Manager-Session-{session}'s Dock could not be read ({str(e)[:120]})"
    return (dock, f"Manager-Session-{session}'s Dock") if dock else (
        None, f"no socket, and no certain Manager-Session-{session} Dock")


def program_key(handle) -> str | None:
    """A program handle's comparable identity: the AP core upper-cased (`[ap:x1y2z3]` or a bare 6-character core),
    anything else (a UUID, a prefix) as given, lower-cased; None for nothing."""
    value = str(handle or "").strip().strip("`'\"")
    found = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]", value) or re.fullmatch(r"([A-Za-z0-9]{6})", value)
    return found.group(1).upper() if found else (value.lower() or None)


def asked_from_outside(who: dict | None, asked: str | None, target_sid: str | None = None) -> bool:
    """Whether the asker is outside the program it asks ([ap:NO3P6I] §2.8): a program is asked (`asked`, the program
    root named or the target session's own program) and the asker belongs to another program or to none (a Manager's
    fork, a quick worker with no program). Never a Manager's own ask, a caller with no session id (a terminal), or a
    helper asking its lead by id; an agent asking inside its own program is inside."""
    import oc_managers
    key = program_key(asked)
    if not key:
        return False
    kind = oc_managers.kind_of(who)
    if kind in ("manager", "unknown"):
        return False
    if kind == "helper" and target_sid and (who or {}).get("lead") == target_sid:
        return False
    return program_key((who or {}).get("program")) != key


def qa_home(who: dict | None, target_socket: str | None, program: str | None, *, asked: str | None = None,
            target_sid: str | None = None) -> tuple[str | None, str]:
    """Where the 💬 Q&A goes → (parent, where). An asker outside the program it asks (asked_from_outside; `asked` is
    the target's program, default `program`): in that program, the target's socket when it has one, else the
    program's 📁 Working notes (else its root); its own record gets the pointer line (write_pointer). Otherwise, as
    before: the asker's socket (a worker asking its Conductor), else a fork's own 🍴 Result, else the target's socket,
    else the asked program's 📁 Working notes (else its root), else the asker's own program's 📁 Working notes
    (else its root, for a Conductor or its fork asking a session outside any program), else the asking Manager's
    session Dock (manager_dock); (None, why) when none of them is known."""
    asked = asked or program
    if asked_from_outside(who, asked, target_sid):
        if target_socket and program_key(target_socket) != program_key(asked):
            return target_socket, f"{target_socket} (asked socket in {asked})"
        return asyncio.run(oc_steer.program_record_home(asked))
    mine = (who or {}).get("socket")
    if mine:
        return mine, f"{mine} (asker's socket)"
    result = (who or {}).get("result")
    if result:
        return result, f"{result} (fork's result)"
    if target_socket:
        return target_socket, target_socket
    if program:
        return asyncio.run(oc_steer.program_record_home(program))
    if own_program := (who or {}).get("program"):
        return asyncio.run(oc_steer.program_record_home(own_program))
    return manager_dock(who)


def ask_dir() -> Path:
    """The ledger of sent questions: one JSON file per receipt (msg_ id) naming its waiting 💬 Q&A, so whoever collects
    the answer fills that one in. OC_ASK_DIR overrides."""
    return Path(os.environ.get("OC_ASK_DIR") or Path.home() / ".local/state/opencode-companion/asks")


def ledger_path(mid: str) -> Path:
    return ask_dir() / (re.sub(r"[^A-Za-z0-9_.-]", "_", mid) + ".json")


def ledger_save(entry: dict) -> None:
    """One sent question's entry, written whole; entries older than LEDGER_DAYS go. A failed write costs only the
    fill-in: a later --wait-on then records a new Q&A, as it always did."""
    try:
        folder = ask_dir()
        folder.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - LEDGER_DAYS * 86400
        for old in folder.glob("*.json"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass
        path = ledger_path(entry["mid"])
        part = path.with_suffix(".part")
        part.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        part.replace(path)
    except OSError:
        pass


def ledger_entry(sid: str, mid: str) -> dict | None:
    """The entry this question's send wrote, with or without a Q&A (its sent_at, opened_turn, whenIdle and check), or
    None (none written, another session's, unreadable)."""
    try:
        entry = json.loads(ledger_path(mid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return entry if isinstance(entry, dict) and entry.get("sid") == sid else None


def ledger_read(sid: str, mid: str) -> dict | None:
    """The entry this question's send wrote naming its waiting 💬 Q&A, or None (no Q&A, none written, another
    session's, unreadable)."""
    entry = ledger_entry(sid, mid)
    return entry if entry and entry.get("qa") else None


def qa_name(question: str) -> str:
    words = " ".join(question.split())
    return "💬 Q&A · " + (words if len(words) <= 60 else words[:59].rsplit(" ", 1)[0] + "…")


def qa_body(name: str, sid: str, question: str, state: str, status: str, answer: str, asked_by: str | None) -> str:
    return (f"# {name}\n\n*Asked through oc_ask.py" + (f" by {asked_by}" if asked_by else "")
            + f" · session `{sid}` · was {state} · {status} · {today()}*\n\n"
            f"**Question:**\n\n{question}\n\n**Answer:**\n\n{answer}\n")


def capture(parent: str, sid: str, name: str, body: str) -> str:
    """One node under `parent` through record_steer (its tag and capture recovery) → its handle ('' when the reply
    names none). Pass qa through that shared capture path. Raises on a failed capture."""
    reply = asyncio.run(oc_steer.record_steer(parent, "", None, sid, "", "", "", worker_socket=parent,
                                              is_worker=True, name=name, body=body, record_kind="qa"))
    j = note_json(reply)
    if j and j.get("success") is False:
        raise RuntimeError(reply[:160])
    handle = (find_yaml_key(j, "ap_id") or find_yaml_key(j, "uuid") or "") if j else ""
    if isinstance(handle, str) and handle and not handle.startswith("[ap:") and len(handle) <= 8:
        handle = f"[ap:{handle}]"
    return handle if isinstance(handle, str) else ""


def edit_note(handle: str, note: str) -> None:
    """Replace one node's whole note (a waiting 💬 Q&A's, once its answer is in). Raises unless the edit says success."""
    async def run():
        async with Workflowy() as wf:
            return await wf.call("node", "edit", {"node_handle": handle, "note": note, "diff": "none"})
    acknowledged(asyncio.run(run()))


def acknowledged(reply) -> None:
    """Raise unless a Workflowy write's reply opens with `success: true`."""
    try:
        head, _ = json.JSONDecoder().raw_decode((reply or "").lstrip())
    except ValueError:
        head = None
    if not isinstance(head, dict) or head.get("success") is not True:
        raise RuntimeError(str(reply)[:160])


def append_line(handle: str, line: str) -> None:
    """Append one line to a node's note (node.append_note, a newline before it). Raises unless it says success."""
    async def run():
        async with Workflowy() as wf:
            return await wf.call("node", "append_note", {"node_handle": handle, "text": line})
    acknowledged(asyncio.run(run()))


def pointer_home(who: dict | None) -> str | None:
    """Where an outside asker's pointer line goes: a fork's own 🍴 Result, else its own socket (a worker, lead seat,
    helper or other seat); None for the inbox agent (its page is not a work record) or an asker with neither, such as
    a Conductor, whose answer footer names the Q&A instead."""
    import oc_managers
    if oc_managers.kind_of(who) == "inbox":
        return None
    return (who or {}).get("result") or (who or {}).get("socket")


def pointer_line(qa: str, asked: str, question: str) -> str:
    """`💬 Q&A [ap:…] · asked ‹program handle› · "‹the question's first words›"`."""
    return f'💬 Q&A {qa} · asked {asked} · "{qa_name(question).split(" · ", 1)[1]}"'


def write_pointer(who: dict | None, asked: str, qa: str | None, question: str) -> str:
    """An outside asker's one pointer line in its own record (pointer_home), once per Q&A → the footer's words ('' when
    there is no Q&A or no home). A failed append is one ⚠️ line and never fails the ask."""
    home = pointer_home(who)
    if not home or not qa:
        return ""
    try:
        append_line(home, pointer_line(qa, asked, question))
    except Exception as e:  # noqa: BLE001 - a pointer is never the reason a question fails
        print(f"⚠️ the 💬 Q&A pointer line could not be appended to {home} ({str(e)[:160]}); the Q&A is {qa}",
              flush=True)
        return ""
    return f" · pointer in {home}"


def recorded_handle(kept: str) -> str | None:
    """The new 💬 Q&A's handle out of record_qa's footer words (`… → [ap:…]`), or None."""
    found = re.search(r"→ (\S+)", kept or "")
    return found.group(1) if found else None


def send_entry(sid: str, mid: str, question: str, state: str, who: dict | None, asked: str,
               extra: dict | None = None) -> dict:
    """One sent question's ledger entry before any Q&A: the state at send, sent_at (the answer checker's timer) and
    `extra` (opened_turn, whenIdle, check)."""
    return {"sid": sid, "mid": mid, "asked": asked, "sent_at": time.time(), "state": state, "question": question,
            "asked_by": (who or {}).get("label"), "parent": None, "where": None, "qa": "", "pointer": None,
            "opened_turn": None, "whenIdle": 0, "check": None, **(extra or {})}


def open_qa(sid: str, mid: str, question: str, state: str, who: dict | None, socket: str | None,
            program: str | None, target_program: str | None, rewait: str, asked: str,
            extra: dict | None = None) -> dict:
    """At send: the 💬 Q&A at qa_home, marked as waiting, with its receipt and re-attach line; when a Manager asks and
    the target belongs to a program (`target_program`), a one-line pointer in the Manager's session Dock, whose
    uncurated tail never shows a program's inside; when the asker is outside the program it asks, the Q&A goes in that
    program and one pointer line in the asker's own record (write_pointer; the ledger keeps its footer words, so a
    later --wait-on never writes a second); the ledger entry (send_entry, written with or without a Q&A) → the entry.
    A failure is one ⚠️ line: the question is already sent, and the answer is then recorded when it lands, as before."""
    import oc_managers
    entry = send_entry(sid, mid, question, state, who, asked, extra)
    parent, where = qa_home(who, socket, program, asked=target_program, target_sid=sid)
    if not parent:
        ledger_save(entry)
        return entry
    name, waiting = qa_name(question), f"⏳ Not in yet: receipt `{mid}`. Re-attach: `{rewait}`"
    try:
        entry.update(parent=parent, where=where, qa=capture(parent, sid, name, qa_body(
            name, sid, question, state, "⏳ waiting for the answer", waiting, entry["asked_by"])))
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ the 💬 Q&A could not be written at send ({str(e)[:160]}); it is recorded when the answer lands",
              flush=True)
        ledger_save(entry)
        return entry
    if entry["qa"] and target_program and oc_managers.kind_of(who) == "manager":
        dock, dock_where = manager_dock(who)
        if dock and dock != parent:
            try:
                entry["pointer"] = capture(dock, sid, "💬 Q&A pointer · " + name.split(" · ", 1)[1],
                                           f"Asked `{sid}` in {target_program}: the question and its answer are in "
                                           f"{entry['qa']}, under {where}.")
                entry["pointer_where"] = dock_where
            except Exception as e:  # noqa: BLE001
                print(f"⚠️ the 💬 Q&A pointer could not be written in {dock_where} ({str(e)[:160]})", flush=True)
    if entry["qa"] and asked_from_outside(who, target_program, sid):
        entry["asker_pointer"] = write_pointer(who, target_program, entry["qa"], question)
    ledger_save(entry)
    return entry


# @beacon[
#   id=oc-ask@record_qa,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The answered 💬 Q&A (prog-steer--expand, written waiting at send): its answer filled in, or one new complete node under qa_home's parent; then frozen (MasterSpec §7.2, basis write_once) only once complete. A failed record or freeze never touches the answer; a daemon without node.freeze adds '(not frozen: …)' to the footer.,
# ]
def record_qa(socket: str | None, sid: str, question: str, answer: str, state: str, took: str, *,
              where: str | None = None, asked_by: str | None = None, copy: str = 'live', qa: str | None = None) -> str:
    """The answered `💬 Q&A · ‹first words›` → the footer's words. `qa` (written at send) has its answer filled in;
    with none, or when that edit fails, one new node under `socket` (qa_home's parent), question and answer. A failed
    record never touches the answer, which is already in hand."""
    name = qa_name(question)
    body = qa_body(name, sid, question, state, f"answered in {took} · {copy}", answer, asked_by)
    unfilled = ""
    if qa:
        try:
            edit_note(qa, body)
            return f"💬 Q&A {where or socket} → {qa}" + freeze_qa(qa)
        except Exception as e:  # noqa: BLE001
            unfilled = f" (the waiting {qa} could not be filled in: {str(e)[:120]})"
            if not socket:
                return f"⚠️ the Q&A record failed{unfilled}; the answer above is whole"
    try:
        handle = capture(socket, sid, name, body)
    except Exception as e:  # noqa: BLE001
        return f"⚠️ the Q&A record failed ({str(e)[:160]}){unfilled}; the answer above is whole"
    return (f"💬 Q&A {where or socket}" + (f" → {handle}" if handle else "") + unfilled
            + (freeze_qa(handle) if handle else ""))


def freeze_qa(handle: str) -> str:
    """MasterSpec §7.2: the answered 💬 Q&A is frozen once its answer is in (never at send, while it waits) → '' or
    ' (not frozen: …)' for the footer; the record and the answer stand either way."""
    try:
        line = asyncio.run(oc_steer.freeze_record(handle, by="oc.sh ask"))
    except Exception as e:  # noqa: BLE001
        line = f"(not frozen: {str(e)[:160]})"
    return f" {line}" if line else ""


def unanswered_qa(entry: dict, sid: str, why: str) -> bool:
    """A waiting Q&A whose question will get no reply says so (nothing was resent) → whether the edit landed."""
    name = qa_name(entry["question"])
    try:
        edit_note(entry["qa"], qa_body(name, sid, entry["question"], entry["state"], "no answer",
                                       f"⚠️ No answer: {why}. Nothing was resent; its history: "
                                       f"`oc.sh peek --sid {sid} --index`", entry.get("asked_by")))
        return True
    except Exception:  # noqa: BLE001
        return False


def retry_max(a: argparse.Namespace) -> float:
    """The retry line's --max: the asker's own, raised to RETRY_MAX, so its --when-idle wait leaves time for the answer."""
    return max(a.max, RETRY_MAX)


def retry_when_idle(a: argparse.Namespace) -> float:
    """The retry line's --when-idle: keep the asker's own when longer than WHEN_IDLE_RETRY, capped at retry_max(a),
    so a caller who waited e.g. --when-idle 1800 is never misled into thinking --when-idle is capped at 300."""
    return min(max(float(a.when_idle or 0.0), float(WHEN_IDLE_RETRY)), retry_max(a))


def retry_command(a: argparse.Namespace, question: str | None) -> str:
    """The asker's own command again with --when-idle retry_when_idle(a) and --max retry_max(a), complete and ready to
    run: its target and flags as parsed, the question from its --file, or (given on stdin) saved under SPILL_DIR first
    and read back by --file."""
    path = a.file
    if a.file == "-":
        try:
            SPILL_DIR.mkdir(parents=True, exist_ok=True)
            short = re.sub(r"[^A-Za-z0-9]", "", a.target)[-12:] or "target"
            saved = SPILL_DIR / f"question-{short}-{time.strftime('%Y%m%d-%H%M%S')}.md"
            saved.write_text((question or "") + "\n", encoding="utf-8")
            path = str(saved)
        except OSError:
            path = None
    parts = ([a.target, "--max", f"{retry_max(a):g}"] + (["--no-record"] if a.no_record else [])
             + (["--check-answer"] if a.check_answer else []) + (["--check-model", a.check_model] if a.check_model else [])
             + (["--force-context"] if a.force_context else []) + (["--file", path] if path else [])
             + ["--when-idle", f"{retry_when_idle(a):g}"])
    return f"{OC_ASK} {shlex.join(parts)}" + ("" if path else " <<'EOF' … EOF (the same question, on stdin)")


def busy_refusal(a: argparse.Namespace, busy: Busy, question: str | None, *, program: str | None,
                 conductor: bool) -> Refused:
    """The busy refusal (contract [ap:547BDB] §4): `‹id› is in the middle of a turn` (or not taking messages now, and
    why), then its three ways forward: the same command with --when-idle at least 300 (preserving a longer --when-idle
    already passed) and its --max raised to at least 540 (the wait happens within --max), ready to run, with the real
    bound stated; asking its Conductor to relay (the chained ask; its Conductor decides whether to pause it); reading
    its history."""
    sid = busy.sid
    head = f"{sid} is in the middle of a turn" if busy.turn else f"{sid} is not taking messages now ({busy.why})"
    relay = ("   it is its program's Conductor, so no one relays for it: wait (above) or read its history (below)"
             if conductor else
             f"   or ask its Conductor to relay it (the Conductor decides whether to pause {sid}): {OC_ASK} "
             f"\"{program or '[ap:PROG]'}\" --max {RETRY_MAX} --when-idle {WHEN_IDLE_RETRY}, naming {sid} and the "
             "question")
    bg = oc_doorbell.background_how(oc_doorbell.nearest_runtime(os.environ))
    wait_s = retry_when_idle(a)
    waited_s = min(float(a.when_idle or 0.0), float(a.max))
    after = [
        f"   wait for its turn to end (up to {wait_s:g} s, then the answer, {retry_max(a):g} s in all), ready to "
        f"run: {retry_command(a, question)}",
        relay,
        f"   or read its history instead: {OC_SH} peek --sid {sid} --index",
        f"   (run --when-idle {bg} so your turn stays steerable while waiting)",
    ]
    if waited_s > 0:
        steer_tip = (f" — to reach a busy Conductor mid-turn, steer it instead: {OC_SH} steer "
                     f"\"{program or '[ap:PROG]'}\" --asks --file F") if conductor else ""
        after.append(f"   (this attempt already waited {waited_s:g} s of --when-idle; there is no 300 s cap{steer_tip})")
    return (BusyRefused if busy.turn else Refused)(head, after=after)


def _compact_who(sid: str, title: str, fallback: str, *, include_sid: bool) -> str:
    """Short target label for ask receipts; avoids repeating sid when the sent line already printed it."""
    label = (title or "").strip()[:48] or (fallback or "").strip()
    if include_sid:
        return f"{sid} · {label}" if label else sid
    return label or sid


def _compact_context(raw: str) -> str:
    """Compact context token reading for the ask header (e.g. 'ctx 18%' or 'ctx 31k')."""
    if not raw:
        return ""
    m = re.search(r"\((\d+%)\)", raw)
    if m:
        return f"ctx {m.group(1)}"
    m2 = re.search(r"(\d[\d,]*)\s+tokens", raw)
    if m2:
        n = int(m2.group(1).replace(",", ""))
        return f"ctx {n // 1000}k" if n >= 1000 else f"ctx {n}"
    return raw


# @beacon[
#   id=oc_ask@ask,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Check the caller's local Room hold independently of host asker metadata before resolving or sending a question. Preserve exact receipt re-attachment before resolve, three-runtime send admission, logical retargeting, digest custody, Q&A records and History rules; other caller roles pass through.,
# ]
def ask(a: argparse.Namespace, *, asking: dict | None = None) -> int:
    from conductor_fence import require_conductor_hold
    require_conductor_hold()
    t0, asked = time.monotonic(), time.strftime("%H:%M:%S")
    deadline = t0 + a.max
    question = None
    if not a.wait_on:
        if a.file == "-" and sys.stdin.isatty():
            raise Refused("give the question on stdin (a heredoc) or with --file F")
        try:
            question = read_text_source(a.file)
        except SystemExit as e:
            raise Refused(str(e)) from None
    model, effort = check_choice(a.check_model) if a.check_answer or a.check_model else (None, None)
    when_idle = max(0.0, a.when_idle or 0.0)
    # C16: --wait-on MUST bypass resolve so re-attaching a sent receipt never redirects away from a retired/ended owner.
    if a.wait_on:
        raw_target = (a.target or "").strip().strip("`'\"")
        sid = raw_target[len("session:"):].strip() if raw_target.lower().startswith("session:") else raw_target
        how, named_socket, program = "", None, None
    else:
        resolved = _resolve_target(a.target)
        sid, how, named_socket, program = resolved.session, _how_for_resolved(resolved), resolved.socket, resolved.program
        if resolved.redirect:
            print(f"↪️  {resolved.redirect}", flush=True)
    asking = asker() if asking is None else asking
    manager = asking.get("kind") == "manager" and not asking.get("fork")
    notes: list[str] = []
    copy = 'live'
    entry = None
    known: dict = {}   # this question's ledger entry as its send wrote it (a re-wait reads it back)
    attaching: QuestionDigest | None = None   # this send's digest attachment (a program Conductor's question)

    def retake(found: dict) -> None:
        """--wait-on: a digest snapshot whose receipt acknowledgement was lost is taken now, under the same
        attachment and native key; the question itself is never sent again."""
        att = found.get("attachment")
        if isinstance(att, dict) and att.get("digest_ids") and att.get("acknowledged") is False:
            found["attachment"] = take_digest(att, att.get("state_sent") or "delivered", att.get("message_key"))
            ledger_save(found)

    def checking() -> bool:
        return bool(a.check_answer or known.get("check"))

    def rewait_of(mid: str) -> str:
        return (f"{OC_ASK} {sid} --wait-on {mid} --max {a.max:.0f}" + (" --no-record" if a.no_record else "")
                + (" --check-answer" if checking() else "")
                + (f" --check-model {shlex.quote(a.check_model)}" if a.check_model else ""))

    def checker(mid: str) -> dict | None:
        """--check-answer's settings for this wait: the flags, else what the send recorded; the send's own time."""
        if not checking():
            return None
        chosen = (model, effort) if a.check_answer else (known["check"].get("model"), known["check"].get("effort"))
        return {"question": question or known.get("question") or "", "model": chosen[0], "effort": chosen[1],
                "sent_at": float(known.get("sent_at") or time.time()), "later": rewait_of(mid)}

    def heard(opened: bool) -> None:
        """The receipt's opened_turn, once known: the ledger keeps it for a later --wait-on."""
        if known.get("mid") and known.get("opened_turn") is None:
            known["opened_turn"] = opened
            ledger_save(known)

    def sent(mid: str, state: str, socket: str | None, target_program: str | None, opened: bool | None = None) -> None:
        """The question is out: say so at once (a waiter stopped later can be picked up again), then its ledger entry
        and its Q&A."""
        nonlocal entry, known
        id_kind = "receipt" if sid.startswith(("cc-", "agy-")) else "message"
        print(f"📨 sent → {sid} ({state}) · {id_kind} {mid}", flush=True)
        extra = {"opened_turn": opened, "whenIdle": when_idle,
                 "check": {"model": model, "effort": effort} if a.check_answer else None}
        if attaching is not None and (att := attaching.record()) is not None:
            # the native outcome is known: the attached snapshot is taken under this question's own key
            extra["attachment"] = take_digest(att, "pending" if sid.startswith("ses") else "delivered", mid)
        if a.no_record:
            entry = send_entry(sid, mid, question, state, asking, asked, extra)
            ledger_save(entry)
        else:
            entry = open_qa(sid, mid, question, state, asking, socket, program, program or target_program,
                            rewait_of(mid), asked, extra)
        known = entry

    def refused_busy(busy: Busy) -> Refused:
        return busy_refusal(a, busy, question, program=program or busy.program,
                            conductor=bool(program) or busy.conductor)

    def _on_retarget(fresh_res) -> None:
        nonlocal sid, named_socket, program
        sid = fresh_res.session
        named_socket = fresh_res.socket
        program = fresh_res.program

    revalidate_fn = (lambda: _resolve_target(a.target)) if (not a.wait_on and when_idle > 0) else None
    remaining_idle = when_idle

    while True:
        try:
            if sid.startswith("agy-"):
                host = oc_agy.connect(wait=True)
                sid = oc_agy.resolve_id(sid, host)
                if not oc_agy.supports_operation(host, "turn_reply"):
                    raise Refused(f"{sid}: the running Antigravity host does not yet expose turn_reply "
                                  "(Piece C host activation pending)")
                if a.wait_on:
                    receipt = _agy_call(host, "receipt", wait=True, execution_id=sid, message_uuid=a.wait_on)
                    record = oc_agy.state(host, sid) or {}
                    if not receipt:
                        raise Refused(f"{sid} has no question {a.wait_on} (copy the id from the not-yet line)")
                    mid, question = a.wait_on, question_of(receipt.get("original") or "")
                    known = ledger_entry(sid, mid) or {}
                    retake(known)
                    state = known.get("state") or "asked in its own turn"
                    verdict, text = wait_agy(host, sid, mid, deadline=deadline)
                else:
                    def guard(record: dict) -> None:
                        try:
                            reading = context_reading(report=agy_context_report(host, sid, record), session=record)
                        except Exception:  # noqa: BLE001 - an unreadable context is no reason to refuse
                            reading = None
                        context_guard(sid, reading, force=a.force_context)
                    attaching = QuestionDigest(sid, program)
                    try:
                        mid, state, record, notes = send_agy(host, sid, compose(question, asking), deadline=deadline,
                                                             when_idle=remaining_idle, check_context=guard,
                                                             stamp=question_stamp(asking), attach=attaching.prepare,
                                                             revalidate=revalidate_fn, on_retarget=_on_retarget)
                    except Busy as busy:
                        raise refused_busy(busy) from None
                    sent(mid, state, named_socket or record.get("socket"), record.get("program"), opened=True)
                    verdict, text = wait_agy(host, sid, mid, deadline=deadline)
                title = str((record.get("labels") or {}).get("title") or "")
                who = _compact_who(sid, title, record.get("role") or record.get("agent") or "", include_sid=bool(a.wait_on))
                socket = named_socket or record.get("socket")
                target_program = record.get("program")
                context = (lambda: agy_context_line(host, sid, record)) if copy == 'live' else lambda: ''
                answer_msg = None
            elif sid.startswith("cc-"):
                host = oc_claude.connect(require_seats=False, wait=True)
                sid = oc_backend.resolve_claude_id(sid, host)
                if a.wait_on:
                    receipt = host.call("receipt", execution_id=sid, message_uuid=a.wait_on, wait=True)
                    record = host.call("state", execution_id=sid, wait=True)
                    if not receipt and (record or {}).get('archived'):
                        mid, state = a.wait_on, 'asked earlier'
                        verdict, text, question, copy = history_answer(sid, mid)
                    elif not receipt:
                        raise Refused(f"{sid} has no question {a.wait_on} (copy the id from the not-yet line)")
                    else:
                        mid, question = a.wait_on, question_of(receipt.get("original") or "")
                        known = ledger_entry(sid, mid) or {}
                        retake(known)
                        state = "mid-turn" if receipt.get("kind") == "steer" else "asked in its own turn"
                        verdict, text = wait_claude(host, sid, mid, deadline=deadline, check=checker(mid), on_opened=heard)
                else:
                    def guard(record: dict) -> None:
                        try:
                            reading = context_reading(report=oc_claude.context_report(host, sid, record), session=record)
                        except Exception:  # noqa: BLE001 - an unreadable context is no reason to refuse
                            reading = None
                        context_guard(sid, reading, force=a.force_context)
                    attaching = QuestionDigest(sid, program)
                    try:
                        mid, state, record, notes = send_claude(host, sid, compose(question, asking), deadline=deadline,
                                                                when_idle=remaining_idle, check_context=guard,
                                                                stamp=question_stamp(asking) if oc_claude.host_send_stamps(host)
                                                                else None, attach=attaching.prepare,
                                                                revalidate=revalidate_fn, on_retarget=_on_retarget)
                    except Busy as busy:
                        raise refused_busy(busy) from None
                    sent(mid, state, named_socket or record.get("socket"), record.get("program"))
                    verdict, text = wait_claude(host, sid, mid, deadline=deadline, check=checker(mid), on_opened=heard)
                title = str((record.get("labels") or {}).get("title") or "")
                who = _compact_who(sid, title, record.get("role") or record.get("agent") or "", include_sid=bool(a.wait_on))
                socket = named_socket or record.get("socket")
                target_program = record.get("program")
                context = (lambda: oc_claude.context_of(sid, host=host)["line"].split(" · measured")[0]) if copy == 'live' else lambda: ''
                answer_msg = None
            else:
                if a.wait_on:
                    mid, state = a.wait_on, 'asked earlier'
                    try:
                        session = oc_session(sid)
                    except OpenCodeError as error:
                        if error.status != 404:
                            raise
                        session = {'id': sid}
                        verdict, text, question, copy = history_answer(sid, mid)
                        answer_msg = None
                    else:
                        question = question_of(msg_text(prompt_evidence(sid, mid)[1] or {}))
                        known = ledger_entry(sid, mid) or {}
                        retake(known)
                        # A question sent with the queue opened its own turn (the ledger says so); one sent before it, unknown.
                        verdict, text, answer_msg = wait_opencode(sid, mid, deadline=deadline, check=checker(mid),
                                                                  opened=known.get("opened_turn"))
                else:
                    def guard(session: dict) -> None:
                        try:
                            reading = context_reading(messages=list(reversed(oc_recent_messages(sid, n=RECENT))),
                                                      model=session.get("model") or {}, session=session)
                        except Exception:  # noqa: BLE001 - an unreadable context is no reason to refuse
                            reading = None
                        context_guard(sid, reading, force=a.force_context)
                    attaching = QuestionDigest(sid, program)
                    try:
                        mid, state, session = send_opencode(sid, compose(question, asking), deadline=deadline,
                                                            when_idle=remaining_idle, stamp=question_stamp(asking),
                                                            check_context=guard, attach=attaching.prepare,
                                                            revalidate=revalidate_fn, on_retarget=_on_retarget)
                    except Busy as busy:
                        raise refused_busy(busy) from None
                    md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
                    # delivery "queue": OpenCode never takes it inside a running turn, so it opens a turn of its own.
                    sent(mid, state, named_socket or oc_steer.seat_socket(session), md.get("program"), opened=True)
                    verdict, text, answer_msg = wait_opencode(sid, mid, deadline=deadline, check=checker(mid), opened=True)
                who = _compact_who(sid, str(session.get("title") or ""), str(session.get("agent") or ""),
                                   include_sid=bool(a.wait_on))
                socket = named_socket or oc_steer.seat_socket(session)
                target_program = (session.get("metadata") if isinstance(session.get("metadata"), dict) else {}).get("program")
                tokens = msg_tokens(answer_msg) if answer_msg else {}
                used = (tokens.get("input", 0) + tokens.get("cache", {}).get("read", 0)
                        + tokens.get("cache", {}).get("write", 0)) if tokens else 0
                context = (lambda: f"context {used:,} tokens" if used else "")
            break
        except _TargetMoved as moved:
            _on_retarget(moved.resolved)
            remaining_idle = max(0.0, when_idle - (time.monotonic() - t0))
    if a.wait_on and not a.no_record:
        entry = ledger_read(sid, mid)   # the Q&A its send wrote, waiting for this answer
    qa = (entry or {}).get("qa") or None
    took = f"{time.monotonic() - t0:.0f}s"
    rewait = rewait_of(mid)
    if verdict == "answered":
        for note in notes:
            if note.lstrip().startswith(("⚠️", "⛔")):
                print(note)
        try:
            ctx = _compact_context(context())
        except (SeatError, KeyError):
            ctx = ""
        meta = [took] + ([ctx] if ctx else []) + ([f"was {state}"] if a.wait_on or "--when-idle" in state else []) + [copy]
        print(f"💬 {who} answered ({' · '.join(meta)})")
        print_answer(text, sid)
        if qa and entry.get("answered"):   # an earlier collector filled it in: report it, never rewrite it
            kept = f"💬 Q&A {entry.get('where')} → {qa}"
        elif qa:
            kept = record_qa(entry.get("parent"), sid, question or entry["question"], text, entry.get("state") or state,
                             f"{time.time() - entry['sent_at']:.0f}s", where=entry.get("where"),
                             asked_by=entry.get("asked_by"), copy=copy, qa=qa)
            if kept.endswith(f"→ {qa}"):
                ledger_save({**entry, "answered": True})
        if qa:
            if entry.get("pointer"):
                kept += f" · pointer {entry['pointer']} in {entry.get('pointer_where')}"
            kept += entry.get("asker_pointer") or ""   # written once, at send: reported, never written again
            asked = entry.get("asked") or asked
        else:
            target = program or target_program
            parent, where = ((None, "--no-record") if a.no_record else
                             qa_home(asking, socket, program, asked=target, target_sid=sid))
            kept = (f"no Q&A ({where})" if not parent else
                    record_qa(parent, sid, question, text, state, took, where=where, asked_by=asking.get("label"),
                              copy=copy))
            if parent and asked_from_outside(asking, target, sid):   # no Q&A at send, so no pointer yet: one now
                kept += write_pointer(asking, target, recorded_handle(kept), question)
        id_kind = "receipt" if sid.startswith(("cc-", "agy-")) else "message"
        print(f"── {id_kind} {mid} · {kept}" if a.wait_on else f"── {kept}")
        return 0
    wake = oc_doorbell.wake_line(f"{sid} answers", oc_doorbell.WAIT_ENDED, f"`{rewait}`",
                                 codes=(oc_doorbell.MANAGER_CODES if manager else
                                        "exit 0 answered · 2 not yet: start it again · 4 needs attention · "
                                        "5 UNKNOWN: never done"))
    waits = f"; 💬 Q&A {qa} waiting" if qa else ""
    if verdict == "not yet":
        print(f"⏳ answer still running · NOT YET ({took}): {who} · {text} (sent once, not resent{waits})")
        for note in notes:
            print(note)
        print(wake)
        return oc_doorbell.normal_code(2, manager)
    for note in notes:
        print(note)
    if verdict == "unknown":
        print(f"❓ UNKNOWN ({took}): {who} · {text} (not resent{waits})")
        print(wake)
        return EXIT_UNKNOWN
    said = f"; 💬 Q&A {qa} updated" if qa and unanswered_qa(entry, sid, text) else ""
    not_resent = "" if "not resent" in text else "not resent; "
    print(f"⚠️ NEEDS ATTENTION ({took}): {who} · {text} ({not_resent}`oc.sh peek --sid {sid} --index`{said})")
    return EXIT_ATTENTION


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Put one question to any agent and print its answer (oc.sh ask).")
    ap.add_argument("target", help="cc-…, agy-… or ses_… (used as given), a socket \"[ap:S]\" (its newest session) or a "
                                   "program root \"[ap:P]\" (its current Conductor)")
    ap.add_argument("--file", default="-", help="the question in a UTF-8 file (default: stdin, e.g. a heredoc)")
    ap.add_argument("--max", type=float, default=540.0,
                    help="seconds to wait in all, for the turn to close (--when-idle) and the answer (default 540)")
    ap.add_argument("--when-idle", type=float, default=0.0, metavar="SECONDS",
                    help="a target in the middle of a turn: look again every 2 s for up to SECONDS (within --max) and "
                         "send the moment its turn closes (default 0: refuse at once, nothing sent)")
    ap.add_argument("--check-answer", action="store_true",
                    help="from 5 minutes after the send, every 5 minutes, while the answer's turn is still open and it "
                         "may have landed in other work: a small sealed model says whether the agent has finished "
                         "answering, and its answer is taken then")
    ap.add_argument("--check-model", metavar="MODEL[:EFFORT]",
                    help=f"the answer checker's Claude model (env OC_ASK_CHECK_MODEL; default {CHECK_MODEL})")
    ap.add_argument("--force-context", action="store_true",
                    help="ask a target at or past its land-by context line anyway (refused without it)")
    ap.add_argument("--no-record", action="store_true", help="write no 💬 Q&A node (an asker outside the program it "
                                                             "asks: in that program, the target's socket or its Working "
                                                             "notes, with a pointer line in the asker's own socket or "
                                                             "fork Result; otherwise under the asker's socket, else "
                                                             "a fork's own Result, else the target's socket, else the "
                                                             "asked program's Working notes, else the asking Manager's "
                                                             "session Dock) and no pointer")
    ap.add_argument("--wait-on", metavar="ID", help="what a not-yet line prints: wait again for the answer to the "
                                                    "question already sent (its receipt or msg_ id); sends nothing")
    a = ap.parse_args(argv)
    asking = asker()
    manager = asking.get("kind") == "manager" and not asking.get("fork")
    try:
        return ask(a, asking=asking)
    except Refused as e:
        deferred = manager and isinstance(e, BusyRefused)
        print(f"⏳ question deferred: {e}. Nothing sent." if deferred else f"⛔ REFUSED: {e}. Nothing sent.")
        for line in e.after:
            print(line)
        return 0 if deferred else EXIT_ATTENTION
    except SeatError as e:
        print(str(e))
        return EXIT_UNKNOWN if e.exit_code in (EXIT_UNKNOWN, EXIT_NO_HOST) else EXIT_ATTENTION
    except OpenCodeError as e:
        print(f"❌ OpenCode: {e}")
        return EXIT_ATTENTION


if __name__ == "__main__":
    sys.exit(main())
