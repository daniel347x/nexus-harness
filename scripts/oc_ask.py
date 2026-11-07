#!/usr/bin/env python3
"""oc_ask.py — put one question to any agent and print its answer, in one call.

    oc.sh ask ‹cc-… | ses_… | "[ap:SOCKET]" | "[ap:PROG]"› [--max 540] [--no-record] <<'EOF'
    ‹the question›
    EOF
    (or --file F)

  who      an id as given (no Workflowy read before the send); a socket → its newest session (oc_seat.socket_rows); a
           program root → its current Conductor (oc_common.current_conductor). A Manager conversation is refused (a
           Conductor asks the Manager with `oc.sh steer --manager --asks`). The question opens with who asks, from
           the asker's own session (oc_managers.caller_identity): a Manager, or no session id, `Dan's question
           (relayed by Manager-Session-NNN).`; anyone else `Question from ‹sender› (not Dan).` (a worker asking its
           Conductor: `Question from worker on [ap:S] (not Dan).`). Both ask for the answer in the first reply text.
  send     ONCE, never resent, never an interrupt. Claude goes through the steer path's host gate (oc_steer.claude_gate):
           idle, or its process ended → oc_claude.follow_up (resume, quota, stale inputs; a context target is reported,
           never a refusal); its own turn closed while background tasks run (a Conductor in its wait) →
           oc_steer.claude_send; mid-turn → oc_claude.steer, read at its next tool step. OpenCode: oc_prompt (steer
           delivery: taken at its next step boundary) and confirm_prompt.
  answer   the waiter rule: own turn → the result on the question's receipt (Claude) or the reply after it (OpenCode);
           mid-turn → the first reply after delivery. Claude mid-turn: the first assistant text in its transcript after
           the receipt's delivered_at. OpenCode: the first assistant message with text after the question's msg_ whose
           model output has finished (time.streamed, else completed: never after the agent's next command), whole;
           an answer fused with the job's end comes whole.
  print    one header line (who answered, its state, how long it took), the answer whole, one footer line. Above
           SPILL_BYTES the answer goes to a file under oc-scratch/ and the call prints its start and the path.
  exit     0 answered · 2 not yet (one re-wait line, `--wait-on ‹receipt | msg_…›`: the same question, never resent) ·
           4 refused or needs attention · 5 UNKNOWN. A stalled OpenCode session is reported, never resent or interrupted.
  record   one `💬 Q&A · ‹first words›` node, question and answer, through oc_steer.record_steer: under the ASKER's
           socket (a worker asking its Conductor), else the target's socket, else (a program root asked) in that
           program's 📁 Working notes, else its root; --no-record turns it off. No gate-record line: a question
            changes nothing.

Every answer names its copy. A gone-live conversation is refused before any send, never restored to ask it;
--wait-on after trimming reads the existing question by native id and its first non-blank assistant reply from History.

Foreground for an idle agent (Bash timeout 600000 with --max 540); a busy one in a background call (--max 3000).
Design and build: [ap:TKRX60] (the contract), [ap:WOUQP0]. Doctrine: [ap:UP7YVO] §2.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_backend  # noqa: E402
import oc_claude  # noqa: E402
import oc_claude_view  # noqa: E402
import oc_doorbell  # noqa: E402
import oc_steer  # noqa: E402
from oc_backend import EXIT_ATTENTION, EXIT_NO_HOST, EXIT_RUNNING, EXIT_UNKNOWN, SeatError  # noqa: E402
from oc_client import (OpenCodeError, model_ref_str, msg_error, msg_text, msg_tokens, msg_type,  # noqa: E402
                       oc_messages, oc_recent_messages, oc_session, prompt_evidence)
from oc_common import (confirm_prompt, current_conductor, find_yaml_key, load_config, normalize_session_id,  # noqa: E402
                       note_json, oc_prompt, oc_sessions, oc_status, read_text_source, today)

OC_ASK = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh ask"
SPILL_DIR = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/ask")
SPILL_BYTES = 40_000   # inside both callers' limits: a Claude Code Bash call 128,000 characters, OpenCode's guard 51,200 bytes
SPILL_HEAD = 4_000     # how much of a spilled answer is printed
POLL = 2.0
RECENT = 40            # OpenCode messages read per look; the whole history only when the question lies further back
ANSWER = ("A question only: answer it here, in chat, in a few sentences. Your first reply text is read as the whole "
          "answer, so look up what you need before you write. Then carry on exactly as before; it changes nothing in "
          "your job.")
WORDING = "Dan's question (relayed by {by}). " + ANSWER
WORDING_FROM = "Question from {sender} (not Dan). " + ANSWER
HEADS = ("Dan's question (relayed by", "Question from ")   # question_of reads both
ENDED = ("uncertain", "cancelled", "stale", "withheld")   # receipt states no reply will ever follow
MANAGER_HINT = ("to ask a Manager, steer it: `oc.sh steer --manager --asks --file q.md` (no number: the Manager on "
                "duty; it answers by steering you back)")


class Refused(Exception):
    """Nothing was sent, or nothing can be: exit 4."""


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
    history)."""
    head, sep, rest = (message or "").partition("\n\n")
    return rest.strip() if sep and head.startswith(HEADS) else (message or "").strip()


