"""The inbox's batch, a duty of the role (spec [ap:D0GOY0] §13.3): a state machine the keeper advances one step per
pass, with no long-lived process anywhere, so a handover strands nothing in a retired holder's shell.

A batch (``seats_batches``) moves ``composed`` → ``sent`` → ``replied`` → ``answered``, or ends ``unanswered``, or
ends ``desk`` when the Desk took every item of a batch with no at-once copy (nothing urgent in it but what is the
Desk's first: the allocator's own notices, a program's questions):

| state      | ``advance`` does                                                                  | then        |
|------------|-----------------------------------------------------------------------------------|-------------|
| (none out) | at the window's stored due time (or at once for an urgent item), composes the     | composed    |
|            | batch from the role's held items, plus any item still ``new`` past twice the      |             |
|            | role's ``nudge`` time, marked *not seen by the inbox*                              |             |
| composed   | first offers it once to the Desk (``offer_to_desk``, spec [ap:UPUFQU] §8.10):     | sent        |
|            | what the Desk accepts stays with it (item state ``desk``; all of it: ``desk``);   | (or desk)   |
|            | then enqueues the rest for ``role:primary`` in the Mail, key ``batch:B0141``,      |             |
|            | never into a turn in progress (``when="idle"``; urgent: ``now``, its at-once      |             |
|            | copy first, when it keeps an urgent item, and the Desk's offer after the send);   |             |
|            | a busy primary is the Mail worker's own hold: the reply stays enqueued and is     |             |
|            | delivered at the turn's end, never a second batch or a re-ask                    |             |
| sent       | finishes an urgent batch's offer first (and its note, ``batch:B0141:desk``); then | replied     |
|            | reads the primary's reply to it once, without waiting (oc_ask's answer window);   |             |
|            | a reply with no answer line is asked about once (key ``batch:B0141:ask``)          |             |
|            | no answer one window (``policy.window``) after the message it reads went out,     | unanswered  |
|            | whatever the read said (``not yet``, ``attention``, ``unknown``): it expires, its | (none open: |
|            | open items riding the next batch; with none open it is answered, nothing sent     | answered)   |
| replied    | settles each answer line once in ONE ``("seats", "msg")`` transaction: the Mail enqueue | answered    |
|            | (key ``batch:B0141:‹item›:‹digest›``), its ``seats_batch_replies`` row and the item's   |             |
|            | ``answered`` state commit together, or roll back together; a ``(noted)`` line settles   |             |
|            | without a message, ``(hold)`` keeps the item and never counts an ask, and an item with   |             |
|            | no line is an unanswered ask (a stall after ``MAX_UNANSWERED_REASKS``)                   |             |

Unanswered items ride the next batch; a batch interrupted anywhere resumes at its stored state, and the store's
once-only keys make a crash between ``composed`` and ``sent`` send it once, and one between ``sent`` and ``replied``
never send it again. The Mail owns delivery from the moment a reply is enqueued: an answer is settled
(``seats_batch_replies``) as ``answered_enqueued`` in the same transaction as its ``msg_messages`` row, so a busy
target, a landed program worker or an expensive native retry never re-asks the Manager (B0843/B0844). A delivery the
Mail returns because its recipient can no longer take it is mirrored by ``on_mail_returned``: the same reply row flips
to ``delivery_returned`` and one ``batch-delivery-returned:M-‹n›`` notice reaches the primary, answer kept inline, so
nothing is lost and nothing is re-composed. A pre-W2-B open item (no ``unanswered_asked`` yet) is migrated before any
settle: a saved answer in a legacy failed relay is enqueued once (``batch-migrate:…``), and otherwise its old failure
count resets to 0 rather than being carried. Every window the batch opens (items found waiting without one, carried
over, or unanswered) is the delivery table's (``policy.window``: 15 minutes, always); an urgent item is one the table
sends at once (§17). One batch is out with the primary at a time, except that an urgent item never waits for an earlier
batch's reply: it goes out beside it, and each batch out is read in turn. A ``replied`` batch is no longer with the
primary: it settles on the next pass, and a line that cannot be given an address fails into an unanswered ask whose
item rides the next batch.

A sent batch is read until the primary answers it, but never past its reply window: the delivery table's window,
counted from when the message its reply is read from went out (its follow-up once asked, else the Desk's note, else
the batch itself: ``sent_at``; a legacy row without it, from ``created_at``). The first read past it that is not
``answered`` (``not yet``; ``attention``, such as a delivery into a busy turn that ended with no text; ``unknown``)
expires the batch, so no reply window holds the queue: its items still open ride the next batch, asked about once
more, under a new id and Mail key (``unanswered``), and with none open (each settled, or the Desk's) it is
``answered``, with nothing sent. Until then every read waits as it always has; a read that raises is an interrupted
read, never an answer and never an expiry.

The Desk's offer is made once per batch: its open items that carry an address and are no standing role's, and the
allocator's own notices (Dan's ruling [ap:F8AWGW]; the item's ``sender_kind`` says so, whatever its reply address),
are written as ``desk-batch/1`` (an urgent one marked ``urgent``) and handed to ``oc.sh desk run --batch-file F
--json``. An allocator's notice goes in it under the allocator holder's page (``oc.sh steer "[ap:PAGE]"``,
[ap:IOIC99]), which the Desk's command can take and answer (it keeps ``role:allocator`` for the Manager), while the
stored item keeps ``role:allocator``; with nobody holding the allocator it is not offered. A batch with nothing urgent
in it is offered before the primary sees any of it: exit 0, the items the Desk accepted are its own, and the primary
is sent the rest, each under its own position in the batch (``B0141.2``). An urgent item is the Desk's first
(``_desk_first``) when it is the allocator's own notice, a message the inbox held by the delivery table's ``hold`` row
(a program's question, or a HALT stated only in its words: nothing structured tells them apart) or a watch's
``question`` ring (Dan's rulings [ap:F8AWGW] and [ap:C7XHYT]): a question reaches the Desk before it reaches Dan. A
batch that carries any other urgent item (one the delivery table sends at once: a finish, HALT, PARTIAL, death or error
stop Dan waits on) goes to the primary first, so no Desk run can hold it: its at-once copy names each such item the
Desk is offered as the Desk's to answer, the copy for Dan's eyes, and leaves out the other items the Desk is offered
and every item that is the Desk's first; the offer follows the send, and an item the Desk accepts is its own. A batch
whose only urgent items are the Desk's first has no copy (never an empty one): it is offered first, as a batch with
nothing urgent is, and the rest goes at once. Each offered item carries ``primary_copy``, a delivery fact: whether the
primary was sent it at once, never whether Dan read it. Exit 3 (the Desk could not start), any other exit, or no
answer within ``DESK_TIMEOUT``: the whole batch goes to the primary as composed (after an at-once copy, as one more
message, ``batch:B0141:desk``, from which the batch's reply is read). Any other item a standing role answers is never
offered, nor is a message another sender addresses to the allocator (``role:allocator``, the allocator's page); and a
line the primary writes for an item the Desk took is still sent: a later word of Dan's or the Manager's overrides the
Desk's.

``advance(seats, role)`` is the keeper's step for duty kind ``batch`` (S-B's registry calls it); ``oc.sh inbox_agent
tick --now`` runs the same step by hand. ``compose_batch`` and ``parse_reply`` are the batch's two text formats;
``desk_batch`` is the Desk's input.
"""
from __future__ import annotations

from collections.abc import Mapping
import contextlib
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any
import uuid

from manager_session_ids import format_short_stamp, import_historical_title
from published_source import stable_entry

from ..door import SENDS_ENV
from ..store import STORE_DIR_ENV, Store
from . import policy, queue

DESK = "desk"            # an item the Desk accepted, and a batch whose every item it accepted
OFFERING = "offering"    # the batch's Desk record while its offer child runs (with token, dir, unit)
CLAIMED = "claimed"      # cmd_run claimed the batch before calling start_seat (session + first_input_uuid recorded)
ACCEPTED = "accepted"    # the Desk seat launched and owns the batch (monotonic, preserved across reconciliation)
RELEASED = "released"    # cmd_run failed to start a seat (SeatError, exit 3); reconciler hands batch to primary
WITHDRAWN = "withdrawn"  # reconciler withdrew a dead claimed offer after two positive absent host reads
OWED = "owed"            # an urgent batch's Desk record once its at-once copy is written: the offer follows the send
DESK_TIMEOUT = 120.0     # one offer wrapper gets this long (reconcile_offers stops a live unit past this)
DESK_CLAIM = DESK_TIMEOUT + 60.0   # an offering row with no `started` (or legacy tokenless) past this goes unknown
OFFER_UNIT_PREFIX = "oc-desk-offer-"
OFFERS_DIR_NAME = "desk-offers"
ORPHAN_OFFER_AGE = 86400.0         # hourly housekeeping removes unnamed offer folders older than one day
MAX_UNANSWERED_REASKS = 3          # W2-B P5: a genuinely unanswered item stalls after this many unanswered asks
LAUNCHER = str(stable_entry("scripts/oc.sh", origin=__file__))
WRAPPER = str(Path(__file__).resolve().with_name("offer_wrapper.py"))
REPO = Path(__file__).resolve().parents[3]
DESK_FIELDS = ("sender", "sender_kind", "program", "reply", "sid", "verb", "under", "summary", "recommends", "asked",
               "decision_id")   # the item's one D-N rides through to the Desk untouched (pure dict copy; no engine.dk here)
DELIVERED = "the steer WAS delivered"   # oc_steer's words when a steer went out and only its --record capture failed
TOKEN = "📥"
ARROW = r"(?:→|->|⟶|=>)"
TARGET = r"(?:(?:program|socket):)?\[ap:[A-Za-z0-9]+\]|session:\S+|(?:role:)?[a-z][a-z0-9_]*"
REPLY_LINE = re.compile(
    rf"^[\s>*•`-]*(?P<batch>B\d{{4,}})(?:\.(?P<item>\d+))?[*`]*\s*(?:"
    rf"{ARROW}\s*(?P<target>{TARGET})\s*"
    r"(?:\((?P<auth>rules,? under \[ap:[A-Za-z0-9]+\]|[Dd]an rules|[Aa]dds)\))?"
    r"\s*:\s*(?P<text>\S.*?)|\((?P<settle>noted|no reply|done|hold)\))[\s`*]*$")
UNSEEN = "not seen by the inbox"


