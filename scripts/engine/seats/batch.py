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
|            | then sends the rest to ``holder("primary")`` through the Door, key                |             |
|            | ``batch:B0141``, never into a turn in progress (``when="idle"``; urgent: ``now``,  |             |
|            | its at-once copy first, when it keeps an urgent item, and the Desk's offer after  |             |
|            | the send);                                                                        |             |
|            | a busy primary: again 30 s later (the clock's ``RETRY_AFTER``), each try one      |             |
|            | Claude gate read                                                                  |             |
| sent       | finishes an urgent batch's offer first (and its note, ``batch:B0141:desk``); then | replied     |
|            | reads the primary's reply to it once, without waiting (oc_ask's answer window);   |             |
|            | a reply with no answer line is asked about once (key ``batch:B0141:ask``)          |             |
|            | no answer one window (``policy.window``) after the message it reads went out,     | unanswered  |
|            | whatever the read said (``not yet``, ``attention``, ``unknown``): it expires, its | (none open: |
|            | open items riding the next batch; with none open it is answered, nothing sent     | answered)   |
| replied    | relays each answer line once (key ``batch:B0141:‹item›:‹digest›``): a role's       | answered    |
|            | address through ``seats.deliver``, a program's through oc_steer (recorded); a     |             |
|            | line held (a busy holder, a target still starting): again 30 s later, up to its   |             |
|            | delivery window from the reply, then failed (its item rides the next batch)       |             |