def resolve(handle: str) -> tuple[str, str, str | None, str | None]:
    """→ (session id, how it was found, the socket named, the program root named). An id as given; a socket → its
    newest session; a program root → its current Conductor (the newest live registry row)."""
    h = (handle or "").strip().strip("`'\"")
    if h.startswith(("cc-", "ses_")):
        return h, "", None, None
    import oc_seat   # the socket lookup, by import only (oc_seat.py belongs to the daemon-fixes program)
    try:
        ok, status = oc_status()
        sessions = oc_sessions() if ok else []
    except Exception:  # noqa: BLE001 - OpenCode down: the socket's Claude sessions still count
        ok, status, sessions = False, {}, []
    rows = oc_seat.socket_rows(h, sessions, ok, status)
    if rows:
        return rows[0][1], f"the newest of {len(rows)} session(s) on {h}", h, None
    try:
        found = asyncio.run(current_conductor(h))
    except Exception as e:  # noqa: BLE001
        raise Refused(f"{h}: no session was started on it, and it could not be read as a program root "
                      f"({str(e)[:160]})") from None
    if not found:
        raise Refused(f"{h}: no session was started on it as a socket, and it names no program with a live Conductor")
    return found[0], f"the current Conductor of {h} (registry row -{found[1]:03d})", None, h


# ----------------------------------------------------------------------------- Claude Code

def send_claude(host, eid: str, message: str, *, deadline: float, clock=time.monotonic, sleep=time.sleep):
    """Send the question ONCE through the steer path's host gate → (receipt uuid, state at send, record, notes).
    A turn that begins just before the send refuses it with nothing delivered: the gate is read again (a delivered
    message is never sent twice). Raises Refused (nothing sent) or SeatError."""
    notes: list[str] = []
    record = host.call("state", execution_id=eid, wait=True)
    first, reason = record, ""
    while True:
        verdict = "wait"
        if record is not None:
            if record.get('archived'):
                raise Refused(gone_refusal(eid, record))
            verdict, reason = oc_steer.claude_gate(record, oc_steer.claude_recovery(host, eid, record),
                                                   steers=oc_claude.host_steers(host),
                                                   records_escalations=oc_claude.host_records_escalations(host))
        if verdict == "refuse" and (record or {}).get("role") == "Manager":
            raise Refused(f"{eid} is a Manager conversation, which `oc.sh ask` never asks: {MANAGER_HINT}")
        if verdict == "refuse":
            raise Refused(f"{eid}: {reason}")
        if verdict != "wait":
            try:
                if verdict == "steer":
                    receipt = oc_claude.steer(host, eid, record["generation"], message, budget=3.0, out=notes.append)
                    return receipt["message_uuid"], "mid-turn", record, notes
                if verdict == "open" and oc_backend.seat_busy({**record, "pending_recovery": None}):
                    receipt = oc_steer.claude_send(host, eid, "open", record, message, out=notes.append)
                    return receipt["message_uuid"], "waiting in background", record, notes
                sent = oc_claude.follow_up(eid, message, host=host, force=True, out=notes.append,
                                           ready_budget=max(60.0, deadline - clock()))
                return (sent["message_uuid"], "idle" + (", its process had ended: resumed" if sent["resumed"] else ""),
                        record, notes)
            except SeatError as e:
                if e.lost or not ("busy" in str(e) or e.exit_code == EXIT_RUNNING):
                    raise
                reason = str(e).splitlines()[0][:200]   # nothing was delivered: look at the gate again
        if clock() >= deadline:
            raise Refused(f"{eid} is not taking messages: {reason}")
        sleep(POLL)
        try:
            record = host.call("state", execution_id=eid, wait=False) or first
        except SeatError as e:
            record, reason = None, f"the Claude host does not answer ({str(e).splitlines()[0][:160]})"