def hhmm(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M")


def ap_core(handle) -> str | None:
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return m.group(1).upper() if m else None


def _reply_spec_raw(item: dict) -> dict:
    """Internal normalizer for ``reply_spec`` and ``reply_target``."""
    route = str(item.get("reply") or "").strip()
    prog_raw = str(item.get("program") or "").strip()
    sock_field = str(item.get("socket") or "").strip() or None
    sid_field = str(item.get("sid") or "").strip() or None

    # 1. Explicit role target (role: > everything else)
    for raw in (route, prog_raw):
        if raw.lower().startswith("role:"):
            role = raw.split(":", 1)[1].strip().lower()
            return {"target": f"role:{role}", "sid": None, "fallback_program": None, "legacy_steer_sid": False}
    if re.search(rf"{ARROW}\s*(?:role:)?allocator\b", route):
        return {"target": "role:allocator", "sid": None, "fallback_program": None, "legacy_steer_sid": False}

    # Parse legacy `oc.sh steer ...` command strings when present.
    steer_prog = steer_sid = steer_sock = steer_fb = None
    if "steer" in route:
        m_mgr = re.search(r"(?:^|\s)--manager(?:\s+(\S+))?", route)
        if m_mgr:
            role = (m_mgr.group(1) or "manager").strip().strip("\"'").lower()
            return {"target": f"role:{role}", "sid": None, "fallback_program": None, "legacy_steer_sid": False}
        m_sock_pos = re.search(r'oc\.sh steer\s+"?(socket:\[ap:[A-Za-z0-9]+\])"?', route)
        if m_sock_pos:
            steer_sock = m_sock_pos.group(1).split(":", 1)[1]
        else:
            m_pos = re.search(r'oc\.sh steer\s+"?(?:program:)?(\[ap:[A-Za-z0-9]+\])"?', route)
            if m_pos:
                steer_prog = m_pos.group(1)
        m_sid = re.search(r"(?:^|\s)--sid\s+(\S+)", route)
        if m_sid:
            steer_sid = m_sid.group(1).strip("\"'")
        m_sock = re.search(r'(?:^|\s)--socket\s+"?(\[ap:[A-Za-z0-9]+\])"?', route)
        if m_sock:
            steer_sock = m_sock.group(1)
        m_fb = re.search(r'(?:^|\s)--fallback-program\s+"?(\[ap:[A-Za-z0-9]+\])"?', route)
        if m_fb:
            steer_fb = m_fb.group(1)

    item_prog = prog_raw[len("program:"):].strip() if prog_raw.lower().startswith("program:") else (prog_raw or None)
    fb_prog = item_prog or steer_prog or steer_fb

    # 2. socket:[ap:S] (preserving program as fallback_program; NEVER strips socket: prefix!)
    if route.lower().startswith("socket:"):
        sock = route.split(":", 1)[1].strip()
        fb = fb_prog if fb_prog and ap_core(fb_prog) != ap_core(sock) else None
        return {"target": f"socket:{sock}", "sid": None, "fallback_program": fb, "legacy_steer_sid": False}
    if steer_sock:
        fb = fb_prog if fb_prog and ap_core(fb_prog) != ap_core(steer_sock) else None
        return {"target": f"socket:{steer_sock}", "sid": None, "fallback_program": fb, "legacy_steer_sid": False}
    if sock_field:
        sock = sock_field.split(":", 1)[1].strip() if sock_field.lower().startswith("socket:") else sock_field
        fb = fb_prog if fb_prog and ap_core(fb_prog) != ap_core(sock) else None
        return {"target": f"socket:{sock}", "sid": None, "fallback_program": fb, "legacy_steer_sid": False}

    # 3. session:<sid> / legacy --sid (preserving program as fallback_program)
    if route.lower().startswith("session:"):
        sid = route.split(":", 1)[1].strip()
        return {"target": f"session:{sid}", "sid": sid, "fallback_program": fb_prog, "legacy_steer_sid": False}
    if steer_sid:
        return {"target": f"session:{steer_sid}", "sid": steer_sid, "fallback_program": fb_prog,
                "legacy_steer_sid": True, "steer_prog": steer_prog}
    if sid_field:
        return {"target": f"session:{sid_field}", "sid": sid_field, "fallback_program": fb_prog,
                "legacy_steer_sid": False}

    # 4. program:[ap:P] / legacy program handle
    if route.lower().startswith("program:"):
        prog = route.split(":", 1)[1].strip()
        return {"target": f"program:{prog}", "sid": None, "fallback_program": None, "legacy_steer_sid": False}
    if steer_prog:
        return {"target": steer_prog, "sid": None, "fallback_program": None, "legacy_steer_sid": False}
    if item_prog:
        return {"target": item_prog, "sid": None, "fallback_program": None, "legacy_steer_sid": False}
    return {"target": None, "sid": None, "fallback_program": None, "legacy_steer_sid": False}


def reply_spec(item: dict) -> dict:
    """Normalize an inbox/Desk item's reply address with precedence ``role:`` > ``socket:[ap:S]`` > ``session:<sid>``
    > ``program:[ap:P]``, preserving ``fallback_program`` for socket/session targets and keeping canonical prefixes
    intact. Returns ``{"target", "sid", "fallback_program"}``."""
    raw = _reply_spec_raw(item)
    return {"target": raw["target"], "sid": raw["sid"], "fallback_program": raw["fallback_program"]}


# @beacon[
#   id=engine-seats@reply_target,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Extracts (target, sid) from an inbox item's reply address with precedence role: > socket:[ap:S] > session:<sid> > program:[ap:P], preserving canonical prefixes (never stripping socket: into bare [ap:S]) while retaining legacy steer-string compatibility.,
# ]
def reply_target(item: dict) -> tuple[str | None, str | None]:
    """(where the answer to this item goes, an exact worker session) from its reply address, else its program.
    Precedence: ``role:`` > ``socket:[ap:S]`` > ``session:<sid>`` > ``program:[ap:P]``. Preserves canonical
    ``role:`` / ``socket:`` / ``session:`` / ``program:`` prefixes so the socket discriminator is never lost."""
    spec = _reply_spec_raw(item)
    if spec.get("legacy_steer_sid") and spec.get("steer_prog"):
        return spec["steer_prog"], spec["sid"]
    return spec["target"], spec["sid"]


# @beacon[
#   id=engine-seats@compose_batch,
#   slice_labels=opc-engine,opc-allocator-agent,opc-desk-delivery,
#   kind=ast,
#   comment=The primary's batch text: one line per item with its sender, its reply ADDRESS as the primary answers it (→ allocator, → [ap:PROG]), summary and recommendation; optional repeat-stop details and the clean finish's (noted) hint only in room left under the send cap. No page instruction: a reply to a role reaches its holder now. When the Desk took some items, the rest keep their positions in the batch (B0141.2) and the head says how many went to the Desk, with its run. The batch row carrying this text has its typed seats_batches mirror (urgent, sent_at, settled_at, desk_state, desk_run_id, offer_token, offer_accepted_at_ms, item_count, message_id) written by queue._save on every change, never parsed back out of the text.,
# ]
def compose_batch(batch_id: str, items: list[dict], *, title: str, now: float, urgent: bool = False,
                  numbers: list[int] | None = None, desk: str | None = None) -> str:
    """Compose the required batch first so finish annotations cannot make it too long to send. ``numbers``: each
    item's position in the batch when the Desk took some of its items (default 1, 2, …); ``desk``: the head's words
    for what went to the Desk."""
    head = (f"{'⚡ Urgent' if urgent else '📦 Batch'} {batch_id} · {len(items)} item{'' if len(items) == 1 else 's'} · "
            f"{title} · {hhmm(now)} UTC" + (f" · {desk}" if desk else ""))
    lines = [head, ""]
    details, hints = [], []
    for k, item in zip(numbers or range(1, len(items) + 1), items):
        who = item.get("sender") or "?"
        raw_target = reply_target(item)[0]
        if raw_target and raw_target.startswith("role:"):
            target = raw_target[len("role:"):]
        elif raw_target and raw_target.startswith("program:"):
            target = raw_target[len("program:"):]
        else:
            target = raw_target
        where = f" → {target}" if target else ""
        again = f" · asked {item['asked']}× before" if item.get("asked") else ""
        rec = f" Recommends: {item['recommends']}" if item.get("recommends") else ""
        if item.get("sender_kind") == "doorbell":
            if detail := item.get("stop_detail"):
                details.append((len(lines), detail))
            if item.get("clean_finish"):
                hints.append((len(lines), " · `(noted)` if no reply is needed; a reply wakes the Conductor."))
        lines.append(f"{batch_id}.{k} · {who}{where} · {TOKEN}{item['n']} {hhmm(item['at'])}{again} · "
                     f"{item.get('summary') or ''}{rec}")
    lines += ["", f"Reply in your own chat, one line per item: `{batch_id}.N → TARGET: your words`, TARGET as the item "
                  "shows it (a program's root, or a standing role by name: `allocator`); after the target, "
                  "`(rules, under [ap:X])` for your ruling under that delegation, `(Dan rules)` for Dan's own: his "
                  "words, quoted, and at most one plain sentence of what they decide; anything you add goes on a "
                  "second line for the item with `(adds)`, sent in the same message as yours. "
                  f"`{batch_id}.N (noted)` settles it with no message, `{batch_id} (hold)` keeps them all. "
                  "I send only those lines, each under your own label; I ignore the rest."]
    if details or hints:
        from oc_steer import INBOX_CAP
        spare = INBOX_CAP - sum(map(len, lines)) - len(lines) + 1  # include the newline separators
        for index, extra in details + hints:
            if len(extra) <= spare:
                lines[index] += extra
                spare -= len(extra)
    return "\n".join(lines)


# @beacon[
#   id=engine-seats@parse_reply,
#   slice_labels=opc-engine,opc-allocator-agent,
#   kind=ast,
#   comment=The guard on the primary's batch reply: only lines that echo this batch's id count (`B0141.N → TARGET [(rules, under [ap:X]) | (Dan rules) | (adds)]: text`, `B0141.N (noted)`, `B0141 (hold)`); TARGET is a program's [ap:…] or a standing role's name. Every other line is ignored; a line naming an item the batch does not have is reported, never sent. An (adds) line joins its item's (Dan rules) line.,
# ]
def parse_reply(text: str, batch_id: str, size: int) -> tuple[list[dict], list[str]]:
    """→ (the batch's answer lines, the ignored lines that looked like answers but did not fit). An `(adds)` line is
    the primary's own reading of Dan's ruling: it rides the `(Dan rules)` line of the same item and target as its
    `adds`, and with no such line it is sent as the primary's own words."""
    lines, odd = [], []
    for raw in (text or "").splitlines():
        m = REPLY_LINE.match(raw)
        if not m:
            if re.search(rf"\b{re.escape(batch_id)}\b", raw) and re.search(ARROW, raw):
                odd.append(raw.strip())
            continue
        if m.group("batch") != batch_id:
            continue
        item = int(m.group("item")) if m.group("item") else None
        if item is not None and not 1 <= item <= size:
            odd.append(raw.strip())
            continue
        if m.group("settle"):
            if item is None and m.group("settle") != "hold":
                odd.append(raw.strip())
                continue
            lines.append({"item": item, "settle": "hold" if m.group("settle") == "hold" else "noted"})
            continue
        auth = (m.group("auth") or "").lower()
        kind = "dan" if auth == "dan rules" else "adds" if auth == "adds" else "rules" if auth else "writes"
        under = re.search(r"\[ap:[A-Za-z0-9]+\]", m.group("auth")).group(0) if kind == "rules" else None
        target = m.group("target")
        lines.append({"item": item, "target": target[len("role:"):] if target.startswith("role:") else target,
                      "kind": kind, "under": under, "text": m.group("text").strip()})
    rulings = {(line["item"], ap_core(line["target"]) or line["target"]): line for line in lines
               if line.get("kind") == "dan"}
    kept = []
    for line in lines:
        if line.get("kind") != "adds":
            kept.append(line)
        elif (ruling := rulings.get((line["item"], ap_core(line["target"]) or line["target"]))) is not None:
            ruling["adds"] = f"{ruling['adds']}\n\n{line['text']}" if ruling.get("adds") else line["text"]
        else:
            kept.append({**line, "kind": "writes"})
    return kept, odd


# @beacon[
#   id=engine-seats@advance,
#   slice_labels=opc-engine,opc-host-callers,opc-desk-delivery,
#   kind=ast,
#   comment=Advance the inbox batch state once per keeper pass or explicit tick: migrate the pre-W2-B open cohort first (_migrate_open_cohort: a saved legacy relay answer is enqueued once under batch-migrate:…, else its old failure count resets to 0), then reconcile in-flight detached Desk offers (batch.reconcile_offers), settle replied lines atomically (the Mail enqueue, seats_batch_replies and the answered item in ONE ("seats","msg") write), offer and send composed work for role:primary through the injected Mail (an offer child never blocks the pass), read outstanding replies once, or compose due items. Each eligible outstanding native batch reads its exact receipt plus state until completed, then its stored turn reply, even with no other active work; a batch whose recorded message is a Mail row resolves (delivered_to, native_message_id, delivered_at) from msg_messages before the read, so the reply comes from the conversation that actually took it and never from an integer row id, while an undelivered one waits without reading or expiring. Busy sends are the Mail worker's own hold, never a Manager re-ask and never a second batch; a replied batch is no longer with the primary, and unanswered work expires by the delivery window into a counted unanswered ask (stalled at MAX_UNANSWERED_REASKS). Before the cutover the resident producers (_send, _desk_note, the follow-up ask, _carry_over, _stall_item) fail closed on MailNotLive with no Mail row and no seats_* write. Preserve Desk-first questions, urgent at-once copies, once-only Mail keys and visible log-publication failures.,
# ]
def advance(seats, role: str = "inbox", duty=None, *, now: float | None = None, force: bool = False,
            primary=None, reader=None, relay=None, log=None, publisher=None,
            spawn=None, launcher=None, offers_dir=None, alive=None, stop_unit=None,
            host_receipt=None) -> str | None:
    """One step. ``force``: compose now whatever the window (`tick --now`). The world, injectable for tests:
    ``primary() → Tenure | None`` (a fresh adoption of the current primary; default oc_managers.adopt_primary, else
    the last adopted tenure), ``reader(conversation, message_id) → (verdict, text)`` (one read, no waiting),
    ``relay(**line) → (rc, output)`` (accepted for P7's caller and unused: Seats no longer relays a line by hand),
    ``log(event, **fields)``, ``publisher()``, ``spawn(argv, **kw)`` (default ``oc_usage_wake._SPAWN``; off while
    ``OC_ENGINE_SENDS=off``), ``launcher``, ``offers_dir``, ``alive``, ``stop_unit``, ``host_receipt``."""
    now = time.time() if now is None else now
    log = log or _log
    for line in _migrate_open_cohort(seats, role, now):
        log("batch-migrated", said=line)
    reconciled = reconcile_offers(seats, role, now=now, log=log, alive=alive, stop_unit=stop_unit,
                                  host_receipt=host_receipt)
    doc = queue.read(seats.store, role)
    out = sorted((b for b in doc["batches"].values() if b.get("state") in queue.OUT),
                 key=lambda b: (b.get("created_at") or 0, b["id"]))
    world = dict(now=now, primary=primary, reader=reader, relay=relay, log=log, publisher=publisher,
                 spawn=spawn, launcher=launcher, offers_dir=offers_dir)

    def combine(said: str | None) -> str | None:
        if reconciled and said:
            return "; ".join([*reconciled, said])
        if said:
            return said
        return "; ".join(reconciled) if reconciled else None

    for batch in (b for b in out if b["state"] == "replied"):   # a replied batch settles on its own pass and holds
        said = _settle(seats, role, batch, **world)              # no other batch back
        if said is not None:
            return combine(said)
    for batch in (b for b in out if b["state"] == "composed"):   # an offer running in a child (None) never blocks
        said = _send(seats, role, batch, **world)                # another composed urgent batch, reads, or compose
        if said is not None:
            return combine(said)
    reconciled_ids = {line.split(" ", 1)[0] for line in reconciled}
    for batch in (b for b in out if b["state"] == "sent"):   # each batch out is read: an urgent one may sit beside
        if _desk_owed(batch):   # an urgent batch's offer (and any note it owes) follows its copy: never read before it
            said = offer_to_desk(seats, role, batch, now=now, log=log, spawn=spawn, launcher=launcher,
                                 offers_dir=offers_dir)
            if said is not None:
                return combine(said)
            continue            # its offer runs in a detached child, or its note waits: its reply is read after
        if batch["id"] in reconciled_ids:
            continue            # its offer just settled on this pass: read its reply on the next pass
        said = _read(seats, role, batch, **world)
        if said is not None:
            return combine(said)
    with_primary = [b for b in out if b["state"] != "replied"]   # a replied batch has its answer: only relays remain
    if with_primary and not any(i["state"] == "urgent" for i in queue.waiting(doc)):
        return combine(None)   # one batch out at a time, except what the delivery table sends at once
    return combine(_compose(seats, role, now=now, force=force, log=log))


# ---------------------------------------------------------------------------------------------- the four steps

# @beacon[
#   id=engine-seats@_compose,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=The batch window: open one when items wait without it and compose at its due time, or at once when an item is urgent; one batch row per window with its items moved into it. An item unseen for twice the nudge duty interval is held as unseen first.,
# ]
def _compose(seats, role, *, now, force, log) -> str | None:
    decl = seats.roles.role(role)
    nudge = next((d for d in decl.duties if d.kind == "nudge" and d.after), None)
    holder = seats.holder(role)
    with queue.edit(seats.store, role) as doc:
        if nudge is not None:
            for item in queue.unseen(doc, older_than=2 * nudge.after, now=now):
                item.update(state="held", unseen=True, held_at=now,
                            summary=f"{UNSEEN} ({hhmm(item['at'])} UTC): {' '.join(str(item.get('text') or '').split())[:600]}")
        items = queue.waiting(doc)
        if not items:
            if doc.get("window"):
                doc["window"] = None
            return None
        due = queue.due(doc)
        if due is None:
            every = policy.window()
            doc["window"] = {"opened_at": now, "every": every, "why": "items waited without a window",
                             "due_at": now + every}
            due = now + every
        urgent = force or any(i["state"] == "urgent" for i in items)
        if not urgent and now < due:
            return None
        n = int(doc.get("next_batch") or 1)
        doc["next_batch"] = n + 1
        batch_id = f"B{n:04d}"
        title = holder.title if holder else decl.title or role
        text = compose_batch(batch_id, items, title=title, now=now, urgent=urgent)
        doc["batches"][batch_id] = {"id": batch_id, "role": role, "items": [i["n"] for i in items],
                                    "created_at": now, "urgent": urgent, "text": text, "state": "composed",
                                    "sender": title, "unseen": [i["n"] for i in items if i.get("unseen")]}
        doc["window"] = None
    log("composed", batch=batch_id, items=[i["n"] for i in items], urgent=urgent)
    return f"{batch_id} composed ({len(items)} item{'' if len(items) == 1 else 's'})"


def _send(seats, role, batch, *, now, primary, log, spawn=None, launcher=None, offers_dir=None, **_) -> str | None:
    mail = _live_mail(seats)   # W2-B WO-5: pre-cutover this returns before the offer, a Mail row or any seats_* write
    if mail is None:
        return f"{batch['id']} waits: Mail cutover_state is not live"
    offered = offer_to_desk(seats, role, batch, now=now, log=log, spawn=spawn, launcher=launcher,
                            offers_dir=offers_dir)
    if not isinstance(offered, dict):
        return offered   # offer child runs (None), or the Desk took every item: nothing for the primary
    batch = offered      # what goes to the primary now: what the Desk left, or an urgent batch's at-once copy
    first = (batch.get("desk") or {}).get("state") == OWED   # Dan's at-once rule: the copy goes before the Desk runs
    taken = [] if first else list((batch.get("desk") or {}).get("items") or [])
    found = None
    try:
        found = (primary or _adopted_primary)(seats)
    except Exception as error:  # noqa: BLE001 — an unreadable reading keeps the last adopted primary
        log("primary-unread", batch=batch["id"], why=" ".join(str(error).split())[:200])
    found = found or seats.holder("primary")
    if found is None:
        return f"{batch['id']} waits: no primary has been adopted"
    key = f"batch:{batch['id']}"
    message = _require_mail(seats).send(key=key, kind="batch", when="now" if batch.get("urgent") else "idle",
                                        sender="role:inbox", recipient="role:primary", program=None,
                                        body=batch["text"], authority="system", sender_actor="engine",
                                        sender_class="system", author_kind="system_notice", wake_landed=False)
    number = _number(found.title)
    with queue.edit(seats.store, role) as doc:
        doc["batches"][batch["id"]].update(state="sent", sent_at=now, conversation=found.session,
                                           message_id=message["id"], number=number,
                                           receipt=message["state"])
    log("batched", batch=batch["id"], items=batch["items"], urgent=batch.get("urgent"),
        to=found.title, conversation=found.session, message_id=message["id"], text=batch["text"],
        **({"desk": taken} if taken else {}),
        **({"desk_after": list(_held_refs(batch.get("desk") or {}))} if first else {}))
    said = (f"{batch['id']} sent to {found.title} ({message['state']})"
            + (f"; {len(taken)} with the Desk" if taken else ""))
    if first:   # the copy is out: now start the offer in a detached child, never holding the pass
        after = offer_to_desk(seats, role, queue.read(seats.store, role)["batches"][batch["id"]], now=now, log=log,
                              spawn=spawn, launcher=launcher, offers_dir=offers_dir)
        said += f"; {after}" if after else "; its offer runs in a child"
    return said


def _is_pending_offer(held: dict) -> bool:
    """True while an offer child is still running or awaiting reconciliation on its row."""
    state = held.get("state")
    if state in (OFFERING, CLAIMED):
        return True
    return bool(held.get("token")) and held.get("reconciled") is not True


# @beacon[
#   id=engine-seats@offer_to_desk,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=The inbox batch's offer to the Desk (P3 rev 2.6 §E3.1, spec UPUFQU §8.10), once per batch: decides what is offered (_as_offered, _left_to_desk) and Dan's at-once copy order (_copy_first) inside the pass, then commits the offering claim with a UUID token, folder and unit name before writing desk-batch/1 and starting the detached wrapper unit (oc-desk-offer-<token> through _offer and oc_usage_wake._SPAWN). Returns None immediately while the offer runs so the keeper pass never waits on a Desk start; batch.reconcile_offers settles the outcome on a later pass. OC_ENGINE_SENDS=off starts no child.,
# ]
def offer_to_desk(seats, role: str, batch: dict, *, now: float, log,
                  spawn=None, launcher=None, offers_dir=None) -> dict | None | str:
    """Decide and launch one batch's Desk offer in a detached child.

    A composed batch → the batch row as it now goes to the primary (already reconciled, skipped, sends-off, or
    ``owed``: an urgent batch's at-once copy written for ``_send``) or None while its detached offer child runs.
    A sent batch whose at-once copy is out → starts its detached offer (None) or sends any note it owes the primary
    once reconciled."""
    bid = batch["id"]
    after = batch.get("state") == "sent"   # an urgent batch whose at-once copy is out: the offer follows it
    held = batch.get("desk") or {}
    if _is_pending_offer(held):
        return None
    if after and held.get("state") != OWED:
        return _desk_note(seats, role, batch, now=now, log=log)   # offered & reconciled: only its note may still be owed
    if not after and held:
        return batch   # offered & reconciled before, or its at-once copy written (owed): that stands

    action = None
    final = None
    token = unit = None
    offer_dir: Path | None = None
    payload: dict | None = None
    refs: dict = {}
    copy_keep: list[int] = []
    with queue.edit(seats.store, role) as doc:
        row = doc["batches"].get(bid)
        if row is None or row.get("state") != batch.get("state"):
            return None   # another pass moved it on since this one read it
        held = row.get("desk") or {}
        if _is_pending_offer(held):
            return None
        if after and held.get("state") != OWED:
            action = "note"
        elif not after and held:
            return dict(row)
        else:
            items = {n: dict(doc["items"].get(str(n)) or {}) for n in row.get("items") or []}
            if after:
                refs = {ref: n for ref, n in _held_refs(held).items()
                        if (items.get(n) or {}).get("state") in queue.OPEN}
                offered = [(ref, n, _as_offered(seats, items[n]) or items[n]) for ref, n in refs.items()]
            else:
                offered, refs = [], {}
                for k, n in enumerate(items, 1):
                    given = _as_offered(seats, items[n]) if items[n].get("state") in queue.OPEN else None
                    if given is not None:
                        refs[f"{bid}.{k}"] = n
                        offered.append((f"{bid}.{k}", n, given))
                left = _left_to_desk(items, refs)
                if (offered and any(i.get("state") == "urgent" and n not in left for n, i in items.items())
                        and not _desk_off(spawn)):
                    final, copy_keep = _write_copy_first(doc, row, refs, now=now)
                    action = "owed"
            if action is None:
                if not offered:
                    row["desk"] = {
                        "state": "skipped", "items": [], "at": now, "reconciled": True,
                        "why": "nothing in it is the Desk's: each item is a standing role's (the allocator's own "
                               "notices too, while nobody holds it), has no address, or is settled",
                        **({"refs": held.get("refs") or {}} if after else {}),
                    }
                    if after:
                        _owe_note(doc, row)
                    final, action = dict(row), "skipped"
                elif _desk_off(spawn):
                    row["desk"] = {
                        "state": "failed", "exit": None, "items": [], "at": now, "reconciled": True,
                        "why": f"not offered: the engine's live sends are off ({SENDS_ENV}=off)",
                        **({"refs": held.get("refs") or {}} if after else {}),
                    }
                    if after:
                        _owe_note(doc, row)
                    final, action = dict(row), "off"
                else:
                    routed = {ref: given["reply"] for ref, n, given in offered
                              if given.get("reply") != items[n].get("reply")}
                    token = str(uuid.uuid4())
                    unit = f"{OFFER_UNIT_PREFIX}{token}"
                    offer_dir = offers_root(seats.store, offers_dir=offers_dir) / token
                    row["desk"] = {
                        "state": OFFERING, "at": now, "token": token, "dir": str(offer_dir),
                        "unit": unit, "refs": refs,
                        **({"routed": routed} if routed else {}),
                        **({"after": True} if after else {}),
                    }
                    payload = desk_batch(bid, offered, now=now)
                    action = "spawn"

    if action == "note":
        row = queue.read(seats.store, role)["batches"][bid]
        return _desk_note(seats, role, row, now=now, log=log)
    if action == "owed":
        log("desk", batch=bid, state=OWED, refs=list(refs), left=copy_keep)
        return final
    if action in ("skipped", "off"):
        log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")},
            left=list(final.get("items") or []))
        return _desk_note(seats, role, final, now=now, log=log) if after else final
    store_dir = Path(seats.store.path).parent if getattr(seats.store, "path", None) is not None else None
    _offer(offer_dir, payload, token=token, role=role, batch_id=bid, unit=unit,
           store_dir=store_dir, spawn=spawn, launcher=launcher)
    return None