Unanswered items ride the next batch; a batch interrupted anywhere resumes at its stored state, and the Door's and
the store's once-only keys make a crash between ``composed`` and ``sent`` send it once, and one between ``sent`` and
``replied`` never send it again. A relay that went out counts as sent whatever became of its record (a failed record is
record debt, kept visible); one that sent nothing frees its key, and one that met the keeper's Workflowy deadline or
its Claude host bound (the pass's ``PassDeadline``) leaves the batch ``replied``, settled again next pass; one whose
outcome is unknown keeps the exact message id it was handed over as, reconciled by that id and never sent again. A
relay through oc_steer watches its delivery only briefly (``relay_send``'s ``--deliver-wait``, the Door's
``STEER_WATCH``): still queued then is sent, with its receipt id. Every window the batch opens (items found waiting
without one, carried over, or
unanswered) is the delivery table's (``policy.window``: 15 minutes, always); an urgent item is one the table sends at
once (§17). One batch is out with the primary at a time, except that an urgent item never waits for an earlier batch's
reply: it goes out beside it, and each batch out is read in turn. A ``replied`` batch is no longer with the primary:
one whose relay line is held (a busy standing holder, or a Claude target still starting) is tried again on its own
``RETRY_AFTER`` and holds no other batch back, and past its delivery window (``policy.window`` from its
``replied_at``) the line fails and its item rides the next batch.

A sent batch is read until the primary answers it, but never past its reply window: the delivery table's window,
counted from when the message its reply is read from went out (its follow-up once asked, else the Desk's note, else
the batch itself: ``sent_at``; a legacy row without it, from ``created_at``). The first read past it that is not
``answered`` (``not yet``; ``attention``, such as a delivery into a busy turn that ended with no text; ``unknown``)
expires the batch, so no reply window holds the queue: its items still open ride the next batch, asked about once
more, under a new id and Door key (``unanswered``), and with none open (each settled, or the Desk's) it is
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

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from workflowy_invocation import (ClaudeHostUnreachable, WorkflowyUnreachable, host_missed_since, missed_since,
                                  pass_host_mark, pass_mark)

from ..door import SEND_BUSY, SENDS_ENV
from . import policy, queue
from .address import Unheld, elsewhere
from .clock import RETRY_AFTER

DESK = "desk"            # an item the Desk accepted, and a batch whose every item it accepted
OFFERING = "offering"    # the batch's Desk record while its offer runs: the claim another pass waits behind
OWED = "owed"            # an urgent batch's Desk record once its at-once copy is written: the offer follows the send
DESK_TIMEOUT = 120.0     # one `oc.sh desk run` gets this long (it returns once the Desk's seat has started)
DESK_CLAIM = DESK_TIMEOUT + 60.0   # an offer still `offering` after this died with its process: its outcome is unknown
DESK_FIELDS = ("sender", "sender_kind", "program", "reply", "sid", "verb", "under", "summary", "recommends", "asked")
DELIVERED = "the steer WAS delivered"   # oc_steer's words when a steer went out and only its --record capture failed
TOKEN = "📥"
ARROW = r"(?:→|->|⟶|=>)"
TARGET = r"\[ap:[A-Za-z0-9]+\]|(?:role:)?[a-z][a-z0-9_]*"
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


# @beacon[
#   id=engine-seats@reply_target,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Extracts (target, sid) from an inbox item's reply address (role:, program:, socket:, or legacy 'oc.sh steer [ap:P] --sid S' strings) so batch relays and Desk offers know where answers go.,
# ]
def reply_target(item: dict) -> tuple[str | None, str | None]:
    """(where the answer to this item goes, an exact worker session) from its reply address, else its program.
    An address is ``role:allocator``, ``program:[ap:P]``, ``socket:[ap:S]``; an item admitted before the engine
    carries an ``oc.sh steer "[ap:…]" [--sid S]`` line, read the same way."""
    route = str(item.get("reply") or "")
    if route.startswith("role:"):
        return route[len("role:"):], None
    if route.startswith(("program:", "socket:")):
        return route.split(":", 1)[1], None
    m = re.search(r'oc\.sh steer "(\[ap:[A-Za-z0-9]+\])"(?:\s+--sid\s+(\S+))?', route)
    if m:
        return m.group(1), m.group(2)
    return (item.get("program"), None) if item.get("program") else (None, None)


# @beacon[
#   id=engine-seats@compose_batch,
#   slice_labels=opc-engine,opc-allocator-agent,
#   kind=ast,
#   comment=The primary's batch text: one line per item with its sender, its reply ADDRESS as the primary answers it (→ allocator, → [ap:PROG]), summary and recommendation; optional repeat-stop details and the clean finish's (noted) hint only in room left under the send cap. No page instruction: a reply to a role reaches its holder now. When the Desk took some items, the rest keep their positions in the batch (B0141.2) and the head says how many went to the Desk, with its run.,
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
        target = reply_target(item)[0]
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
#   comment=Advance the inbox batch state once per keeper pass or explicit tick: settle replied lines, offer and send composed work through the current primary, read outstanding replies once, or compose due items. Each eligible outstanding native batch reads its exact receipt plus state until completed, then its stored turn reply, even with no other active work. Busy sends, busy standing-role relays and relays to a Claude target still starting retry after 30 seconds; a held relay line never holds back the composed, urgent or read steps (a replied batch is no longer with the primary), and past its delivery window from the reply it fails and its item rides the next batch; unanswered work expires by the delivery window. Preserve Desk-first questions, urgent at-once copies, once-only relays and visible log-publication failures.,
# ]
def advance(seats, role: str = "inbox", duty=None, *, now: float | None = None, force: bool = False,
            primary=None, reader=None, relay=None, log=None, publisher=None, desk=None) -> str | None:
    """One step. ``force``: compose now whatever the window (`tick --now`). The world, injectable for tests:
    ``primary() → Tenure | None`` (a fresh adoption of the current primary; default oc_managers.adopt_primary, else
    the last adopted tenure), ``reader(conversation, message_id) → (verdict, text)`` (one read, no waiting),
    ``relay(**line) → (rc, output)`` (a program's line through oc_steer), ``log(event, **fields)``, ``publisher()``,
    ``desk(batch_file) → (exit code | None, stdout, stderr)`` (one ``oc.sh desk run --batch-file F --json``; the
    default is off while ``OC_ENGINE_SENDS=off``, the test suite's switch)."""
    now = time.time() if now is None else now
    log = log or _log
    doc = queue.read(seats.store, role)
    out = sorted((b for b in doc["batches"].values() if b.get("state") in queue.OUT),
                 key=lambda b: (b.get("created_at") or 0, b["id"]))
    world = dict(now=now, primary=primary, reader=reader, relay=relay, log=log, publisher=publisher, desk=desk)
    for batch in (b for b in out if b["state"] == "replied"):   # a replied batch whose relay line is held (a busy
        said = _settle(seats, role, batch, **world)              # holder, a target still starting) waits on its own
        if said is not None:                                     # retry and holds nothing else back
            return said
    batch = next((b for b in out if b["state"] == "composed"), None)
    if batch is not None:
        return _send(seats, role, batch, **world)
    for batch in (b for b in out if b["state"] == "sent"):   # each batch out is read: an urgent one may sit beside
        if _desk_owed(batch):   # an urgent batch's offer (and any note it owes) follows its copy: never read before it
            said = offer_to_desk(seats, role, batch, now=now, log=log, desk=desk)
            if said is not None:
                return said
            continue            # its offer runs in another pass, or its note waits: its reply is read after
        said = _read(seats, role, batch, **world)
        if said is not None:
            return said
    with_primary = [b for b in out if b["state"] != "replied"]   # a replied batch has its answer: only relays remain
    if with_primary and not any(i["state"] == "urgent" for i in queue.waiting(doc)):
        return None   # one batch out at a time, except what the delivery table sends at once: it never waits for one
    return _compose(seats, role, now=now, force=force, log=log)


# ---------------------------------------------------------------------------------------------- the four steps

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


def _send(seats, role, batch, *, now, primary, log, desk=None, **_) -> str | None:
    if now < float(batch.get("retry_at") or 0):
        return None   # refused a moment ago (the primary's turn in progress): tried again after RETRY_AFTER
    offered = offer_to_desk(seats, role, batch, now=now, log=log, desk=desk)
    if not isinstance(offered, dict):
        return offered   # another pass is offering it (None), or the Desk took every item: nothing for the primary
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
    if elsewhere(seats.door, key, found.session) is not None:   # it reached an earlier primary before this batch could
        key = f"{key}@{found.number}"                            # say so: the primary now is sent its own copy
    receipt = seats.door.send(found.session, batch["text"], key=key,
                              label=batch.get("sender") or "Inbox", when="now" if batch.get("urgent") else "idle")
    if receipt.state == "refused":
        with queue.edit(seats.store, role) as doc:
            doc["batches"][batch["id"]]["retry_at"] = now + RETRY_AFTER
        if not batch.get("retry_at"):   # the first refusal is logged; its retries every 30 s are not
            log("unsent", batch=batch["id"], why=receipt.detail[:300])
        return f"{batch['id']} waits: {receipt.detail[:120]}"
    number = _number(found.title)
    with queue.edit(seats.store, role) as doc:
        doc["batches"][batch["id"]].update(state="sent", sent_at=now, conversation=found.session,
                                           message_id=receipt.message_id, number=number,
                                           receipt=receipt.state)
    log("batched", batch=batch["id"], items=batch["items"], urgent=batch.get("urgent"),
        to=found.title, conversation=found.session, message_id=receipt.message_id, text=batch["text"],
        **({"desk": taken} if taken else {}),
        **({"desk_after": list(_held_refs(batch.get("desk") or {}))} if first else {}))
    said = (f"{batch['id']} sent to {found.title} ({receipt.state})"
            + (f"; {len(taken)} with the Desk" if taken else ""))
    if first:   # the copy is out: now the offer, which no Desk run could hold the copy behind
        after = offer_to_desk(seats, role, queue.read(seats.store, role)["batches"][batch["id"]], now=now, log=log,
                              desk=desk)
        said += f"; {after}" if after else "; its offer runs in another pass"
    return said


# @beacon[
#   id=engine-seats@offer_to_desk,
#   slice_labels=opc-engine,opc-memory,opc-desk-delivery,
#   kind=ast,
#   comment=The inbox batch's offer to the Desk (spec UPUFQU §8.10), once per batch: its open items that carry a program or reply address and are no standing role's (role:…, → allocator, a role holder's page), and the allocator's own notices (sender_kind allocator, Dan's ruling F8AWGW; a message another sender addresses to the allocator stays with the primary), are written as desk-batch/1 (refs by batch position; an urgent one marked, and primary_copy, a delivery fact: whether the primary was sent it at once; an allocator notice readdressed to its holder's page, `oc.sh steer "[ap:PAGE]"`, which the Desk can take and answer, recorded as routed, the stored item keeping role:allocator; nobody holding the allocator: not offered, _as_offered) and handed to `oc.sh desk run --batch-file F --json` through _offer and _desk, synchronously inside the keeper's pass (DESK_TIMEOUT, 120 s: every program's pass waits for the Desk seat to start). A batch with no at-once copy (nothing urgent in it but what is the Desk's first, _desk_first: the allocator's own notices, a message the inbox held by the table's hold row, a watch's question ring; Dan's rule C7XHYT, a question reaches the Desk before him) is offered before the primary sees it: exit 0, the items the Desk accepted are its own (state desk) and the text is recomposed without them; all of them: the batch ends desk, nothing for the primary; any other outcome: the rest at once. A batch with another urgent item (the delivery table sends it at once: a finish, HALT, PARTIAL, death or error stop Dan waits on) goes first, so no Desk run can hold it (Dan's at-once rule): its at-once copy, never empty and never carrying an item that is the Desk's first, is written and owed (_copy_first, _left_to_desk), _send sends it, and this offer then runs on the sent batch; an urgent item the Desk accepts is its own, the copy for Dan's eyes. Whatever the copy left to the Desk that the Desk did not take (exit 3, any other exit, no answer, an offer that died) is owed to the primary as one more message (_owe_note, _desk_note): the whole batch as composed when it took none. The batch row is claimed first (offering), so a second pass waits, and an offer whose process died is unknown and goes whole to the primary; never retried.,
# ]
def offer_to_desk(seats, role: str, batch: dict, *, now: float, log, desk=None) -> dict | None | str:
    """A composed batch → the batch row as it now goes to the primary (its ``desk`` record says what the offer came
    to, or ``owed``: an urgent batch's at-once copy, written for ``_send``, the offer to follow the send), None while
    another pass's offer runs, or what this step did when the Desk took every item. A sent batch whose at-once copy
    is out → the offer that follows it and any note it owes the primary: what it did, or None while another pass's
    offer runs or the note waits. ``desk(path) → (exit code | None, stdout, stderr)`` runs one offer (default
    ``_desk``). Every item reaches the primary on any outcome but exit 0, and the items the Desk did not accept reach
    it on exit 0: nothing is dropped, nothing is refused, and no outcome is retried (the Desk's side keeps its own
    record of a run it started)."""
    bid = batch["id"]
    after = batch.get("state") == "sent"   # an urgent batch whose at-once copy is out: the offer follows it
    held = batch.get("desk") or {}
    if after and held.get("state") not in (OWED, OFFERING):
        return _desk_note(seats, role, batch, now=now, log=log)   # offered: only its note may still be owed
    if not after and held and held.get("state") != OFFERING:
        return batch   # offered before, or its at-once copy written (owed): that stands
    with queue.edit(seats.store, role) as doc:
        row = doc["batches"].get(bid)
        if row is None or row.get("state") != batch.get("state"):
            return None   # another pass moved it on since this one read it (sent, settled, or all with the Desk)
        held = row.get("desk") or {}
        if (held and held.get("state") not in (OWED, OFFERING)) or (held.get("state") == OWED and not after):
            return None if after else row   # another pass offered it, or wrote its copy, since this one read it
        if held.get("state") == OFFERING and now - float(held.get("at") or 0) < DESK_CLAIM:
            return None   # another pass is offering it now: this one waits
        if held.get("state") == OFFERING:   # the claim outlived any offer: its process ended without an outcome
            row["desk"] = {**held, "state": "unknown", "done_at": now,
                           "why": "the offer's process ended before it recorded what the Desk said: the whole batch "
                                  "goes to the primary"}
            if after:
                _owe_note(doc, row)
            outcome, items = row["desk"], None
        else:
            row["desk"] = {**held, "state": OFFERING, "at": now}
            outcome, items = None, {n: dict(doc["items"].get(str(n)) or {}) for n in row.get("items") or []}
    if outcome is not None:
        log("desk", batch=bid, **{k: v for k, v in outcome.items() if k not in ("at", "note")})
        row = queue.read(seats.store, role)["batches"][bid]
        return _desk_note(seats, role, row, now=now, log=log) if after else row
    if after:   # exactly what the at-once copy left to the Desk, still open (as stored, if no longer readdressable)
        refs = {ref: n for ref, n in _held_refs(held).items() if (items.get(n) or {}).get("state") in queue.OPEN}
        offered = [(ref, n, _as_offered(seats, items[n]) or items[n]) for ref, n in refs.items()]
    else:
        offered, refs = [], {}
        for k, n in enumerate(items, 1):   # the batch's items in its own order: each ref is its position
            given = _as_offered(seats, items[n]) if items[n].get("state") in queue.OPEN else None
            if given is not None:
                refs[f"{bid}.{k}"] = n
                offered.append((f"{bid}.{k}", n, given))
        left = _left_to_desk(items, refs)
        if (offered and any(i.get("state") == "urgent" and n not in left for n, i in items.items())
                and not _desk_off(desk)):   # an urgent item the copy keeps: the copy goes first; the offer follows
            return _copy_first(seats, role, bid, refs, now=now, log=log)
    routed = {ref: given["reply"] for ref, n, given in offered if given.get("reply") != items[n].get("reply")}
    if offered:
        rc, out, err = _offer(desk or _desk, desk_batch(bid, offered, now=now))
        outcome = {**_outcome(rc, out, err, refs), **({"routed": routed} if routed else {})}
    else:
        outcome = {"state": "skipped", "why": "nothing in it is the Desk's: each item is a standing role's (the "
                                              "allocator's own notices too, while nobody holds it), has no address, "
                                              "or is settled"}
    with queue.edit(seats.store, role) as doc:
        row = doc["batches"][bid]
        taken = [n for n in outcome.get("items") or [] if (doc["items"].get(str(n)) or {}).get("state") in queue.OPEN]
        run = outcome.get("run") or outcome.get("label") or "the Desk"
        for n in taken:
            doc["items"][str(n)].update(state=DESK, batch=bid, settled_at=now, desk_run=run)
        rest = [n for n in row.get("items") or [] if n not in taken]
        row["desk"] = {**outcome, "items": taken, "at": now,
                       **({"refs": (row.get("desk") or {}).get("refs") or {}} if after else {})}
        if after:   # the copy is out: what it left to the Desk and the Desk did not take is owed to the primary
            _owe_note(doc, row)
        elif taken and rest:
            position = {n: k for k, n in enumerate(row["items"], 1)}
            row["text"] = compose_batch(
                bid, [doc["items"].get(str(n)) or {"n": n, "at": row.get("created_at") or now} for n in rest],
                title=row.get("sender") or "Inbox", now=float(row.get("created_at") or now),
                urgent=bool(row.get("urgent")), numbers=[position[n] for n in rest],
                desk=f"{len(taken)} more with the Desk ({run})")
        elif taken:
            row.update(state=DESK, answered_at=now, left=[])
        final = dict(row)
    log("desk", batch=bid, **{k: v for k, v in final["desk"].items() if k not in ("at", "note")}, left=rest)
    if after:
        said = (f"{bid} offered after its at-once copy: {len(taken)} with the Desk ({run})" if taken else
                f"{bid} offered after its at-once copy: the Desk took none ({outcome.get('state')})")
        noted = _desk_note(seats, role, final, now=now, log=log)
        return said + (f"; {noted}" if noted else "")
    if taken and not rest:
        return (f"{bid} with the Desk: all {len(taken)} item{'' if len(taken) == 1 else 's'} ({run}), "
                "none for the primary")
    return final


def _copy_first(seats, role: str, bid: str, refs: dict, *, now: float, log) -> dict:
    """An urgent batch's at-once copy, written before any Desk runs (Dan's at-once rule; the offer follows the send):
    every item of the batch but those it leaves to the Desk (``_left_to_desk``: what is offered and not urgent, and
    what is offered and the Desk's first, urgent or not: the allocator's own notices, a program's questions), under
    their own positions, its head naming each other urgent item the Desk is offered as the Desk's to answer, the copy
    for Dan's eyes. ``offer_to_desk`` writes it only when it keeps an urgent item, so it is never empty. The batch's
    Desk record becomes ``owed``, with exactly the refs the offer will carry → the row, for ``_send``."""
    with queue.edit(seats.store, role) as doc:
        row = doc["batches"][bid]
        withheld = _left_to_desk({n: doc["items"].get(str(n)) or {} for n in row["items"]}, refs)
        named = [ref for ref, n in refs.items() if n not in withheld]   # offered, urgent, and not the allocator's
        keep = [n for n in row["items"] if n not in withheld]
        position = {n: k for k, n in enumerate(row["items"], 1)}
        row["text"] = compose_batch(
            bid, [doc["items"].get(str(n)) or {"n": n, "at": row.get("created_at") or now} for n in keep],
            title=row.get("sender") or "Inbox", now=float(row.get("created_at") or now), urgent=True,
            numbers=[position[n] for n in keep], desk=_copy_head(named, len(withheld)))
        row["desk"] = {"state": OWED, "at": now, "refs": refs}
        final = dict(row)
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
    copy went to; the batch's reply is then read from it (``reply_to``) → what it did, or None when nothing is owed
    or a refusal waits ``RETRY_AFTER``."""
    bid = batch["id"]
    note = (batch.get("desk") or {}).get("note") or {}
    if note.get("state") != "owed" or now < float(note.get("retry_at") or 0):
        return None
    receipt = seats.door.send(batch["conversation"], note["text"], key=f"batch:{bid}:desk",
                              label=batch.get("sender") or "Inbox", when="now")
    with queue.edit(seats.store, role) as doc:
        row = doc["batches"][bid]
        if receipt.state == "refused":
            row["desk"]["note"]["retry_at"] = now + RETRY_AFTER
        else:
            row["desk"]["note"].update(state="sent", at=now, message_id=receipt.message_id, receipt=receipt.state)
            row["reply_to"] = receipt.message_id
    if receipt.state == "refused":
        if not note.get("retry_at"):   # the first refusal is logged; its retries every 30 s are not
            log("unsent", batch=bid, why=receipt.detail[:300], note=True)
        return f"{bid}: its note to the primary waits: {receipt.detail[:120]}"
    log("desk-note", batch=bid, conversation=batch["conversation"], message_id=receipt.message_id, text=note["text"])
    return f"{bid}: what the Desk did not take went to the primary ({receipt.state}); its reply is read from that"


def _held_refs(held: dict) -> dict:
    """The refs an urgent batch's copy left to the Desk ({ref: item number}) in the batch's own order: the store
    keeps JSON with sorted keys, so ``B0141.10`` would come before ``B0141.2``."""
    return dict(sorted((held.get("refs") or {}).items(), key=lambda ref: int(ref[0].rsplit(".", 1)[1])))


def _desk_owed(batch: dict) -> bool:
    """A sent batch whose Desk step is unfinished: an urgent batch's offer that follows its at-once copy (owed or
    offering), or the note that offer owes the primary."""
    held = batch.get("desk") or {}
    return held.get("state") in (OWED, OFFERING) or (held.get("note") or {}).get("state") == "owed"


def desk_batch(batch_id: str, offered: list[tuple[str, int, dict]], *, now: float) -> dict:
    """The Desk's input, ``desk-batch/1`` (spec [ap:UPUFQU] §2.8): ``offered`` is each (ref, item number, item) the
    batch offers, its ref the item's position in the batch (``B0141.2``), the number the primary's text gives it, the
    item as the offer carries it (``_as_offered``: an allocator's own notice under its holder's page). ``urgent``: the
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
#   comment=Shapes one inbox item for offer_to_desk; currently materializes role:allocator notices into 'oc.sh steer "[ap:<page>]"' (current holder's page) because oc_desk.steer_argv refuses role: targets.,
# ]
def _as_offered(seats, item: dict) -> dict | None:
    """The item as the Desk's offer carries it, or None when it is not the Desk's. An item with an address (a program or
    a reply address) that no standing role answers (``_role_of``) goes as stored. The allocator's own notice, whose
    answer goes to the allocator role, goes too (Dan's ruling [ap:F8AWGW]), under the allocator holder's page now as its
    reply address (``oc.sh steer "[ap:PAGE]"``, [ap:IOIC99]): the Desk's command keeps a role target for the Manager
    (spec [ap:UPUFQU] §8.10), and ``oc.sh steer`` delivers a holder's page to the holder now, so the Desk can take it
    and answer the allocator. Only the offer's copy is readdressed, the page its only address (no ``program`` or
    ``sid`` beside it, which the Desk would answer instead); the stored item keeps ``role:allocator``. With nobody
    holding the allocator, its notice is not offered and stays with the primary. A message another sender addresses to
    the allocator (``role:allocator``, the allocator's page) is no notice of the allocator's own: it stays with the
    primary, as every item another standing role answers does."""
    if not (item.get("program") or item.get("reply")):
        return None
    answered_by = _role_of(seats, item)
    if answered_by is None:
        return item
    if answered_by != "allocator" or not _allocator_notice(item):
        return None
    page = _allocator_page(seats)
    if not page:
        return None
    return {**{k: v for k, v in item.items() if k not in ("program", "sid")}, "reply": f'oc.sh steer "{page}"'}


def _allocator_page(seats) -> str | None:
    """The allocator holder's page now, or None: nobody holds the allocator, its tenure has no page, or the holder
    cannot be read (its notices then keep the primary's path)."""
    try:
        holder = seats.holder("allocator")
    except Exception:  # noqa: BLE001 — an unreadable holder offers nothing of the allocator's: the primary's path
        return None
    return holder.page if holder is not None and holder.page else None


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


def _offer(runner, payload: dict) -> tuple[int | None, str, str]:
    """Write ``payload`` (desk-batch/1) to a file of its own, hand the file to ``runner``, remove it after: the Desk
    keeps its own copy in its run (``batch.json``). A runner that raises is an offer that failed (exit None)."""
    fd, path = tempfile.mkstemp(prefix=f"desk-batch-{payload['batch']}-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        return runner(path)
    except Exception as error:  # noqa: BLE001 — an offer that could not be made: the whole batch goes to the primary
        return None, "", f"{type(error).__name__}: {error}"
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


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


def _read(seats, role, batch, *, now, reader, log, **_) -> str | None:
    """One read of a sent batch's reply, without waiting → what it did, or None while it waits. The reply is read from
    the last message the batch sent the primary: its follow-up once asked, else the Desk's note (``reply_to``), else
    the batch. A verdict other than ``answered`` waits, as it always has, until the batch's reply window (the delivery
    table's, ``policy.window``) has run from that message's send (``sent_at``; a legacy row without it, from
    ``created_at``); the first such read past it expires the batch (``_carry_over``): its open items ride the next
    batch, or, none open, it is answered. A reader that raises is an interrupted read: never an answer, never an
    expiry."""
    asked = batch.get("asked_again") or {}
    mid = asked.get("message_id") or batch.get("reply_to") or batch.get("message_id")   # reply_to: the Desk's note
    verdict, text = (reader or _reader)(batch.get("conversation"), mid)
    if verdict != "answered":
        every = policy.window()
        note = (batch.get("desk") or {}).get("note") or {}
        went = asked.get("at") if asked.get("message_id") else note.get("at") if batch.get("reply_to") else None
        since = float(went or batch.get("sent_at") or batch.get("created_at") or 0)   # a legacy row: when composed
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
            doc["batches"][batch["id"]].update(state="answered", answered_at=now, left=[])
        return f"{batch['id']}: nothing in it waits on the primary's answer: settled"
    if not asked:
        follow = (f"{TOKEN} {batch['id']}: your reply had no answer line for it. Answer each item on its own line: "
                  f"`{batch['id']}.N → TARGET: …` (with `(rules, under [ap:X])` or `(Dan rules)` after the target for "
                  f"a ruling), `{batch['id']}.N (noted)`, or `{batch['id']} (hold)`.")
        receipt = seats.door.send(batch["conversation"], follow, key=f"batch:{batch['id']}:ask",
                                  label=batch.get("sender") or "Inbox", when="idle")
        if receipt.state == "refused":
            return f"{batch['id']}: its follow-up waits ({receipt.detail[:100]})"
        with queue.edit(seats.store, role) as doc:
            doc["batches"][batch["id"]]["asked_again"] = {"at": now, "message_id": receipt.message_id}
        log("asked-again", batch=batch["id"], message_id=receipt.message_id)
        return f"{batch['id']}: no answer line; asked once"
    _carry_over(seats, role, batch, now=now)
    log("unanswered", batch=batch["id"])
    return f"{batch['id']}: asked once, still no answer line: its items ride the next batch"


def _carry_over(seats, role, batch, *, now, expired=None) -> list[int]:
    """The batch stops waiting for the primary's answer: its follow-up still had no answer line, or its reply window
    closed (``expired``: the verdict and words of the read that expired it, and its window, kept on the row). Each of
    its items still open is asked about once more and rides the next batch, which composes it under a new id and Door
    key in the window already open, else in one the delivery table's window from now: the batch ends ``unanswered``.
    An expiry that finds none open (each settled, or the Desk's) ends it ``answered`` instead: nothing is owed, nothing
    sent. One transaction → the items carried."""
    with queue.edit(seats.store, role) as doc:
        row = doc["batches"][batch["id"]]
        carried = [n for n in batch["items"] if (doc["items"].get(str(n)) or {}).get("state") in queue.OPEN]
        if expired is not None:
            row["expired"] = {**expired, "at": now}
        if expired is not None and not carried:
            row.update(state="answered", answered_at=now, left=[])
        else:
            row.update(state="unanswered", answered_at=now)
            for n in carried:
                doc["items"][str(n)]["asked"] = int(doc["items"][str(n)].get("asked") or 0) + 1
            if not doc.get("window"):
                every = policy.window()
                doc["window"] = {"opened_at": now, "every": every, "why": f"{batch['id']} unanswered",
                                 "due_at": now + every}
    return carried


def _settle(seats, role, batch, *, now, relay, log, publisher, **_) -> str | None:
    if now < float(batch.get("relay_retry_at") or 0):
        return None   # a relay met a busy holder, or a target still starting, a moment ago: retry after RETRY_AFTER
    numbers = batch["items"]
    doc = queue.read(seats.store, role)
    items = {n: doc["items"].get(str(n)) or {} for n in numbers}
    lines = batch.get("lines") or []
    hold_all = any(line.get("settle") == "hold" and line.get("item") is None for line in lines)
    via = batch.get("sender") or "Inbox"
    sent, failed, noted, answered, busy_waits = [], [], [], set(), []
    done = dict(batch.get("relays") or {})
    for line in lines:
        if line.get("settle"):
            if line["item"] is not None and line["settle"] == "noted":
                noted.append(numbers[line["item"] - 1])
            continue
        n = numbers[line["item"] - 1] if line["item"] else None
        words = line["text"] + (f"\n\n{line['adds']}" if line.get("adds") else "")
        key = f"{line['item'] or 0}:{hashlib.sha1(words.encode('utf-8')).hexdigest()[:12]}"
        if key in done:
            if n and done[key].get("rc") == 0:
                answered.add(n)
            continue
        entry = _relay_one(seats, batch, line, items.get(n) or {}, key=f"batch:{batch['id']}:{key}", via=via,
                           relay=relay)
        if entry.get("sent") == "busy":
            if now < _held_until(batch):
                busy_waits.append((line["target"], entry.get("output") or "busy"))
                continue
            # past its delivery window: the held line fails, and its item rides the next batch, as any failed line's does
            entry = {**entry, "sent": "not sent", "rc": entry.get("rc") or 1,
                     "output": f"held past its delivery window ({policy.window() / 60:g} min from the reply): "
                               f"{entry.get('output') or 'busy'}"}
        entry.update(item=n, at=now)
        log("relayed", batch=batch["id"], **entry)
        with queue.edit(seats.store, role) as d:
            d["batches"][batch["id"]].setdefault("relays", {})[key] = entry
        (sent if entry["rc"] == 0 else failed).append(entry)
        if entry["rc"] == 0 and n:
            answered.add(n)
    if busy_waits:
        with queue.edit(seats.store, role) as d:
            d["batches"][batch["id"]]["relay_retry_at"] = now + RETRY_AFTER
        if not batch.get("relay_retry_at"):
            log("relay-waits", batch=batch["id"], target=busy_waits[0][0], why=busy_waits[0][1][:300])
        return f"{batch['id']} relay waits: {busy_waits[0][0]} · {busy_waits[0][1][:120]}"
    left = []
    with queue.edit(seats.store, role) as d:
        for n in numbers:
            item = d["items"].get(str(n))
            if not item or item.get("state") not in queue.OPEN:
                continue
            if n in answered:
                item.update(state="relayed", batch=batch["id"], settled_at=now)
            elif n in noted:
                item.update(state="noted", batch=batch["id"], settled_at=now)
            else:
                item["asked"] = int(item.get("asked") or 0) + (0 if hold_all else 1)
                left.append(n)
        d["batches"][batch["id"]].pop("relay_retry_at", None)
        d["batches"][batch["id"]].update(state="answered", answered_at=now, left=left)
        if left and not d.get("window"):
            every = policy.window()
            d["window"] = {"opened_at": now, "every": every, "why": f"carried over from {batch['id']}",
                           "due_at": now + every}
    for n in noted:
        log("noted", batch=batch["id"], n=n)
    # A refused or failed publish raises here: Seats' step report — the keeper's heartbeat, which `oc.sh engine
    # status` prints — carries it, never swallowed; log.jsonl stays the record.
    (publisher or _publish)()
    unconfirmed = sum(1 for e in sent if e.get("sent") == "unknown")
    debt = sum(1 for e in sent if e.get("record_debt"))
    return (f"{batch['id']} settled: {len(sent)} sent, {len(noted)} noted, {len(failed)} failed, "
            f"{len(left)} still open"
            + (f", {unconfirmed} handed over unconfirmed (never resent)" if unconfirmed else "")
            + (f", {debt} delivered with no record (record debt)" if debt else "")
            + (" (held by the primary)" if hold_all else ""))


# @beacon[
#   id=engine-seats@relay_one,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Relays one Manager batch reply line once: standing role: addresses go through seats.deliver (Door), while program/worker targets call oc_inbox_agent.relay_send forwarding any stored --sid.,
# ]
def _relay_one(seats, batch, line, item, *, key, via, relay) -> dict:
    """One answer line to its target, once: a standing role's address through seats.deliver (the Door), anything
    else (a program, a worker's socket) through oc_steer's relay, under the store's once-only key. A standing holder
    the Door's receipt types busy (``code`` ``SEND_BUSY``, never the detail's words) is held, ``sent: "busy"``, and tried
    again after RETRY_AFTER until its delivery window, as a target still starting is. The relay's own
    receipt boundary says what became of it (``_sent``; oc_steer's dispatch and delivery hooks): sent counts as sent
    whatever became of its record (a failed record is record debt, kept visible on the entry, never a reason to send
    again); not sent frees the key (the item rides the next batch; one that met the keeper's Workflowy deadline raises
    WorkflowyUnreachable, and one that met its Claude host bound ClaudeHostUnreachable, so the batch is settled again
    next pass, the line sent then, once; that bound includes a resumed session's readiness watch that ran out, and a
    steer or Send the host never got reads not sent, never unknown; a target still starting, a Claude session's
    launching or initializing, is held like a busy holder, ``sent: "busy"``, and tried again after RETRY_AFTER until
    its delivery window, ``_held_until``, has passed: then ``_settle`` fails it and its item rides the next batch);
    unknown keeps the exact message id oc_steer bound
    before its first write as the key's intent, which the keeper reconciles by that id (the Door's receipt): settled,
    never sent again. The entry's ``sent`` says which."""
    target = line["target"]
    entry = {"target": target, "kind": line["kind"], "under": line.get("under"), "text": line["text"],
             **({"adds": line["adds"]} if line.get("adds") else {})}
    hosted = pass_host_mark()
    resolved = seats.resolve(target)
    if resolved.kind == "role":
        import oc_steer
        voice = oc_steer.voice(None, line["kind"] in ("dan", "rules"), batch.get("number"), line.get("under"),
                               relay={"number": batch.get("number"), "via": via, "dan": line["kind"] == "dan",
                                      "under": line.get("under")})
        label = {k: voice.get(k) for k in ("sender", "under", "reply", "via")}
        label.update(rules=line["kind"] in ("dan", "rules"), nnn=batch.get("number"), adds=line.get("adds"))
        try:
            got = seats.deliver(target, line["text"], label=label, key=key, sender=f"Manager-Session-"
                                f"{batch.get('number')}", kind="relay")
        except Unheld as why:
            return {**entry, "rc": 1, "output": str(why)}
        ok = got.state in ("delivered", "pending")
        if got.state == "refused" and got.receipt.code == SEND_BUSY:   # the Door's typed busy holder: held
            return {**entry, "rc": 1, "to": got.session, "redirect": got.resolved.redirect,
                    "sent": "busy", "output": got.receipt.detail}
        if got.state == "refused" and host_missed_since(hosted):   # the Door freed its key: nothing went out
            raise ClaudeHostUnreachable(f"the relay to {target} met the pass's Claude host bound before anything was "
                                        "sent: the batch settles next pass", what=f"relay to {target}")
        if got.state == "refused" and _starting(got.receipt.detail):   # held as a busy holder is, nothing sent
            return {**entry, "rc": 1, "to": got.session, "redirect": got.resolved.redirect, "sent": "busy",
                    "output": f"still starting, held for a later pass ({got.receipt.detail})"}
        return {**entry, "rc": 0 if ok else 1, "to": got.session, "redirect": got.resolved.redirect,
                "sent": "sent" if ok else "not sent" if got.state == "refused" else "unknown",
                **({} if ok else {"output": got.receipt.detail})}
    program, sid = reply_target(item) if item else (None, None)
    sid = sid if program and ap_core(program) == ap_core(target) else None
    before = _relayed(seats, key)
    if before is not None:   # an earlier attempt of this very line: what it came to, never a second send
        return {**entry, "sid": sid, **before}
    seen: dict = {}

    def dispatched(info: dict) -> None:   # oc_steer binds the exact native message before its first possible write
        seen["dispatched"] = info
        with seats.store.once(key) as act:
            act.intend({"session": info.get("conversation"), "backend": info.get("backend"),
                        "message_id": info.get("message_id"), "target": target, "text": line["text"]})

    mark = pass_mark()
    rc, out = (relay or _relay)(target=target, sid=sid, text=line["text"], kind=line["kind"],
                                under=line.get("under"), number=batch.get("number"), via=via,
                                adds=line.get("adds"), on_dispatch=dispatched,
                                on_delivered=lambda info: seen.setdefault("delivered", info))
    out = out or ""
    sent = _sent(rc, out, seen)
    native = {k: (seen.get("dispatched") or {}).get(k) for k in ("conversation", "message_id")}
    with seats.store.once(key) as act:
        if sent == "not sent":
            if act.intent is not None and act.outcome is None:
                act.release()   # bound, then refused before anything was written: nothing went out
            if missed_since(mark):   # it met the keeper's Workflowy deadline: the batch settles again next pass
                raise WorkflowyUnreachable(f"the relay to {target} could not reach Workflowy: the batch settles "
                                           "next pass", what=f"relay to {target}")
            if host_missed_since(hosted):   # it met the pass's Claude host bound (or its readiness watch): likewise
                raise ClaudeHostUnreachable(f"the relay to {target} met the pass's Claude host bound before anything "
                                            "was sent: the batch settles next pass", what=f"relay to {target}")
            if _still_starting(out):   # its target is still starting: held as a busy holder is, never failed
                return {**entry, "sid": sid, "rc": 1, "sent": "busy",
                        "output": "still starting, held for a later pass (nothing sent)"}
            return {**entry, "sid": sid, "rc": rc or 1, "sent": sent, "output": out[-1500:].strip()}
        if act.intent is None:   # a relay that reported its send without binding its message id first
            act.intend({"target": target, "text": line["text"]})
        if sent == "sent" and act.outcome is None:
            act.done("sent", {"rc": rc, "record": _record_handle(out) or ("failed" if rc else None), **native})
    got = {**entry, "sid": sid, "rc": 0, "sent": sent, "record": _record_handle(out), **native}
    if sent == "unknown":   # handed over and never confirmed: its intent keeps the exact id the keeper reconciles
        got["output"] = (f"handed over as {native.get('message_id')} and never confirmed: reconciled by that id, "
                         "never sent again")
    elif rc:   # delivered, and only its record failed: record debt, kept visible, never a reason to send it again
        got["record_debt"] = out[-600:].strip()
    return got


def _sent(rc: int, out: str, seen: dict) -> str:
    """What became of one relay's send, read at oc_steer's own receipt boundary: ``sent`` (its delivery hook fired, it
    exited 0, or it said the steer WAS delivered and only its record failed), ``not sent`` (it bound no message before
    its first possible write, or said NOT SENT: nothing was handed over, a steer or Send the host never got
    (``oc_claude.NotSent``) included) or ``unknown`` (it bound an exact message id, and neither a delivery nor a
    refusal followed: possibly written)."""
    if seen.get("delivered") or rc == 0 or DELIVERED in out:
        return "sent"
    if not seen.get("dispatched") or "NOT SENT" in out:
        return "not sent"
    return "unknown"


def _held_until(batch: dict) -> float:
    """Until when a replied batch's held relay line (a busy holder, a target still starting) may wait: its delivery
    window, the delivery table's (``policy.window``, the batch's one window), counted from the reply it relays
    (``replied_at``; a legacy row without it, from ``created_at``). Past it the line fails and its item rides the next
    batch, so no held line waits for ever."""
    return float(batch.get("replied_at") or batch.get("created_at") or 0) + policy.window()


def _starting(detail: str | None) -> bool:
    """A standing role's relay the Door refused because its Claude holder is still starting (oc_steer's gate, `wait`:
    launching or initializing): nothing was sent, and the line waits like a busy holder's (``RETRY_AFTER``)."""
    import oc_steer
    return oc_steer.CLAUDE_STARTING in (detail or "")


def _still_starting(out: str) -> bool:
    """A program's relay that oc_steer did not send because its Claude target is still starting (its STILL_STARTING
    line, printed only for that gate): the line waits like a busy holder's (``RETRY_AFTER``), never fails."""
    import oc_steer
    return oc_steer.STILL_STARTING in (out or "")


def _relayed(seats, key: str) -> dict | None:
    """What an earlier attempt of this line came to, from its once key, never sent again: sent (rc 0), unknown (its
    exact message id is read through the Door's receipt first: delivered or pending now is sent; still unconfirmed
    stays unknown, settled and never resent), or None when no attempt holds the key."""
    with seats.store.once(key) as act:
        intent, outcome, evidence = act.intent, act.outcome, act.evidence or {}
    if intent is None:
        return None
    if outcome is None and intent.get("message_id"):
        seats.door.receipt(key)   # the session's own record of that exact id settles it, when it shows it
        with seats.store.once(key) as act:
            outcome, evidence = act.outcome, act.evidence or {}
    if outcome in ("sent", "delivered", "pending"):
        return {"rc": 0, "sent": "sent", "output": "relayed before", "record": evidence.get("record")}
    return {"rc": 0, "sent": "unknown", "output": (
        f"handed over as {intent['message_id']} and never confirmed: reconciled by that id, never sent again"
        if intent.get("message_id") else "a relay of this line began and its outcome is unknown: never sent again")}


# ---------------------------------------------------------------------------------------------- the world

def _number(title: str | None) -> str | None:
    m = re.search(r"Manager-Session-(\d{3,4}(?:-[a-z])?)", str(title or ""))
    return m.group(1) if m else None


def _record_handle(output: str) -> str | None:
    m = re.search(r"📨 recorded under .*? → (\[ap:[A-Z0-9]+\])", output or "")
    return m.group(1) if m else None


def _adopted_primary(seats):
    import oc_managers
    return oc_managers.adopt_primary(seats)


def _reader(conversation: str, message_id: str) -> tuple[str, str]:
    import oc_inbox_agent
    return oc_inbox_agent.wait_reply(conversation, message_id, deadline=time.monotonic())


def _relay(**line) -> tuple[int, str]:
    import oc_inbox_agent
    return oc_inbox_agent.relay_send(**line)


def _desk_off(desk) -> bool:
    """No Desk can start: the default offer while the engine's live sends are off (``OC_ENGINE_SENDS=off``, the test
    suite's switch). An urgent batch then has no offer to put its copy before: it goes as composed, at once."""
    return desk is None and os.environ.get(SENDS_ENV) == "off"


# @beacon[
#   id=engine-seats@_desk,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=The engine's Desk start, the one wait in the keeper's pass on the Desk: subprocess.run of oc.sh desk run --batch-file F --json with timeout DESK_TIMEOUT (120 s), blocking the pass until the Desk seat has started. Exit None when it timed out and was stopped, could not start, or OC_ENGINE_SENDS=off.,
# ]
def _desk(path: str) -> tuple[int | None, str, str]:
    """One ``oc.sh desk run --batch-file PATH --json`` (the Desk's own command, unchanged), bounded by DESK_TIMEOUT →
    (its exit code, stdout, stderr). Exit None: it gave no exit (timed out and stopped, or could not start), or the
    engine's live sends are off (``OC_ENGINE_SENDS=off``, the test suite's switch: no test starts a real Desk)."""
    if os.environ.get(SENDS_ENV) == "off":
        return None, "", f"not offered: the engine's live sends are off ({SENDS_ENV}=off)"
    import subprocess
    oc_sh = Path(__file__).resolve().parents[2] / "oc.sh"
    command = ["bash", str(oc_sh), "desk", "run", "--batch-file", path, "--json"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=DESK_TIMEOUT, check=False,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "", f"`oc.sh desk run` gave no answer in {DESK_TIMEOUT:.0f} s and was stopped"
    except OSError as error:
        return None, "", f"`oc.sh desk run` could not start: {error}"
    return done.returncode, done.stdout or "", done.stderr or ""


def _log(event: str, **fields) -> None:
    import oc_inbox_agent
    oc_inbox_agent.log_event(event, **fields)


def _publish() -> None:
    import oc_inbox_agent
    oc_inbox_agent.publish()