# @beacon[
#   id=oc_ask@claude_answer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The waiter rule on Claude, one look at the question's receipt: own turn → its result; mid-turn (a steer) → the first assistant text in the transcript after the receipt's delivered_at, since that turn's own result is the job's end. Ended without a reply → attention; never resends.,
# ]
def claude_answer(receipt: dict, read_messages) -> tuple[str, str] | None:
    """One look → ("answered", text) · ("ended" | "attention", why) · None (not yet)."""
    status = receipt.get("status")
    if receipt.get("kind") == "steer" and receipt.get("delivered"):
        since = float(receipt.get("delivered_at") or receipt.get("queued_at") or 0) * 1000
        for m in read_messages():
            if msg_type(m) == "assistant" and (m.get("time") or {}).get("created", 0) >= since and msg_text(m).strip():
                return "answered", msg_text(m).strip()
        if receipt.get("completed") or status in ENDED:
            return "ended", "its turn ended with no reply in chat after the question reached it"
        return None
    if status in ENDED or oc_claude.released(receipt):
        return "attention", f"the question's receipt is {status} before any reply (it was not resent)"
    if receipt.get("kind") == "steer" or not receipt.get("completed"):
        return None
    result = oc_claude.last_result(receipt) or {}
    text = str(result.get("result") or "").strip()
    if result.get("is_error") or result.get("terminal_error"):
        return "attention", (f"its turn ended on an error ({result.get('terminal_reason') or result.get('subtype')})"
                             + (f": {text[:300]}" if text else ""))
    return ("answered", text) if text else ("attention", "its turn ended with no text in chat")


def wait_claude(host, eid: str, mid: str, *, deadline: float, clock=time.monotonic, sleep=time.sleep,
                read_messages=None) -> tuple[str, str]:
    """Look at the question's receipt (one fast host attempt each) until claude_answer decides or the deadline →
    ("answered", text) · ("attention" | "not yet" | "unknown", why)."""
    read_messages = read_messages or (lambda: oc_claude_view.messages(eid))
    ended, receipt = 0, {}
    while True:
        gap, got = None, None
        try:
            receipt = host.call("receipt", execution_id=eid, message_uuid=mid, wait=False) or {}
            got = claude_answer(receipt, read_messages)
        except (SeatError, RuntimeError, OSError) as e:
            gap = str(e).splitlines()[0][:200]
        if got and got[0] == "ended":   # the transcript may trail the receipt by a moment: look once more
            ended += 1
            got = ("attention", got[1]) if ended >= 2 else None
        if got:
            return got
        if clock() >= deadline:
            if gap:
                return "unknown", f"the question was sent, but its receipt cannot be read now ({gap})"
            if receipt.get("kind") == "steer" and not receipt.get("delivered"):
                return "not yet", "queued, not yet delivered: it lands when its running command finishes"
            if receipt.get("kind") == "steer":
                return "not yet", "delivered; no reply in chat yet"
            return "not yet", "its own turn on the question is still running"
        sleep(POLL)