def _write_copy_first(doc: dict, row: dict, refs: dict, *, now: float) -> tuple[dict, list[int]]:
    """Write an urgent batch's at-once copy inside an open queue.edit transaction → (final row, kept items)."""
    bid = row["id"]
    withheld = _left_to_desk({n: doc["items"].get(str(n)) or {} for n in row["items"]}, refs)
    named = [ref for ref, n in refs.items() if n not in withheld]
    keep = [n for n in row["items"] if n not in withheld]
    position = {n: k for k, n in enumerate(row["items"], 1)}
    row["text"] = compose_batch(
        bid, [doc["items"].get(str(n)) or {"n": n, "at": row.get("created_at") or now} for n in keep],
        title=row.get("sender") or "Inbox", now=float(row.get("created_at") or now), urgent=True,
        numbers=[position[n] for n in keep], desk=_copy_head(named, len(withheld)))
    row["desk"] = {"state": OWED, "at": now, "refs": refs}
    return dict(row), keep


def _copy_first(seats, role: str, bid: str, refs: dict, *, now: float, log) -> dict:
    """An urgent batch's at-once copy, written before any Desk runs (Dan's at-once rule; the offer follows the send):
    every item of the batch but those it leaves to the Desk (``_left_to_desk``: what is offered and not urgent, and
    what is offered and the Desk's first, urgent or not: the allocator's own notices, a program's questions), under
    their own positions, its head naming each other urgent item the Desk is offered as the Desk's to answer, the copy
    for Dan's eyes. ``offer_to_desk`` writes it only when it keeps an urgent item, so it is never empty. The batch's
    Desk record becomes ``owed``, with exactly the refs the offer will carry → the row, for ``_send``."""
    with queue.edit(seats.store, role) as doc:
        final, keep = _write_copy_first(doc, doc["batches"][bid], refs, now=now)
    log("desk", batch=bid, state=OWED, refs=list(refs), left=keep)
    return final


def _copy_head(named: list[str], withheld: int) -> str:
    """The at-once copy's head words: how many items it leaves to the Desk, and each urgent item the Desk is offered,
    named as the Desk's to answer, the copy for Dan's eyes."""
    words = [f"{withheld} more with the Desk"] if withheld else []
    if named:
        one = len(named) == 1
        words.append(f"{', '.join(named)} {'is' if one else 'are'} with the Desk{' too' if withheld else ''}: it "
                     f"answers {'the program' if one else 'their programs'}, and this copy is for Dan's eyes: answer "
                     f"{'it' if one else 'them'} `(noted)`, or your own line overrules the Desk")
    return "; ".join(words)