# ----------------------------------------------------------------------------- OpenCode

def send_opencode(sid: str, message: str) -> tuple[str, str, dict]:
    """Send the question ONCE (steer delivery: taken at its next step boundary) → (msg_ id, state at send, session)."""
    from oc_running import is_manager_session
    try:
        session = oc_session(sid)
    except OpenCodeError as error:
        if error.status == 404:
            refusal = gone_refusal(sid)
            if refusal:
                raise Refused(refusal) from None
        raise
    if is_manager_session(session):
        raise Refused(f"{sid} is a Manager conversation, which `oc.sh ask` never asks: {MANAGER_HINT}")
    ok, status = oc_status()
    state = ("busy (read at its next step boundary)" if sid in status else "idle") if ok else "status unknown"
    code, item = oc_prompt(sid, message, delivery="steer")
    mid = item.get("id") if isinstance(item, dict) else None
    if code != 200 or not mid:
        raise Refused(f"the OpenCode server did not accept the question (HTTP {code}: {str(item)[:200]})")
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
            key = ('claude:' if sid.startswith('cc-') else 'opencode:') + sid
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


def opencode_answer(after: list[dict]) -> dict | None:
    """The waiter rule on OpenCode: the first assistant message after the question whose text is final, whole. Final =
    its model output has finished (`time.streamed`), else the step is `completed`: a step that answers and then runs a
    command is completed only when that command returns, so waiting for `completed` would wait on the agent's job."""
    return next((m for m in after if msg_type(m) == "assistant" and msg_text(m).strip()
                 and ((m.get("time") or {}).get("streamed") or (m.get("time") or {}).get("completed"))), None)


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


def wait_opencode(sid: str, mid: str, *, deadline: float, clock=time.monotonic,
                  sleep=time.sleep) -> tuple[str, str, dict | None]:
    """Read the history after the question until it holds the answer, or the deadline → (verdict, text or why, the
    answer message). Pending at the deadline is reported as a possible stall: never resent, never interrupted."""
    ended, recent, after = 0, [], None
    while True:
        gap = None
        try:
            after, recent = opencode_after(sid, mid)
        except SeatError:
            raise
        except Exception as e:  # noqa: BLE001 - the server is restarting or unreachable: look again
            gap = str(e)[:200]
        if after is not None and not gap:
            answer = opencode_answer(after)
            if answer:
                return "answered", msg_text(answer).strip(), answer
            last = after[-1] if after else None
            closed = bool(last and (msg_type(last) == "idle"    # OpenCode's end-of-turn marker
                                    or msg_type(last) == "assistant"
                                    and ((last.get("time") or {}).get("completed") or msg_error(last))))
            ok, status = oc_status() if closed else (False, {})
            ended = ended + 1 if closed and ok and sid not in status else 0
            if ended >= 2:
                error = next((msg_error(m) for m in reversed(after) if msg_error(m)), "")
                return "attention", ("its turn ended with no reply in chat" + (f" ({error[:200]})" if error else "")), None
        if clock() >= deadline:
            if gap:
                return "unknown", f"the question was sent, but the OpenCode server does not answer ({gap})", None
            if after is None:
                newest = (recent[-1].get("time") or {}) if recent else {}
                at = newest.get("completed") or newest.get("created")
                since = time.strftime("%H:%M:%S", time.localtime(at / 1000)) if at else "?"
                return "not yet", f"pending in its inbox, no step boundary since {since}", None
            return "not yet", "delivered; no reply in chat yet", None
        sleep(POLL)


# ----------------------------------------------------------------------------- printing and the record

def print_answer(text: str, sid: str, out=print) -> str | None:
    """The answer whole; above SPILL_BYTES it goes to a file and its start is printed → the file's path, or None."""
    if len(text.encode("utf-8")) <= SPILL_BYTES:
        out(text)
        return None
    SPILL_DIR.mkdir(parents=True, exist_ok=True)
    short = sid[3:11] if sid.startswith("cc-") else sid[:12]
    path = SPILL_DIR / f"answer-{short}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text(text + "\n", encoding="utf-8")
    out(text[:SPILL_HEAD])
    out(f"… [{len(text):,} characters in all: the whole answer is in {path}]")
    return str(path)


def qa_home(who: dict | None, target_socket: str | None, program: str | None) -> tuple[str | None, str]:
    """Where the 💬 Q&A goes → (parent, where): the asker's socket (a worker asking its Conductor), else the target's
    socket, else the asked program's 📁 Working notes (else its root); (None, why) when none of them is known."""
    mine = (who or {}).get("socket")
    if mine:
        return mine, f"{mine} (the asker's socket)"
    if target_socket:
        return target_socket, target_socket
    if program:
        return asyncio.run(oc_steer.program_record_home(program))
    return None, "no socket"


def record_qa(socket: str, sid: str, question: str, answer: str, state: str, took: str, *, where: str | None = None,
              asked_by: str | None = None, copy: str = 'live') -> str:
    """One `💬 Q&A · ‹first words›` node under `socket` (qa_home's parent), question and answer, through record_steer →
    the footer's words. A failed record never touches the answer, which is already in hand."""
    words = " ".join(question.split())
    name = "💬 Q&A · " + (words if len(words) <= 60 else words[:59].rsplit(" ", 1)[0] + "…")
    body = (f"# {name}\n\n*Asked through oc_ask.py" + (f" by {asked_by}" if asked_by else "")
            + f" · session `{sid}` · was {state} · answered in {took} · {copy} · {today()}*\n\n"
            f"**Question:**\n\n{question}\n\n**Answer:**\n\n{answer}\n")
    try:
        reply = asyncio.run(oc_steer.record_steer(socket, "", None, sid, "", state, "", worker_socket=socket,
                                                  is_worker=True, name=name, body=body))
    except Exception as e:  # noqa: BLE001
        return f"⚠️ the Q&A record failed ({str(e)[:160]}); the answer above is whole"
    j = note_json(reply)
    if j and j.get("success") is False:
        return f"⚠️ the Q&A record failed ({reply[:160]}); the answer above is whole"
    handle = (find_yaml_key(j, "ap_id") or find_yaml_key(j, "uuid") or "") if j else ""
    if isinstance(handle, str) and handle and not handle.startswith("[ap:") and len(handle) <= 8:
        handle = f"[ap:{handle}]"
    return f"💬 Q&A recorded under {where or socket}" + (f" → {handle}" if handle else "")