def _owe_note(doc: dict, row: dict) -> None:
    """Inside the edit that records an urgent batch's offer: when the Desk did not take everything the at-once copy
    left to it (exit 3, any other exit, no answer, an offer whose process died, an item it declined), the primary is
    owed one more message: every item of the batch the Desk did not take, under its own position (when it took none,
    the whole batch as composed), its head saying so. ``_desk_note`` sends it; the batch's reply is read from it."""
    held = row["desk"]
    taken = set(held.get("items") or [])
    left = [ref for ref, n in _held_refs(held).items()
            if n not in taken and (doc["items"].get(str(n)) or {}).get("state") in queue.OPEN]
    if not left:
        return
    rest = [n for n in row.get("items") or [] if n not in taken]
    position = {n: k for k, n in enumerate(row["items"], 1)}
    if taken:
        head = (f"{len(taken)} with the Desk ({held.get('run') or held.get('label') or 'the Desk'}); it did not take "
                f"{', '.join(left)}: {'it is' if len(left) == 1 else 'they are'} yours")
    else:
        why = _tail(held.get("why"), 160)
        head = (f"the Desk did not take {', '.join(left)} ({held.get('state')}{': ' + why if why else ''}): every "
                "item is yours, as composed")
    held["note"] = {"state": "owed", "text": compose_batch(
        row["id"], [doc["items"].get(str(n)) or {"n": n, "at": row.get("created_at") or 0} for n in rest],
        title=row.get("sender") or "Inbox", now=float(row.get("created_at") or 0), urgent=True,
        numbers=[position[n] for n in rest], desk=f"{head}; only your reply to this message is read")}


def _desk_note(seats, role: str, batch: dict, *, now: float, log) -> str | None:
    """The message ``_owe_note`` wrote, sent once (key ``batch:B0141:desk``, at once) to the conversation the at-once
    copy went to; the batch's reply is then read from it (``reply_to``) → what it did, or None when nothing is owed."""
    bid = batch["id"]
    note = (batch.get("desk") or {}).get("note") or {}
    if note.get("state") != "owed":
        return None
    mail = _live_mail(seats)   # W2-B WO-5: no Mail row and no batch state pre-cutover
    if mail is None:
        return f"{bid}: waits: Mail cutover_state is not live"
    message = mail.send(key=f"batch:{bid}:desk", kind="batch", when="now",
                        sender="role:inbox", recipient=f"session:{batch['conversation']}",
                        program=None, body=note["text"], authority="system",
                        sender_actor="engine", sender_class="system",
                        author_kind="system_notice", wake_landed=False)
    with queue.edit(seats.store, role) as doc:
        row = doc["batches"][bid]
        row["desk"]["note"].update(state="sent", at=now, message_id=message["id"], receipt=message["state"])
        row["reply_to"] = message["id"]
    log("desk-note", batch=bid, conversation=batch["conversation"], message_id=message["id"], text=note["text"])
    return f"{bid}: what the Desk did not take went to the primary ({message['state']}); its reply is read from that"


def _held_refs(held: dict) -> dict:
    """The refs an urgent batch's copy left to the Desk ({ref: item number}) in the batch's own order: the store
    keeps JSON with sorted keys, so ``B0141.10`` would come before ``B0141.2``."""
    return dict(sorted((held.get("refs") or {}).items(), key=lambda ref: int(ref[0].rsplit(".", 1)[1])))


def _desk_owed(batch: dict) -> bool:
    """A sent batch whose Desk step is unfinished: an urgent batch's offer that follows its at-once copy (owed,
    offering, claimed, or unreconciled), or the note that offer owes the primary."""
    held = batch.get("desk") or {}
    return held.get("state") == OWED or _is_pending_offer(held) or (held.get("note") or {}).get("state") == "owed"


def desk_batch(batch_id: str, offered: list[tuple[str, int, dict]], *, now: float) -> dict:
    """The Desk's input, ``desk-batch/1`` (spec [ap:UPUFQU] §2.8): ``offered`` is each (ref, item number, item) the
    batch offers, its ref the item's position in the batch (``B0141.2``), the number the primary's text gives it, the
    item as the offer carries it (``_as_offered``: an allocator's own notice with ``reply: "role:allocator"``). ``urgent``: the
    delivery table sends it at once; ``primary_copy``: the primary was sent it at once too (an urgent item that is not
    the Desk's first, which no offer is made before), a delivery fact for the Desk, never a sign that Dan read it."""
    items = []
    for ref, n, item in offered:
        entry = {"ref": ref, "inbox_n": n, **({"at": _iso(item["at"])} if item.get("at") is not None else {})}
        entry.update({key: item[key] for key in DESK_FIELDS if item.get(key) not in (None, "")})
        urgent = item.get("state") == "urgent"
        entry.update(text=str(item.get("text") or item.get("summary") or ""), urgent=urgent,
                     primary_copy=urgent and not _desk_first(item))
        items.append(entry)
    return {"format": "desk-batch/1", "batch": batch_id, "source": "engine", "made_at": _iso(now), "items": items}


# @beacon[
#   id=engine-seats@as_offered,
#   slice_labels=opc-engine,opc-desk-delivery,opc-addressing,
#   kind=ast,
#   comment=Shapes one inbox item for offer_to_desk: passes an allocator's own notice directly with reply 'role:allocator' (no [ap:<page>] materialization workaround; requires a live allocator holder) while stripping any stray program/sid and keeping non-allocator role targets with the primary. The item's one decision id (decision_id, the docket's D-N) rides through untouched on either branch: the stored item goes as stored, the allocator's copy keeps every key but program/sid, and desk_batch carries it into desk-batch/1 (DESK_FIELDS) as a pure dict value — never an engine.dk import here.,
# ]
def _as_offered(seats, item: dict) -> dict | None:
    """The item as the Desk's offer carries it, or None when it is not the Desk's. An item with an address (a program or
    a reply address) that no standing role answers (``_role_of``) goes as stored, its ``decision_id`` included as
    stored. The allocator's own notice, whose answer goes to the allocator role, goes too (Dan's ruling [ap:F8AWGW]),
    carrying ``reply: "role:allocator"`` directly (no ``[ap:PAGE]`` materialization workaround; ``oc_desk`` accepts
    offered allocator own notices and routes rulings to ``role:allocator``, resolved to the current holder at delivery
    time). Any stray ``program`` or ``sid`` is omitted on the offer's copy so ``role:allocator`` is its only address;
    the stored item stays untouched, and its ``decision_id`` is kept (a plain dict value: the docket is never imported
    here). With nobody holding the allocator (or an unreadable holder), its notice is not offered and stays with the
    primary. A message another sender addresses to the allocator (``role:allocator``, the allocator's page) is no
    notice of the allocator's own: it stays with the primary, as every item another standing role answers does."""
    if not (item.get("program") or item.get("reply")):
        return None
    answered_by = _role_of(seats, item)
    if answered_by is None:
        return item
    if answered_by != "allocator" or not _allocator_notice(item):
        return None
    try:
        holder = seats.holder("allocator")
    except Exception:  # noqa: BLE001 — an unreadable holder offers nothing of the allocator's: the primary's path
        return None
    if holder is None:
        return None
    return {**{k: v for k, v in item.items() if k not in ("program", "sid")}, "reply": "role:allocator"}


def _allocator_notice(item: dict) -> bool:
    """The allocator's own notice, read from the item's structured sender kind (``allocator``), which only the
    allocator's own admission writes (oc_steer.run_inbox for ``oc.sh steer --manager --allocator``, and the queue's
    migration of its legacy items); never from a display phrase or from the item's address."""
    return item.get("sender_kind") == "allocator"


def _desk_first(item: dict) -> bool:
    """An item the Desk is offered before the primary sees it even when it is urgent: no at-once copy carries it, and
    an urgent one the Desk does not take reaches the primary at once. The allocator's own notice (Dan's ruling
    [ap:F8AWGW]); a
    message the inbox held by the delivery table's ``hold`` row (``delivery_kind``, written by
    ``oc_inbox_agent.hold``: a program's question, or a HALT stated only in its words, which nothing structured tells
    apart from a question); a watch's ``question`` ring (``ring_kind``, written by ``oc_inbox_agent.ring``). Dan's rule
    [ap:C7XHYT]: a question reaches the Desk before it reaches him. A recorded HALT, a PARTIAL, a finish, a death, an
    error stop, ``hold --urgent``, a message for Dan and an item held before these kinds were recorded keep the copy."""
    return (_allocator_notice(item) or item.get("delivery_kind") == "hold"
            or item.get("ring_kind") == "question")


def _left_to_desk(items: dict, refs: dict) -> list[int]:
    """The offered items (``refs``: {ref: item number}) an urgent batch's at-once copy leaves to the Desk, in the refs'
    order: each that is not urgent, and each that is the Desk's first, urgent or not (``_desk_first``: the
    allocator's own notices, a program's questions; they go to the Desk, not to Dan's eyes). ``items``: item number →
    item. The copy keeps every other item of the batch."""
    return [n for n in refs.values()
            if (items.get(n) or {}).get("state") != "urgent" or _desk_first(items.get(n) or {})]


def _role_of(seats, item: dict) -> str | None:
    """The standing role an item's answer goes to, or None. Such an item stays with the primary and is never offered to
    the Desk (spec [ap:UPUFQU] §8.10), except the allocator's own notice (``_as_offered``): its reply address names a
    role (``role:allocator``, the ``→ allocator`` form, a steer line to ``--manager``), or its target is a role
    holder's page or session (``seats.resolve``)."""
    route, program = str(item.get("reply") or ""), str(item.get("program") or "")
    for text in (route, program):
        if text.lower().startswith("role:"):
            return text.split(":", 1)[1] or "role"
    if re.search(rf"{ARROW}\s*(?:role:)?allocator\b", route):
        return "allocator"
    if re.search(r"(?:^|\s)--manager\b", route):
        return "manager"
    target = reply_target(item)[0]
    if not target:
        return None
    try:
        found = seats.resolve(target)
    except Exception:  # noqa: BLE001 — an address no role resolves names no role: it is a program's or a socket's
        return None
    return found.role if found.kind == "role" else None


def offers_root(store, *, offers_dir: str | os.PathLike | None = None) -> Path:
    """Directory holding detached Desk offer folders (beside the engine store on WSL ext4)."""
    if offers_dir is not None:
        return Path(offers_dir)
    path = getattr(store, "path", None)
    if path is not None:
        return Path(path).parent / OFFERS_DIR_NAME
    return Path(tempfile.gettempdir()) / "opencode-companion-desk-offers"


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


# @beacon[
#   id=engine-seats@_offer,
#   slice_labels=opc-desk-delivery,opc-engine,
#   kind=ast,
#   comment=Writes desk-batch/1 atomically into the offer folder and starts offer_wrapper.py as its own detached transient systemd user unit (oc-desk-offer-<token>) through oc_usage_wake._SPAWN so the keeper pass never waits on oc.sh desk run.,
# ]
def _offer(offer_dir: Path, payload: dict, *, token: str, role: str, batch_id: str, unit: str,
           store_dir: Path | None = None, spawn=None, launcher: str | None = None) -> None:
    """Write ``payload`` (desk-batch/1) into ``offer_dir`` and start the detached wrapper in its own transient
    systemd user unit (``oc-desk-offer-<token>`` via ``oc_usage_wake._SPAWN``). Never waits for ``desk run``."""
    batch_file = offer_dir / "batch.json"
    _write_json_atomic(batch_file, payload)
    argv = [
        sys.executable, WRAPPER,
        "--dir", str(offer_dir),
        "--batch-file", str(batch_file),
        "--offer-token", token,
        "--offer-role", role,
        "--offer-batch", batch_id,
        "--unit", unit,
    ]
    use_launcher = launcher if launcher is not None else LAUNCHER
    if use_launcher:
        argv += ["--launcher", str(use_launcher)]
    import oc_usage_wake
    import service_env
    env = service_env.child_environment()[0]
    if store_dir is not None:
        env[STORE_DIR_ENV] = str(store_dir)
    (spawn or oc_usage_wake._SPAWN)(
        argv, env=env, cwd=str(REPO), unit_prefix=OFFER_UNIT_PREFIX, unit_name=unit,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
    )


# ------------------------------------------------------------------ monotonic offer ownership & reconciliation (P3 E3.1)

def _user_env() -> dict:
    """Match oc_engine._user_env locally: a system service (oc-engine.service) lacks XDG_RUNTIME_DIR."""
    return {**os.environ, "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"}


def _proc_start(pid: int) -> int | None:
    """Process start time in clock ticks (/proc/<pid>/stat field 22), or None if absent/zombie/dead."""
    try:
        text = Path(f"/proc/{int(pid)}/stat").read_bytes().decode("utf-8", "replace")
        fields = text[text.rfind(")") + 2:].split()
        if fields and fields[0] in ("Z", "X"):
            return None
        return int(fields[19])
    except Exception:  # noqa: BLE001 — gone or unreadable
        return None


def _proc_alive(started: dict | None) -> bool:
    if not isinstance(started, dict) or not started.get("pid"):
        return False
    cur = _proc_start(int(started["pid"]))
    if cur is None:
        return False
    if started.get("start") is not None:
        return cur == int(started["start"])
    return True


def _unit_active(unit: str | None) -> bool | None:
    """True if systemd user unit is active/activating/deactivating, False if inactive/failed, None if unreadable."""
    if not unit or not shutil.which("systemctl"):
        return False
    name = unit if unit.endswith(".service") else f"{unit}.service"
    try:
        done = subprocess.run(["systemctl", "--user", "is-active", name], capture_output=True, text=True,
                              timeout=10, env=_user_env(), check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    state = (done.stdout or "").strip().splitlines()
    word = state[0].strip() if state else ""
    if word in ("active", "activating", "reloading", "deactivating"):
        return True
    if word in ("inactive", "failed", "dead"):
        return False
    return None


def _wrapper_alive(held: dict, started: dict | None, *, alive=None) -> bool | None:
    if alive is not None:
        return alive(held, started)
    if started is not None:
        if started.get("unit"):
            u = _unit_active(started["unit"])
            if u is True:
                return True
            if u is None:
                return None
            return _proc_alive(started)
        return _proc_alive(started)
    if os.environ.get("INVOCATION_ID") and held.get("unit"):
        return _unit_active(held["unit"])
    return False


def _stop_wrapper(unit: str | None, started: dict | None, *, stop_unit=None) -> None:
    if stop_unit is not None:
        stop_unit(unit, started)
        return
    if unit and (started is None or started.get("unit") or os.environ.get("INVOCATION_ID")) and shutil.which("systemctl"):
        name = unit if unit.endswith(".service") else f"{unit}.service"
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["systemctl", "--user", "stop", name], capture_output=True, text=True,
                           timeout=15, env=_user_env(), check=False)
    if started and _proc_alive(started):
        pid = int(started["pid"])
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.kill(pid, signal.SIGTERM)