# @beacon[
#   id=oc_ask@ask,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One question sent once with the true sender and existing waiter rule, live-copy refusal before send, and a native-id History re-wait after trimming. Every answer and Q&A names its copy; caller-owned Q&A homes and the whole-answer spill remain unchanged. Exit 0/2/4/5, never restore or resend.,
# ]
def ask(a: argparse.Namespace) -> int:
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
    sid, how, named_socket, program = resolve(a.target)
    asking = asker()
    notes: list[str] = []
    copy = 'live'
    if sid.startswith("cc-"):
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
                state = "mid-turn" if receipt.get("kind") == "steer" else "asked in its own turn"
                verdict, text = wait_claude(host, sid, mid, deadline=deadline)
        else:
            mid, state, record, notes = send_claude(host, sid, compose(question, asking), deadline=deadline)
            verdict, text = wait_claude(host, sid, mid, deadline=deadline)
        title = str((record.get("labels") or {}).get("title") or "")
        who = f"{sid} · {oc_claude.describe(record)}" + (f" · {title[:60]}" if title else "")
        socket = named_socket or record.get("socket")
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
                verdict, text, answer_msg = wait_opencode(sid, mid, deadline=deadline)
        else:
            mid, state, session = send_opencode(sid, compose(question, asking))
            verdict, text, answer_msg = wait_opencode(sid, mid, deadline=deadline)
        who = " · ".join(str(bit) for bit in (sid, session.get("agent"), model_ref_str(session.get("model")),
                                              (session.get("title") or "")[:60]) if bit)
        socket = named_socket or oc_steer.seat_socket(session)
        tokens = msg_tokens(answer_msg) if answer_msg else {}
        used = (tokens.get("input", 0) + tokens.get("cache", {}).get("read", 0)
                + tokens.get("cache", {}).get("write", 0)) if tokens else 0
        context = (lambda: f"context {used:,} tokens" if used else "")
    took = f"{time.monotonic() - t0:.0f}s"
    rewait = f"{OC_ASK} {sid} --wait-on {mid} --max {a.max:.0f}" + (" --no-record" if a.no_record else "")
    if verdict == "answered":
        for note in notes:
            if note.lstrip().startswith(("⚠️", "⛔")):
                print(note)
        try:
            ctx = context()
        except (SeatError, KeyError):
            ctx = ""
        print(f"💬 {who} answered · was {state} · {took}" + (f" · {ctx}" if ctx else "")
              + (f" · {how}" if how else "") + f' · {copy}')
        print_answer(text, sid)
        parent, where = (None, "--no-record") if a.no_record else qa_home(asking, socket, program)
        kept = (f"Q&A not recorded ({where})" if not parent else
                 record_qa(parent, sid, question, text, state, took, where=where, asked_by=asking.get("label"), copy=copy))
        print(f"── asked {asked} · {'receipt' if sid.startswith('cc-') else 'message'} {mid} · {kept}")
        return 0
    for note in notes:
        print(note)
    wake = oc_doorbell.wake_line(f"{sid} answers", oc_doorbell.WAIT_ENDED, f"`{rewait}`",
                                 codes="exit 0 answered · 2 not yet: start it again · 4 needs attention · "
                                       "5 UNKNOWN: never done")
    if verdict == "not yet":
        print(f"⏳ NOT YET after {took}: {who} · {text}. The question was sent once and is not resent.")
        print(f"   re-wait: {rewait}")
        print(wake)
        return 2
    if verdict == "unknown":
        print(f"❓ UNKNOWN after {took}: {who} · {text}. Nothing was resent; re-wait: {rewait}")
        print(wake)
        return EXIT_UNKNOWN
    print(f"⚠️ NEEDS ATTENTION after {took}: {who} · {text}. Nothing was resent; its history: "
          f"`oc.sh peek --sid {sid} --index`")
    return EXIT_ATTENTION


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Put one question to any agent and print its answer (oc.sh ask).")
    ap.add_argument("target", help="cc-… or ses_… (used as given), a socket \"[ap:S]\" (its newest session) or a "
                                   "program root \"[ap:P]\" (its current Conductor)")
    ap.add_argument("--file", default="-", help="the question in a UTF-8 file (default: stdin, e.g. a heredoc)")
    ap.add_argument("--max", type=float, default=540.0,
                    help="seconds to wait for the answer (default 540; a busy agent: 3000, in a background call)")
    ap.add_argument("--no-record", action="store_true", help="write no 💬 Q&A node (under the asker's socket, else "
                                                             "the target's, else the asked program's Working notes)")
    ap.add_argument("--wait-on", metavar="ID", help="what a not-yet line prints: wait again for the answer to the "
                                                    "question already sent (its receipt or msg_ id); sends nothing")
    a = ap.parse_args(argv)
    try:
        return ask(a)
    except Refused as e:
        print(f"⛔ REFUSED: {e}. Nothing sent.")
        return EXIT_ATTENTION
    except SeatError as e:
        print(str(e))
        return EXIT_UNKNOWN if e.exit_code in (EXIT_UNKNOWN, EXIT_NO_HOST) else EXIT_ATTENTION
    except OpenCodeError as e:
        print(f"❌ OpenCode: {e}")
        return EXIT_ATTENTION


if __name__ == "__main__":
    sys.exit(main())