def _read_started(offer_dir: Path | None) -> dict | None:
    if offer_dir is None:
        return None
    try:
        data = json.loads((offer_dir / "started").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _read_exit(offer_dir: Path | None) -> dict | None:
    if offer_dir is None:
        return None
    try:
        data = json.loads((offer_dir / "exit").read_text(encoding="utf-8"))
        if isinstance(data, dict) and "code" in data:
            return data
        if isinstance(data, int) or data is None:
            return {"code": data}
    except (OSError, ValueError):
        pass
    return None


def _read_text_quiet(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _reclaim_folder(offer_dir: Path | None) -> None:
    if offer_dir is not None:
        shutil.rmtree(offer_dir, ignore_errors=True)


# @beacon[
#   id=engine-seats-batch@_host_receipt,
#   slice_labels=opc-desk-delivery,
#   kind=ast,
#   comment=Reconcile the claimed Desk offer by its exact Claude or OpenCode input receipt; pending or delivered native evidence accepts the offer while only positive absence permits withdrawal and read failures remain errors.,
# ]
def _host_receipt(session: str | None, first_input_uuid: str | None) -> str:
    """Read the exact native input receipt on Claude or OpenCode; unread is never positive absence."""
    if not session or not first_input_uuid:
        return "absent"
    try:
        if session.startswith("ses_"):
            from oc_client import prompt_evidence
            state, _ = prompt_evidence(session, first_input_uuid)
            return "accepted" if state in ("pending", "delivered") else "absent" if state == "missing" else "error"
        import oc_claude
        from oc_backend import SeatError
        from claude_headless.errors import EXECUTION_NOT_FOUND
        host = oc_claude.connect(require_seats=False, wait=False)
        receipt = host.call("receipt", execution_id=session, message_uuid=first_input_uuid, wait=False)
    except Exception as error:  # noqa: BLE001
        try:
            from oc_backend import SeatError
            from claude_headless.errors import EXECUTION_NOT_FOUND
            if isinstance(error, SeatError) and not error.lost and error.code == EXECUTION_NOT_FOUND:
                return "absent"
        except Exception:  # noqa: BLE001
            pass
        return "error"
    if receipt is None:
        return "absent"
    if isinstance(receipt, dict):
        if (receipt.get("withheld") or receipt.get("status") in ("withheld", "cancelled")) and not any(
                receipt.get(k) for k in ("acknowledged", "delivered", "started", "completed")):
            return "absent"
        return "accepted"
    return "error"


def claim_offer(store: Store, *, role: str, batch_id: str, token: str, run: str, label: str,
                session: str, first_input_uuid: str, accepted_refs: list[str] | set[str],
                now: float | None = None) -> bool | str:
    """One monotonic CAS inside ``queue.edit``: ``offering(T) → claimed(T)``.

    Returns True on claim success, False if the row moved or token mismatched (caller starts no seat),
    or ``'none'`` when none of the offered refs were accepted."""
    at = time.time() if now is None else now
    accepted_set = set(accepted_refs)
    with queue.edit(store, role) as doc:
        row = doc["batches"].get(batch_id)
        held = (row or {}).get("desk") or {}
        if row is None or held.get("state") != OFFERING or held.get("token") != token:
            return False
        taken = [n for ref, n in _held_refs(held).items() if ref in accepted_set]
        if not taken:
            return "none"
        row["desk"] = {
            **held,
            "state": CLAIMED,
            "run": run,
            "label": label,
            "session": session,
            "first_input_uuid": first_input_uuid,
            "items": taken,
            "claimed_at": at,
        }
        return True


def accept_offer(store: Store, *, role: str, batch_id: str, token: str, run: str,
                 now: float | None = None) -> bool:
    """One monotonic CAS inside ``queue.edit``: ``claimed(T) → accepted(T)`` after Desk seat launch succeeds."""
    at = time.time() if now is None else now
    with queue.edit(store, role) as doc:
        row = doc["batches"].get(batch_id)
        held = (row or {}).get("desk") or {}
        if row is None or held.get("token") != token or held.get("run") != run:
            return False
        if held.get("state") == CLAIMED:
            row["desk"] = {**held, "state": ACCEPTED, "accepted_at": at,
                           "offer_accepted_at_ms": round(float(at) * 1000), "exit": 0}
            return True
        if held.get("state") == ACCEPTED:
            held.setdefault("exit", 0)
            held.setdefault("accepted_at", at)
            held.setdefault("offer_accepted_at_ms", round(float(held["accepted_at"]) * 1000))
            return True
        return False


def release_offer(store: Store, *, role: str, batch_id: str, token: str, run: str, why: str,
                  exit_code: int = 3, now: float | None = None) -> bool:
    """One monotonic CAS inside ``queue.edit``: ``claimed(T) → released(T)`` after ``SeatError``."""
    at = time.time() if now is None else now
    with queue.edit(store, role) as doc:
        row = doc["batches"].get(batch_id)
        held = (row or {}).get("desk") or {}
        if row is None or held.get("state") != CLAIMED or held.get("token") != token or held.get("run") != run:
            return False
        row["desk"] = {**held, "state": RELEASED, "exit": exit_code, "why": why, "released_at": at}
        return True


# @beacon[
#   id=engine-seats@confirm_offer,
#   slice_labels=opc-desk-delivery,opc-engine,
#   kind=ast,
#   comment=The one shared linearization point (P3 E3.1 + P4 S10.2) serializing Desk rulings/finish against offer withdrawal inside queue.edit on seats_batches(role, batch): returns 'ok' if accepted for (token, run), atomically promotes claimed -> accepted (stamping accepted_at and the typed offer_accepted_at_ms the sweep reads) and returns 'ok', else returns 'withdrawn'. Transient engine-store lock errors propagate so a retried desk rule or desk finish sees the same offer state and can still act on it.,
# ]
def confirm_offer(store: Store | None, offer: Mapping | None, *, now: float | None = None) -> str:
    """Verify (and promote ``claimed → accepted``) Desk offer ownership inside one ``queue.edit`` transaction.

    Enforced at ``oc_desk.cmd_rule`` and ``oc_desk.cmd_finish``.
    Returns ``'ok'`` or ``'withdrawn'``. Transient store lock errors propagate unmodified."""
    if not isinstance(offer, Mapping):
        return WITHDRAWN
    role, batch_id, token, run = (offer.get(k) for k in ("role", "batch", "token", "run"))
    if not all(isinstance(v, str) and v for v in (role, batch_id, token, run)):
        return WITHDRAWN

    def check(st: Store) -> str:
        with queue.edit(st, role) as doc:
            row = doc["batches"].get(batch_id)
            desk = (row or {}).get("desk") or {}
            if row is not None and desk.get("token") == token and desk.get("run") == run:
                if desk.get("state") == ACCEPTED:
                    return "ok"
                if desk.get("state") == CLAIMED:
                    desk["state"] = ACCEPTED
                    desk["accepted_at"] = time.time() if now is None else now
                    desk["offer_accepted_at_ms"] = round(float(desk["accepted_at"]) * 1000)
                    return "ok"
            return WITHDRAWN

    if store is not None:
        return check(store)
    with Store.open() as opened:
        return check(opened)


def _settle_accepted(doc: dict, row: dict, cur: dict, *, now: float) -> tuple[list[int], list[int], str, bool]:
    """Inside ``queue.edit``: apply an accepted offer's items while preserving ``state == 'accepted'``, ``token`` and
    ``run`` so subsequent ``confirm_offer`` calls keep authorizing rulings."""
    bid = row["id"]
    after = bool(cur.get("after")) or row.get("state") == "sent"
    taken = [n for n in cur.get("items") or [] if (doc["items"].get(str(n)) or {}).get("state") in queue.OPEN]
    run = cur.get("run") or cur.get("label") or "the Desk"
    for n in taken:
        doc["items"][str(n)].update(state=DESK, batch=bid, settled_at=now, desk_run=run)
    rest = [n for n in row.get("items") or [] if n not in taken]
    row["desk"] = {
        **cur,
        "state": ACCEPTED,
        "items": taken,
        "reconciled": True,
        "reconciled_at": now,
    }
    if after:
        _owe_note(doc, row)
    elif taken and rest:
        position = {n: k for k, n in enumerate(row["items"], 1)}
        row["text"] = compose_batch(
            bid, [doc["items"].get(str(n)) or {"n": n, "at": row.get("created_at") or now} for n in rest],
            title=row.get("sender") or "Inbox", now=float(row.get("created_at") or now),
            urgent=bool(row.get("urgent")), numbers=[position[n] for n in rest],
            desk=f"{len(taken)} more with the Desk ({run})")
    elif taken:
        row.update(state=DESK, answered_at=now, left=[], settled_at=now)
    return taken, rest, run, after


def _accepted_summary(bid: str, taken: list[int], rest: list[int], run: str, after: bool, desk: dict) -> str | None:
    if after:
        if taken:
            return f"{bid} offered after its at-once copy: {len(taken)} with the Desk ({run})"
        return None
    if taken and not rest:
        return f"{bid} with the Desk: all {len(taken)} item{'' if len(taken) == 1 else 's'} ({run}), none for the primary"
    return None


def _after_none_summary(bid: str, desk: dict) -> str:
    why = _tail(desk.get("why"), 120)
    return (f"{bid} offered after its at-once copy: the Desk took none "
            f"({desk.get('state')}{': ' + why if why else ''})")


# @beacon[
#   id=engine-seats@reconcile_offers,
#   slice_labels=opc-desk-delivery,opc-engine,
#   kind=ast,
#   comment=Reconciles every unreconciled Desk offer row each keeper pass before compose or send (P3 rev 2.6 §E3.1): settles accepted (preserving state='accepted', token and run for confirm_offer), settles released, applies offering exits once by CAS, withdraws timed-out/dead offering rows, stops hung claimed wrappers past DESK_TIMEOUT and queries host receipts for dead/stopped claimed wrappers (two positive absences -> withdrawn), handles legacy tokenless offering rows, stops wrapper units by name and removes settled offer folders.,
# ]
def reconcile_offers(seats, role: str = "inbox", *, now: float | None = None, log=None,
                     alive=None, stop_unit=None, host_receipt=None) -> list[str]:
    """Reconcile all Desk offer rows for ``role`` before composing or sending → list of settled summary lines."""
    now = time.time() if now is None else now
    log = log or _log
    doc = queue.read(seats.store, role)
    did: list[str] = []
    batches = sorted(doc["batches"].values(), key=lambda b: (b.get("created_at") or 0, b["id"]))
    for batch_row in batches:
        bid = batch_row["id"]
        held = batch_row.get("desk") or {}
        if not held:
            continue
        token = held.get("token")
        # Activation rule: a legacy token-less `offering` row follows today's DESK_CLAIM → unknown rule.
        if held.get("state") == OFFERING and not token:
            if now - float(held.get("at") or 0) < DESK_CLAIM:
                continue
            final = None
            with queue.edit(seats.store, role) as d:
                row = d["batches"].get(bid)
                cur = (row or {}).get("desk") or {}
                if row is not None and cur.get("state") == OFFERING and not cur.get("token"):
                    row["desk"] = {
                        **cur, "state": "unknown", "items": [], "done_at": now,
                        "reconciled": True, "reconciled_at": now,
                        "why": "the offer's process ended before it recorded what the Desk said: the whole batch "
                               "goes to the primary",
                    }
                    if row.get("state") == "sent":
                        _owe_note(d, row)
                    final = dict(row)
            if final is not None:
                log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")})
            continue
        if not token:
            continue

        offer_dir = Path(held["dir"]) if held.get("dir") else None
        unit = held.get("unit") or f"{OFFER_UNIT_PREFIX}{token}"

        # Already reconciled: clean up any lingering folder or late exit (logged once).
        if held.get("reconciled") is True:
            if offer_dir is not None and offer_dir.exists():
                exit_info = _read_exit(offer_dir)
                if exit_info is not None and not held.get("late_exit_logged"):
                    log("desk-late-exit", batch=bid, token=token, state=held.get("state"), exit=exit_info.get("code"))
                    with queue.edit(seats.store, role) as d:
                        row = d["batches"].get(bid)
                        if row is not None and (row.get("desk") or {}).get("token") == token:
                            row["desk"]["late_exit_logged"] = True
                _stop_wrapper(unit, _read_started(offer_dir), stop_unit=stop_unit)
                _reclaim_folder(offer_dir)
            continue

        state = held.get("state")

        if state == ACCEPTED:
            _reconcile_accepted_row(seats, role, bid, token, unit, offer_dir, now=now, log=log,
                                    stop_unit=stop_unit, did=did)
            continue

        if state == RELEASED:
            _reconcile_released_row(seats, role, bid, token, unit, offer_dir, now=now, log=log,
                                    stop_unit=stop_unit, did=did)
            continue

        if state == OFFERING:
            exit_info = _read_exit(offer_dir)
            if exit_info is not None:
                _reconcile_offering_exit(seats, role, bid, token, unit, offer_dir, exit_info, now=now, log=log,
                                         stop_unit=stop_unit, did=did)
                continue
            started = _read_started(offer_dir)
            age = now - float(held.get("at") or 0)
            if started is None:
                if age < DESK_CLAIM:
                    continue
                why = f"the offer wrapper never started within {DESK_CLAIM:.0f} s: the whole batch goes to the primary"
                need_stop = True
            else:
                is_alive = _wrapper_alive(held, started, alive=alive)
                if is_alive is None:
                    continue
                if is_alive is True and age < DESK_TIMEOUT:
                    continue
                if is_alive is False:
                    # Re-check `exit` in case the wrapper wrote it right before exiting.
                    exit_info = _read_exit(offer_dir)
                    if exit_info is not None:
                        _reconcile_offering_exit(seats, role, bid, token, unit, offer_dir, exit_info, now=now,
                                                 log=log, stop_unit=stop_unit, did=did)
                        continue
                    why = "the offer wrapper exited without recording an outcome: the whole batch goes to the primary"
                    need_stop = False
                else:
                    why = (f"the offer wrapper did not finish in {DESK_TIMEOUT:.0f} s and was stopped: "
                           "the whole batch goes to the primary")
                    need_stop = True
            final = None
            with queue.edit(seats.store, role) as d:
                row = d["batches"].get(bid)
                cur = (row or {}).get("desk") or {}
                if row is not None and cur.get("state") == OFFERING and cur.get("token") == token and cur.get("reconciled") is not True:
                    row["desk"] = {
                        **cur, "state": "unknown", "items": [], "done_at": now,
                        "reconciled": True, "reconciled_at": now, "why": why,
                    }
                    if bool(cur.get("after")) or row.get("state") == "sent":
                        _owe_note(d, row)
                    final = dict(row)
            if final is not None:
                log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")})
                if need_stop:
                    _stop_wrapper(unit, started, stop_unit=stop_unit)
                _reclaim_folder(offer_dir)
            continue

        if state == CLAIMED:
            started = _read_started(offer_dir)
            is_alive = _wrapper_alive(held, started, alive=alive)
            if is_alive is None:
                continue
            claimed_at = float(held.get("claimed_at") or held.get("at") or 0)
            if is_alive is True:
                if now - claimed_at < DESK_TIMEOUT:
                    continue
                verdict = (host_receipt or _host_receipt)(held.get("session"), held.get("first_input_uuid"))
                if verdict == "accepted":
                    _promote_claimed_accepted(seats, role, bid, token, unit, offer_dir, started, now=now,
                                              log=log, stop_unit=stop_unit, did=did, stop_now=True)
                else:
                    # Stop the hung wrapper unit by name; retain the folder until the dead-wrapper check settles.
                    _stop_wrapper(unit, started, stop_unit=stop_unit)
                continue
            # Wrapper unit is confirmed inactive/gone: query host receipt for (session, first_input_uuid).
            verdict = (host_receipt or _host_receipt)(held.get("session"), held.get("first_input_uuid"))
            if verdict == "error":
                continue   # host unreachable/error: unknown; wait without incrementing absent_passes
            if verdict == "accepted":
                _promote_claimed_accepted(seats, role, bid, token, unit, offer_dir, started, now=now,
                                          log=log, stop_unit=stop_unit, did=did, stop_now=False)
                continue
            # Positive host absence: serialize withdrawal CAS against confirm_offer inside queue.edit.
            outcome_kind = "noop"
            final = None
            settled_info = None
            with queue.edit(seats.store, role) as d:
                row = d["batches"].get(bid)
                cur = (row or {}).get("desk") or {}
                if row is None or cur.get("token") != token or cur.get("reconciled") is True:
                    outcome_kind = "noop"
                elif cur.get("state") == ACCEPTED:
                    # confirm_offer (or cmd_run) won the CAS race! Settle as accepted; never withdraw.
                    taken, rest, run, after = _settle_accepted(d, row, cur, now=now)
                    final = dict(row)
                    settled_info = (taken, rest, run, after)
                    outcome_kind = "accepted"
                elif cur.get("state") == CLAIMED:
                    misses = int(cur.get("absent_passes") or 0) + 1
                    if misses < 2:
                        cur["absent_passes"] = misses
                        outcome_kind = "wait"
                    else:
                        row["desk"] = {
                            **cur, "state": WITHDRAWN, "items": [], "absent_passes": misses, "done_at": now,
                            "reconciled": True, "reconciled_at": now,
                            "why": "claimed wrapper gone and host confirmed no first-input receipt on two passes: "
                                   "the whole batch goes to the primary",
                        }
                        if bool(cur.get("after")) or row.get("state") == "sent":
                            _owe_note(d, row)
                        final = dict(row)
                        outcome_kind = "withdrawn"
            if outcome_kind == "accepted" and final is not None and settled_info is not None:
                taken, rest, run, after = settled_info
                log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")}, left=rest)
                _reclaim_folder(offer_dir)
                if line := _accepted_summary(bid, taken, rest, run, after, final["desk"]):
                    did.append(line)
            elif outcome_kind == "withdrawn" and final is not None:
                log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")})
                _reclaim_folder(offer_dir)
    return did


def _reconcile_accepted_row(seats, role: str, bid: str, token: str, unit: str, offer_dir: Path | None,
                            *, now: float, log, stop_unit, did: list[str]) -> None:
    final = None
    settled_info = None
    with queue.edit(seats.store, role) as d:
        row = d["batches"].get(bid)
        cur = (row or {}).get("desk") or {}
        if row is not None and cur.get("state") == ACCEPTED and cur.get("token") == token and cur.get("reconciled") is not True:
            taken, rest, run, after = _settle_accepted(d, row, cur, now=now)
            final = dict(row)
            settled_info = (taken, rest, run, after)
    if final is not None and settled_info is not None:
        taken, rest, run, after = settled_info
        log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")}, left=rest)
        _stop_wrapper(unit, _read_started(offer_dir), stop_unit=stop_unit)
        _reclaim_folder(offer_dir)
        if line := _accepted_summary(bid, taken, rest, run, after, final["desk"]):
            did.append(line)


def _reconcile_released_row(seats, role: str, bid: str, token: str, unit: str, offer_dir: Path | None,
                            *, now: float, log, stop_unit, did: list[str]) -> None:
    final = None
    after = False
    with queue.edit(seats.store, role) as d:
        row = d["batches"].get(bid)
        cur = (row or {}).get("desk") or {}
        if row is not None and cur.get("state") == RELEASED and cur.get("token") == token and cur.get("reconciled") is not True:
            final_state = "not started" if cur.get("exit") == 3 else "failed"
            row["desk"] = {
                **cur, "state": final_state, "items": [], "reconciled": True, "reconciled_at": now,
                "why": cur.get("why") or "the Desk could not start",
            }
            after = bool(cur.get("after")) or row.get("state") == "sent"
            if after:
                _owe_note(d, row)
            final = dict(row)
    if final is not None:
        log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")})
        _stop_wrapper(unit, _read_started(offer_dir), stop_unit=stop_unit)
        _reclaim_folder(offer_dir)
        if after:
            did.append(_after_none_summary(bid, final["desk"]))


def _reconcile_offering_exit(seats, role: str, bid: str, token: str, unit: str, offer_dir: Path | None,
                             exit_info: dict, *, now: float, log, stop_unit, did: list[str]) -> None:
    out = _read_text_quiet(offer_dir / "stdout") if offer_dir else ""
    err = _read_text_quiet(offer_dir / "stderr") if offer_dir else ""
    rc = exit_info.get("code")
    final = None
    settled_info = None
    late_exit = False
    moved_state = None
    with queue.edit(seats.store, role) as d:
        row = d["batches"].get(bid)
        cur = (row or {}).get("desk") or {}
        if row is None or cur.get("token") != token:
            return
        if cur.get("reconciled") is True:
            if not cur.get("late_exit_logged"):
                cur["late_exit_logged"] = True
                late_exit = True
                moved_state = cur.get("state")
        elif cur.get("state") == OFFERING:
            outcome = _outcome(rc, out, err, _held_refs(cur))
            if outcome.get("state") == ACCEPTED:
                taken, rest, run, after = _settle_accepted(d, row, {**cur, **outcome}, now=now)
                final = dict(row)
                settled_info = (taken, rest, run, after)
            else:
                row["desk"] = {**cur, **outcome, "items": [], "reconciled": True, "reconciled_at": now}
                if bool(cur.get("after")) or row.get("state") == "sent":
                    _owe_note(d, row)
                final = dict(row)
        elif cur.get("state") == ACCEPTED:
            taken, rest, run, after = _settle_accepted(d, row, cur, now=now)
            final = dict(row)
            settled_info = (taken, rest, run, after)
        elif cur.get("state") == RELEASED:
            final_state = "not started" if cur.get("exit") == 3 else "failed"
            row["desk"] = {
                **cur, "state": final_state, "items": [], "reconciled": True, "reconciled_at": now,
                "why": cur.get("why") or "the Desk could not start",
            }
            if bool(cur.get("after")) or row.get("state") == "sent":
                _owe_note(d, row)
            final = dict(row)
    if late_exit:
        log("desk-late-exit", batch=bid, token=token, state=moved_state, exit=rc)
        _stop_wrapper(unit, _read_started(offer_dir), stop_unit=stop_unit)
        _reclaim_folder(offer_dir)
    elif final is not None:
        rest = settled_info[1] if settled_info is not None else list(final.get("items") or [])
        log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")}, left=rest)
        _stop_wrapper(unit, _read_started(offer_dir), stop_unit=stop_unit)
        _reclaim_folder(offer_dir)
        if settled_info is not None:
            taken, rest, run, after = settled_info
            if line := _accepted_summary(bid, taken, rest, run, after, final["desk"]):
                did.append(line)
        elif bool((final.get("desk") or {}).get("after")) or final.get("state") == "sent":
            did.append(_after_none_summary(bid, final["desk"]))


def _promote_claimed_accepted(seats, role: str, bid: str, token: str, unit: str, offer_dir: Path | None,
                              started: dict | None, *, now: float, log, stop_unit, did: list[str],
                              stop_now: bool) -> None:
    final = None
    settled_info = None
    with queue.edit(seats.store, role) as d:
        row = d["batches"].get(bid)
        cur = (row or {}).get("desk") or {}
        if (row is not None and cur.get("token") == token and cur.get("reconciled") is not True
                and cur.get("state") in (CLAIMED, ACCEPTED)):
            promoted = {**cur, "state": ACCEPTED, "accepted_at": cur.get("accepted_at") or now}
            taken, rest, run, after = _settle_accepted(d, row, promoted, now=now)
            final = dict(row)
            settled_info = (taken, rest, run, after)
    if final is not None and settled_info is not None:
        taken, rest, run, after = settled_info
        log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")}, left=rest)
        if stop_now:
            _stop_wrapper(unit, started, stop_unit=stop_unit)
        _reclaim_folder(offer_dir)
        if line := _accepted_summary(bid, taken, rest, run, after, final["desk"]):
            did.append(line)


def prune_offer_folders(store: Store, *, now: float | None = None, max_age: float = ORPHAN_OFFER_AGE,
                        offers_dir: str | os.PathLike | None = None) -> int:
    """Hourly housekeeping: remove detached offer folders older than ``max_age`` (1 day) that no batch row names."""
    root = offers_root(store, offers_dir=offers_dir)
    if not root.is_dir():
        return 0
    now = time.time() if now is None else now
    queue.ensure(store)
    live_tokens: set[str] = set()
    live_dirs: set[str] = set()
    for row in store.read("SELECT offer_token, body FROM seats_batches WHERE offer_token IS NOT NULL"):
        if row["offer_token"]:
            live_tokens.add(str(row["offer_token"]))
        try:
            body = json.loads(row["body"])
        except (TypeError, ValueError):
            continue
        desk = body.get("desk") if isinstance(body, dict) else None
        if isinstance(desk, dict) and desk.get("dir"):
            live_dirs.add(str(Path(desk["dir"]).resolve()))
    removed = 0
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        if entry.name in live_tokens or str(entry.resolve()) in live_dirs:
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        if now - mtime >= max_age:
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    return removed


def _outcome(rc: int | None, out: str, err: str, refs: dict) -> dict:
    """What one offer came to, read from ``desk-run/1`` on its stdout (spec [ap:UPUFQU] §2.8) → the batch's Desk
    record: ``accepted`` (exit 0: ``items``, the numbers of the offered refs it accepted), ``none accepted`` (exit 0,
    none), ``not started`` (exit 3: the Desk could not start), ``failed`` (exit 2, any other exit, no exit, or an exit
    0 whose answer is no readable desk-run/1). Only a ref the engine offered can be accepted."""
    record = _desk_record(out) or {}
    found = {key: record[field] for key, field in (("run", "run"), ("label", "desk"), ("session", "session"))
             if record.get(field)}
    why = _tail(record.get("why")) or _tail(err) or _tail(out)
    rows = [i for i in record.get("items") or [] if isinstance(i, dict)]
    if rc == 0 and record and record.get("state") != "failed" and isinstance(record.get("items"), list):
        said = {i.get("ref") for i in rows if i.get("accepted") is True}
        taken = [n for ref, n in refs.items() if ref in said]
        if taken:
            return {"state": "accepted", "exit": 0, **found, "items": taken}
        return {"state": "none accepted", "exit": 0, **found,
                "why": _tail("; ".join(sorted({str(i["why"]) for i in rows if i.get("why")}))) or "it accepted none"}
    if rc == 3:
        return {"state": "not started", "exit": 3, **found, "why": why or "the Desk could not start"}
    if rc == 0:
        why = (f"exit 0, but its run failed: {why}" if record.get("state") == "failed" else
               f"exit 0 with no readable desk-run/1 in its answer{': ' + why if why else ''}")
    return {"state": "failed", "exit": rc, **found, "why": why or "it gave no reason"}


def _desk_record(out: str) -> dict | None:
    """The last ``desk-run/1`` line of an answer (``--json`` prints it as one line), or None."""
    for line in reversed((out or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("format") == "desk-run/1":
            return record
    return None


def _iso(ts) -> str | None:
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _tail(text, k: int = 300) -> str:
    return " ".join(str(text or "").split())[-k:]


def _mail_row_id(mid) -> int | None:
    """The ``msg_messages`` row id a batch recorded, or None: a Mail id is an integer (or its ``M-<n>`` word); any
    other receipt is a legacy one and is read exactly as it always was."""
    if isinstance(mid, bool):
        return None
    if isinstance(mid, int):
        return mid
    if isinstance(mid, str) and mid.startswith("M-") and mid[2:].isdigit():
        return int(mid[2:])
    return None


def _mail_delivery(seats, mail_id: int) -> dict | None:
    """What the mailbox recorded about one sent message's delivery (W2-B F2), read from the engine's own
    ``msg_messages`` with ZERO ``engine.msg`` import: its state, ``delivered_to``, ``native_message_id``,
    ``delivered_at`` and ``why`` — or None while the mailbox schema, or that row, is not there."""
    if not seats.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'"):
        return None
    rows = seats.store.read("SELECT state, delivered_to, native_message_id, delivered_at, why FROM msg_messages "
                            "WHERE id = ?", (mail_id,))
    return dict(rows[0]) if rows else None


def _read(seats, role, batch, *, now, reader, log, **_) -> str | None:
    """One read of a sent batch's reply, without waiting → what it did, or None while it waits. The reply is read from
    the last message the batch sent the primary: its follow-up once asked, else the Desk's note (``reply_to``), else
    the batch. A Mail-backed message is resolved through what the mailbox recorded about its delivery (W2-B F2): once
    delivered, the reply is read from the conversation that actually took it (``delivered_to``, a handover included)
    with the exact native id (``native_message_id``), never the integer SQLite row id; an undelivered one waits with
    no read and no expiry, and a withdrawn or returned one reads ``attention``. A verdict other than ``answered``
    waits, as it always has, until the batch's reply window (the delivery table's, ``policy.window``) has run from that
    message's send (``sent_at``; a delivered Mail row, from ``delivered_at``; a legacy row without either, from
    ``created_at``); the first such read past it expires the batch (``_carry_over``): its open items ride the next
    batch, or, none open, it is answered. A reader that raises is an interrupted read: never an answer, never an
    expiry."""
    asked = batch.get("asked_again") or {}
    mid = asked.get("message_id") or batch.get("reply_to") or batch.get("message_id")   # reply_to: the Desk's note
    conv, read_mid, delivered_since = batch.get("conversation"), mid, None
    verdict = text = None
    mail_id = _mail_row_id(mid)
    if mail_id is not None:   # a Mail row id: what the mailbox recorded decides what, and whether, to read
        row = _mail_delivery(seats, mail_id)
        if row is not None:
            if row["state"] == "delivered" and row.get("native_message_id"):
                conv = row.get("delivered_to") or conv
                read_mid = row["native_message_id"]
                delivered_since = row.get("delivered_at")
            elif reader is None:   # never hand wait_reply an integer id, and never expire against undelivered mail
                if row["state"] not in ("withdrawn", "returned"):
                    return None
                why = f": {row['why']}" if row.get("why") else ""
                verdict, text = "attention", f"batch message M-{mail_id} {row['state']}{why}"
        elif reader is None:
            return None
    if verdict is None:   # a unit-test reader double is handed the batch's own conversation and id, as before
        verdict, text = (reader or _reader)(conv, read_mid)
    if verdict != "answered":
        every = policy.window()
        note = (batch.get("desk") or {}).get("note") or {}
        went = asked.get("at") if asked.get("message_id") else note.get("at") if batch.get("reply_to") else None
        since = float(delivered_since if delivered_since is not None
                      else (went or batch.get("sent_at") or batch.get("created_at") or 0))   # a legacy row: as composed
        if now < since + every:
            return None if verdict == "not yet" else f"{batch['id']}: {verdict}: {text[:120]}"
        why = _tail(text, 300)
        carried = _carry_over(seats, role, batch, now=now,
                              expired={"verdict": verdict, "why": why, "since": since, "every": every})
        said = (f"{batch['id']}: expired after {every / 60:g} min with no answer "
                f"({verdict}{': ' + why[:100] if why else ''})")
        if not carried:
            log("expired", batch=batch["id"], verdict=verdict, why=why)
            return f"{said}; nothing in it waits on the primary's answer: settled"
        log("unanswered", batch=batch["id"], expired=verdict, why=why, carried=carried)
        one = len(carried) == 1
        return f"{said}; {len(carried)} open item{'' if one else 's'} ride{'s' if one else ''} the next batch"
    lines, odd = parse_reply(text, batch["id"], len(batch["items"]))
    log("answered", batch=batch["id"], lines=len(lines), ignored=odd, text=text, again=bool(asked))
    if lines:
        with queue.edit(seats.store, role) as doc:
            doc["batches"][batch["id"]].update(state="replied", replied_at=now, reply=text, lines=lines, odd=odd)
        return f"{batch['id']} answered: {len(lines)} line{'' if len(lines) == 1 else 's'}"
    items = queue.read(seats.store, role)["items"]
    if not any((items.get(str(n)) or {}).get("state") in queue.OPEN for n in batch["items"]):
        with queue.edit(seats.store, role) as doc:   # every item is the Desk's (an urgent copy) or settled: none owed
            doc["batches"][batch["id"]].update(state="answered", answered_at=now, left=[], settled_at=now)
        return f"{batch['id']}: nothing in it waits on the primary's answer: settled"
    if not asked:
        mail = _live_mail(seats)   # W2-B WO-5: no follow-up Mail row and no batch state pre-cutover
        if mail is None:
            return f"{batch['id']}: waits: Mail cutover_state is not live"
        follow = (f"{TOKEN} {batch['id']}: your reply had no answer line for it. Answer each item on its own line: "
                  f"`{batch['id']}.N → TARGET: …` (with `(rules, under [ap:X])` or `(Dan rules)` after the target for "
                  f"a ruling), `{batch['id']}.N (noted)`, or `{batch['id']} (hold)`.")
        message = mail.send(key=f"batch:{batch['id']}:ask", kind="batch", when="idle",
                            sender="role:inbox", recipient=f"session:{batch['conversation']}",
                            program=None, body=follow, authority="system", sender_actor="engine",
                            sender_class="system", author_kind="system_notice", wake_landed=False)
        with queue.edit(seats.store, role) as doc:
            doc["batches"][batch["id"]]["asked_again"] = {"at": now, "message_id": message["id"]}
        log("asked-again", batch=batch["id"], message_id=message["id"])
        return f"{batch['id']}: no answer line; asked once"
    _carry_over(seats, role, batch, now=now)
    log("unanswered", batch=batch["id"])
    return f"{batch['id']}: asked once, still no answer line: its items ride the next batch"


def _carry_over(seats, role, batch, *, now, expired=None) -> list[int]:
    """The batch stops waiting for the primary's answer: its follow-up still had no answer line, or its reply window
    closed (``expired``: the verdict and words of the read that expired it, and its window, kept on the row). Each of
    its items still open is recorded once as an ``unanswered`` batch reply and asked about once more, riding the next
    batch under a new id and Mail key in the window already open, else in one the delivery table's window from now:
    the batch ends ``unanswered``. At ``MAX_UNANSWERED_REASKS`` the item stalls instead (``stalled_unanswered``,
    retained by ``queue.prune`` until cleared) and one ``inbox-stalled-unanswered`` notice reaches the Manager. An
    expiry that finds none open (each settled, or the Desk's) ends it ``answered`` instead: nothing is owed, nothing
    sent. ONE ``("seats", "msg")`` transaction (the Mail enqueue of a stall notice, the reply rows and the queue
    document commit together) → the items carried."""
    if _live_mail(seats) is None:   # W2-B WO-5: nothing carried, no reply row and no Mail row pre-cutover
        return []
    carried: list[int] = []
    with seats.store.write(("seats", "msg")) as tx:
        d = queue._load(lambda sql, args: tx.execute(sql, args).fetchall(), role)
        before = copy.deepcopy(d)
        row = d["batches"][batch["id"]]
        open_ns = [n for n in batch["items"] if (d["items"].get(str(n)) or {}).get("state") in queue.OPEN]
        if expired is not None:
            row["expired"] = {**expired, "at": now}
        if expired is not None and not open_ns:
            row.update(state="answered", answered_at=now, left=[], settled_at=now)
        else:
            row.update(state="unanswered", answered_at=now, settled_at=now)
            for n in open_ns:
                item = d["items"][str(n)]
                _reply_row(tx, batch["id"], n, "unanswered", now)
                item["asked"] = int(item.get("asked") or 0) + 1
                item["unanswered_asked"] = int(item.get("unanswered_asked") or 0) + 1
                if item["unanswered_asked"] >= MAX_UNANSWERED_REASKS:
                    _stall_item(seats, tx, n, item, now)
                else:
                    carried.append(n)
            if carried and not d.get("window"):
                every = policy.window()
                d["window"] = {"opened_at": now, "every": every, "why": f"{batch['id']} unanswered",
                               "due_at": now + every}
        queue._save(tx, role, before, d)
    return carried


# @beacon[
#   id=engine-seats@_settle,
#   slice_labels=opc-engine,opc-mail,
#   kind=ast,
#   comment=Settle one replied batch in ONE ("seats","msg") transaction (W2-B P5): each answer line is enqueued in the injected Mail and recorded in seats_batch_replies as answered_enqueued with its item set answered, all committing or rolling back together; a (noted) line settles with no message, (hold) keeps the item without counting an ask, and a genuinely unanswered item is recorded, counted and stalls at MAX_UNANSWERED_REASKS with one inbox-stalled-unanswered notice; an item already settled (a migrated legacy answer, the Desk's) is never sent twice.,
# ]
def _settle(seats, role, batch, *, now, log, publisher, **_) -> str | None:
    """Settle one replied batch in ONE ``("seats", "msg")`` transaction: each answer line is enqueued in the Mail
    (key ``batch:B0141:item:N:‹digest›``), recorded in ``seats_batch_replies`` as ``answered_enqueued`` and its item
    set ``answered``, all committing or rolling back together (a crash between the Mail send and the reply row leaves
    no message, no reply and no item state). A ``(noted)`` line settles with no message, ``(hold)`` keeps its item in
    the queue without ever counting a failed ask, and a genuinely unanswered item is recorded as ``unanswered``,
    counted, and stalls at ``MAX_UNANSWERED_REASKS`` with one ``inbox-stalled-unanswered`` notice to the Manager.
    An item already settled (a migrated legacy answer, the Desk's) is never sent a second time. → what it did."""
    mail = _require_mail(seats)
    mail.require_live()
    numbers = batch["items"]
    lines = batch.get("lines") or []
    hold_all = any(line.get("settle") == "hold" and line.get("item") is None for line in lines)
    noted_ns = {numbers[line["item"] - 1] for line in lines
                if line.get("settle") == "noted" and line.get("item")}
    held_ns = {numbers[line["item"] - 1] for line in lines
               if line.get("settle") == "hold" and line.get("item")}
    if hold_all:
        held_ns = set(numbers)
    sent, noted = 0, 0
    left: list[int] = []
    with seats.store.write(("seats", "msg")) as tx:
        d = queue._load(lambda sql, args: tx.execute(sql, args).fetchall(), role)
        before = copy.deepcopy(d)
        for line in lines:
            if line.get("settle") or not line.get("item"):
                continue
            n = numbers[line["item"] - 1]
            item = d["items"].get(str(n)) or {}
            if item.get("state") not in queue.OPEN:
                continue   # already settled (a migrated answer, the Desk's): never sent twice
            recipient = _canonical_recipient(seats, line.get("target"), item)
            if recipient is None:
                continue   # no address for this line: it is counted as an unanswered ask below
            words = line["text"] + (f"\n\n{line['adds']}" if line.get("adds") else "")
            ans_kind = line.get("kind") or "writes"
            digest = hashlib.sha256(words.encode("utf-8")).hexdigest()[:12]
            message = mail.send(key=f"batch:{batch['id']}:item:{n}:{digest}",
                                kind="ruling" if ans_kind in ("rules", "dan") else "relay", when="now",
                                sender="role:primary", recipient=recipient, program=item.get("program"),
                                body=words, authority="dan" if ans_kind == "dan" else "manager",
                                sender_actor="manager", sender_class="standing_role",
                                author_kind=_author_kind(ans_kind), delegation_ap=line.get("under"),
                                wake_landed=False, no_redirect=False, tx=tx)
            tx.execute("INSERT OR REPLACE INTO seats_batch_replies(batch_id, item_id, reply_state, message_id, "
                       "answer_kind, settled_at) VALUES (?,?,?,?,?,?)",
                       (batch["id"], n, "answered_enqueued", message["id"], ans_kind, now))
            item.update(state="answered", batch=batch["id"], settled_at=now, message_id=message["id"])
            sent += 1
        for n in numbers:
            item = d["items"].get(str(n))
            if not item or item.get("state") not in queue.OPEN:
                continue
            if n in noted_ns:
                _reply_row(tx, batch["id"], n, "noted", now)
                item.update(state="noted", batch=batch["id"], settled_at=now)
                noted += 1
            elif n in held_ns:
                _reply_row(tx, batch["id"], n, "held", now)
                left.append(n)
            else:
                _reply_row(tx, batch["id"], n, "unanswered", now)
                item["unanswered_asked"] = int(item.get("unanswered_asked") or 0) + 1
                if item["unanswered_asked"] >= MAX_UNANSWERED_REASKS:
                    _stall_item(seats, tx, n, item, now)
                else:
                    left.append(n)
        d["batches"][batch["id"]].update(state="answered", answered_at=now, left=left, settled_at=now)
        if left and not d.get("window"):
            every = policy.window()
            d["window"] = {"opened_at": now, "every": every, "why": f"carried over from {batch['id']}",
                           "due_at": now + every}
        queue._save(tx, role, before, d)
    for n in sorted(noted_ns):
        log("noted", batch=batch["id"], n=n)
    # A refused or failed publish raises here: Seats' step report — the keeper's heartbeat, which `oc.sh engine
    # status` prints — carries it, never swallowed; log.jsonl stays the record.
    (publisher or _publish)()
    return (f"{batch['id']} settled: {sent} answered, {noted} noted, {len(left)} still open"
            + (" (held by the primary)" if hold_all else ""))


def _require_mail(seats):
    """The injected Mail every migrated Seats sender uses; never an import of the mailbox in this package."""
    mail = getattr(seats, "mail", None)
    if mail is None:
        raise RuntimeError("Seats.mail is not wired")
    return mail


def _live_mail(seats):
    """The injected Mail once ``require_live()`` has passed, else ``None`` when the mailbox authority is not live yet
    (``MailNotLive``, recognised by type name so this package never imports ``engine.msg``): the W2-B producers then
    fail closed, writing neither a Mail row nor any ``seats_*`` state before the cutover."""
    mail = _require_mail(seats)
    try:
        mail.require_live()
    except Exception as error:  # noqa: BLE001 — the one fail-closed case is MailNotLive; anything else re-raises
        if type(error).__name__ == "MailNotLive":
            return None
        raise
    return mail


def _canonical_recipient(seats, target, item: dict) -> str | None:
    """The Mail address for one answer line: the line's target, else the item's reply address, else its program.
    Canonical prefixes are kept; a bare ``[ap:P]`` becomes ``program:[ap:P]`` and a bare declared role becomes
    ``role:<name>`` (the mailbox's five canonical forms, never a bare AP or a short session id)."""
    raw = str(target or "").strip()
    if not raw:
        raw = str(item.get("reply") or "").strip() or str(item.get("program") or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low == "manager" or low.startswith(("socket:", "program:", "session:", "role:")):
        return raw
    if re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", raw):
        return f"program:{raw}"
    if raw in getattr(getattr(seats, "roles", None), "roles", {}):
        return f"role:{raw}"
    return raw


def _author_kind(ans_kind: str) -> str:
    """The closed ``config/actors.toml`` author kind for one answer kind (``writes`` / ``rules`` / ``dan``)."""
    return {"dan": "dan", "rules": "relayed_dan"}.get(ans_kind, "agent_steer")


def _reply_row(tx, batch_id: str, n: int, reply_state: str, now: float) -> None:
    """Record one non-Message reply settlement (``noted``, ``held``, ``unanswered``) inside the caller's transaction."""
    tx.execute("INSERT OR REPLACE INTO seats_batch_replies(batch_id, item_id, reply_state, message_id, answer_kind, "
               "settled_at) VALUES (?,?,?,?,?,?)", (batch_id, n, reply_state, None, None, now))


def _stalled_notice_body(n: int, item: dict) -> str:
    """The Manager's one stall notice for item ``n``: the question inline (1000 chars, else a 400-char excerpt) and
    the command that shows it."""
    text = " ".join(str(item.get("text") or item.get("summary") or "").split())
    shown = text if len(text) <= 1000 else text[:400] + "…"
    asked = int(item.get("unanswered_asked") or 0)
    return (f"Inbox item 📥{n} from {item.get('sender') or '?'} has gone unanswered {asked} times and is now "
            f"STALLED: it stays in the inbox queue, never aged out, until it is dismissed or requeued.\n\n{shown}\n\n"
            f"Show it: oc.sh inbox_agent show {n}. Dismiss it: oc.sh inbox_agent dismiss {n} --reason …; requeue it: "
            f"oc.sh inbox_agent requeue {n}.")


def _stall_item(seats, tx, n: int, item: dict, now: float) -> None:
    """Stall one genuinely unanswered item inside the caller's ``("seats", "msg")`` transaction and enqueue its ONE
    ``inbox-stalled-unanswered:<n>`` notice through the injected Mail."""
    mail = _require_mail(seats)
    mail.require_live()   # W2-B WO-5: a direct caller's transaction rolls back; nothing stalls pre-cutover
    item.update(state="stalled_unanswered", stalled_at=now, cleared_at=None)
    mail.send(key=f"inbox-stalled-unanswered:{n}", kind="notice", when="now",
              sender="role:inbox", recipient="manager", program=item.get("program"),
              body=_stalled_notice_body(n, item), authority="system", sender_actor="inbox",
              sender_class="standing_role", author_kind="system_notice", wake_landed=False, tx=tx)


def _migrate_open_cohort(seats, role: str, now: float) -> list[str]:
    """Migrate the pre-W2-B open cohort once: an item from before this build carries no ``unanswered_asked``. A saved
    Manager answer in a legacy failed relay entry (``batch.get("relays")``, ``sent != "sent"``) is enqueued once as
    ``batch-migrate:<batch>:item:<n>:‹digest›`` and settles the item ``answered`` in one ``("seats", "msg")``
    transaction; an item with no saved answer gets ``unanswered_asked = 0``, so its old ``asked`` count never stalls
    it prematurely. → what it did."""
    doc = queue.read(seats.store, role)
    legacy = sorted(int(i["n"]) for i in (doc.get("items") or {}).values()
                    if i.get("state") in queue.OPEN and "unanswered_asked" not in i)
    if not legacy:
        return []
    batches = sorted((doc.get("batches") or {}).values(),
                     key=lambda b: (b.get("created_at") or 0, str(b.get("id") or "")), reverse=True)
    did: list[str] = []
    for n in legacy:
        found = None
        for b in batches:
            for entry in (b.get("relays") or {}).values():
                if (isinstance(entry, dict) and entry.get("item") == n and str(entry.get("text") or "").strip()
                        and entry.get("sent") != "sent"):
                    found = (b, entry)
                    break
            if found is not None:
                break
        item = doc.get("items", {}).get(str(n)) or {}
        recipient = _canonical_recipient(seats, (found[1].get("target") if found else None), item)
        if found is None or recipient is None:
            with queue.edit(seats.store, role) as d:
                if (cur := (d.get("items") or {}).get(str(n))) is not None:
                    cur["unanswered_asked"] = 0
            did.append(f"📥{n}: legacy failure count reset to 0"
                       + ("" if found is None else " (its saved answer has no address)"))
            continue
        b, entry = found
        bid, text = b["id"], entry["text"]
        kind = entry.get("kind") or "writes"
        answer_kind = kind if kind in ("writes", "rules", "dan") else "writes"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        mail = _require_mail(seats)
        mail.require_live()
        with seats.store.write(("seats", "msg")) as tx:
            message = mail.send(key=f"batch-migrate:{bid}:item:{n}:{digest}",
                                kind="ruling" if answer_kind in ("rules", "dan") else "relay", when="now",
                                sender="role:primary", recipient=recipient, program=item.get("program"),
                                body=text, authority="dan" if answer_kind == "dan" else "manager",
                                sender_actor="manager", sender_class="standing_role",
                                author_kind=_author_kind(answer_kind), wake_landed=False, no_redirect=False, tx=tx)
            tx.execute("INSERT OR IGNORE INTO seats_batch_replies(batch_id, item_id, reply_state, message_id, "
                       "answer_kind, settled_at) VALUES (?,?,?,?,?,?)",
                       (bid, n, "answered_enqueued", message["id"], answer_kind, now))
            d = queue._load(lambda sql, args: tx.execute(sql, args).fetchall(), role)
            before = copy.deepcopy(d)
            d["items"][str(n)].update(state="answered", batch=bid, settled_at=now, unanswered_asked=0,
                                      message_id=message["id"])
            queue._save(tx, role, before, d)
        did.append(f"📥{n}: saved answer from {bid} enqueued as M-{message['id']}")
    return did


# @beacon[
#   id=engine-seats@on_mail_returned,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=The Seats return mirror P1 discovers by runtime getattr (Mail.settle's mirror_fn with extra_modules ("seats",), ZERO engine.msg import): inside the caller's open ("msg","seats") transaction it flips the batch reply row whose message_id is the returned message to delivery_returned and inserts ONE idempotent batch-delivery-returned:M-<id> notice to role:primary carrying the batch and item ids, the lost recipient, NOT_LIVE (and the Mail's why), the answer inline (1000 chars, else a 400-char excerpt) and the oc.sh room mail command; a message that is no batch reply changes nothing and a repeated return is a no-op.,
# ]
def on_mail_returned(tx, msg: Mapping[str, Any], attempt: Mapping[str, Any] | None = None) -> None:
    """Mail.settle's return mirror for one batch reply (P1's runtime getattr), inside the caller's transaction."""
    rows = tx.execute("SELECT batch_id, item_id FROM seats_batch_replies WHERE message_id = ?", (msg["id"],)).fetchall()
    if not rows:
        return   # not a batch reply: nothing to mirror
    tx.execute("UPDATE seats_batch_replies SET reply_state = 'delivery_returned' WHERE message_id = ?", (msg["id"],))
    body = str(msg.get("body") or "")
    shown = body if len(body) <= 1000 else body[:400] + "…"
    why = _tail(msg.get("why"), 200)
    for row in rows:
        bid, item_id = row["batch_id"], int(row["item_id"])
        notice_body = (f"Batch {bid} item {item_id}: the reply M-{msg['id']} could not be delivered — its recipient "
                       f"{msg.get('recipient')} is NOT_LIVE{': ' + why if why else ''}. The Manager's answer is kept "
                       f"here; re-send it with `oc.sh room mail M-{msg['id']} --body`.\n\n{shown}")
        notice_key = f"batch-delivery-returned:{msg['id']}"
        notice_sha = hashlib.sha256(notice_body.encode("utf-8")).hexdigest()
        ts = float(msg.get("settled_at") or msg.get("updated_at") or time.time())
        tx.execute(
            'INSERT OR IGNORE INTO msg_messages('
            'key, kind, sender, authority, sender_actor, sender_class, author_kind, '
            'recipient, program, "when", body, body_sha, wake_landed, no_redirect, '
            'state, created_at, due_at'
            ") VALUES (?, 'notice', 'engine', 'system', 'engine', 'system', 'system_notice', "
            "'role:primary', ?, 'now', ?, ?, 0, 0, 'pending', ?, ?)",
            (notice_key, msg.get("program"), notice_body, notice_sha, ts, ts),
        )


# ---------------------------------------------------------------------------------------------- the world

def _number(title: str | None) -> str | None:
    """The Manager-Session stamp a title carries, through the P1 historical-title codec."""
    msid = import_historical_title(title)
    return format_short_stamp(msid) if msid is not None else None


def _adopted_primary(seats):
    import oc_managers
    return oc_managers.adopt_primary(seats)


def _reader(conversation: str, message_id: str) -> tuple[str, str]:
    import oc_inbox_agent
    return oc_inbox_agent.wait_reply(conversation, message_id, deadline=time.monotonic())



def _desk_off(spawn) -> bool:
    """No Desk can start: the default offer while the engine's live sends are off (``OC_ENGINE_SENDS=off``, the test
    suite's switch). An urgent batch then has no offer to put its copy before: it goes as composed, at once."""
    return spawn is None and os.environ.get(SENDS_ENV) == "off"


# @beacon[
#   id=engine-seats@_desk,
#   slice_labels=opc-engine,opc-desk-delivery,opc-runtime-code,
#   kind=ast,
#   comment=Runs oc.sh desk run --batch-file F --json (with --offer-token/--offer-role/--offer-batch when offered) inside the detached offer wrapper child (offer_wrapper.py), never blocking the keeper's pass. Default LAUNCHER resolves via published_source.stable_entry('scripts/oc.sh', origin=__file__), re-entering source_entry.sh -> newest local origin/main. Returns (exit code | None, stdout, stderr); exit None when OC_ENGINE_SENDS=off or the command could not start.,
# ]
def _desk(path: str, *, offer_token: str | None = None, offer_role: str | None = None,
          offer_batch: str | None = None, launcher: str | None = None,
          timeout: float | None = None) -> tuple[int | None, str, str]:
    """Run ``oc.sh desk run --batch-file PATH --json`` (with offer claim arguments when provided) inside the
    detached wrapper → (exit code, stdout, stderr). Exit None when ``OC_ENGINE_SENDS=off`` or it could not start."""
    if os.environ.get(SENDS_ENV) == "off":
        return None, "", f"not offered: the engine's live sends are off ({SENDS_ENV}=off)"
    command = ["bash", str(launcher or LAUNCHER), "desk", "run", "--batch-file", path, "--json"]
    if offer_token is not None:
        command += ["--offer-token", offer_token, "--offer-role", offer_role or "inbox",
                    "--offer-batch", offer_batch or ""]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "", f"`oc.sh desk run` gave no answer in {timeout or DESK_TIMEOUT:.0f} s and was stopped"
    except OSError as error:
        return None, "", f"`oc.sh desk run` could not start: {error}"
    return done.returncode, done.stdout or "", done.stderr or ""


def _log(event: str, **fields) -> None:
    import oc_inbox_agent
    oc_inbox_agent.log_event(event, **fields)


def _publish() -> None:
    import oc_inbox_agent
    oc_inbox_agent.publish()
