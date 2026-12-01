"""The inbox's batch, a duty of the role (spec [ap:D0GOY0] §13.3): a state machine the keeper advances one step per
pass, with no long-lived process anywhere, so a handover strands nothing in a retired holder's shell.

A batch (``seats_batches``) moves ``composed`` → ``sent`` → ``replied`` → ``answered``, or ends ``unanswered``:

| state      | ``advance`` does                                                                  | then        |
|------------|-----------------------------------------------------------------------------------|-------------|
| (none out) | at the window's stored due time (or at once for an urgent item), composes the     | composed    |
|            | batch from the role's held items, plus any item still ``new`` past twice the      |             |
|            | role's ``nudge`` time, marked *not seen by the inbox*                              |             |
| composed   | sends it to ``holder("primary")`` through the Door, key ``batch:B0141``, never into | sent        |
|            | a turn in progress (``when="idle"``; urgent: ``now``); a busy primary: again 30 s |             |
|            | later (the clock's ``RETRY_AFTER``), each try one Claude gate read               |             |
| sent       | reads the primary's reply to it once, without waiting (oc_ask's answer window);   | replied     |
|            | a reply with no answer line is asked about once (key ``batch:B0141:ask``)          |             |
| replied    | relays each answer line once (key ``batch:B0141:‹item›:‹digest›``): a role's       | answered    |
|            | address through ``seats.deliver``, a program's through oc_steer (recorded)        |             |

Unanswered items ride the next batch; a batch interrupted anywhere resumes at its stored state, and the Door's and
the store's once-only keys make a crash between ``composed`` and ``sent`` send it once, and one between ``sent`` and
``replied`` never send it again. A relay that could not reach Workflowy under the keeper's deadline sent nothing and
leaves the batch ``replied``, settled again next pass; one that went out and could only not be recorded counts as sent. Every window the batch opens (items found waiting without one, carried over, or
unanswered) is the delivery table's (``policy.window``: 15 minutes, always); an urgent item is one the table sends at
once (§17). One batch is out with the primary at a time, except that an urgent item never waits for an earlier batch's
reply: it goes out beside it, and each batch out is read in turn.

``advance(seats, role)`` is the keeper's step for duty kind ``batch`` (S-B's registry calls it); ``oc.sh inbox_agent
tick --now`` runs the same step by hand. ``compose_batch`` and ``parse_reply`` are the batch's two text formats.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re
import time

from workflowy_invocation import WorkflowyUnreachable, missed_since, pass_mark

from . import policy, queue
from .address import Unheld
from .clock import RETRY_AFTER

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
#   comment=The primary's batch text: one line per item with its sender, its reply ADDRESS as the primary answers it (→ allocator, → [ap:PROG]), summary and recommendation; optional repeat-stop details and the clean finish's (noted) hint only in room left under the send cap. No page instruction: a reply to a role reaches its holder now.,
# ]
def compose_batch(batch_id: str, items: list[dict], *, title: str, now: float, urgent: bool = False) -> str:
    """Compose the required batch first so finish annotations cannot make it too long to send."""
    head = (f"{'⚡ Urgent' if urgent else '📦 Batch'} {batch_id} · {len(items)} item{'' if len(items) == 1 else 's'} · "
            f"{title} · {hhmm(now)} UTC")
    lines = [head, ""]
    details, hints = [], []
    for k, item in enumerate(items, 1):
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
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=One step of the inbox role's batch duty (§13.3), the keeper's step for duty kind batch and `inbox_agent tick --now` by hand: settle a replied batch (each line relayed once: a role through seats.deliver, a program through oc_steer, recorded), else send a composed batch to holder("primary") through the Door (idle; urgent now; a refusal, the primary's turn in progress, is tried again 30 s later), else read each sent batch's reply once without waiting (ask once when it has no answer line), else compose one at the window's stored due time (the delivery table's window) from the role's held items and items never seen by the inbox. One batch is out at a time, except that an item the delivery table sends at once (urgent) never waits for an earlier batch's reply. → what it did, or None.,
# ]
def advance(seats, role: str = "inbox", duty=None, *, now: float | None = None, force: bool = False,
            primary=None, reader=None, relay=None, log=None, publisher=None) -> str | None:
    """One step. ``force``: compose now whatever the window (`tick --now`). The world, injectable for tests:
    ``primary() → Tenure | None`` (a fresh adoption of the current primary; default oc_managers.adopt_primary, else
    the last adopted tenure), ``reader(conversation, message_id) → (verdict, text)`` (one read, no waiting),
    ``relay(**line) → (rc, output)`` (a program's line through oc_steer), ``log(event, **fields)``, ``publisher()``."""
    now = time.time() if now is None else now
    log = log or _log
    doc = queue.read(seats.store, role)
    out = sorted((b for b in doc["batches"].values() if b.get("state") in queue.OUT),
                 key=lambda b: (b.get("created_at") or 0, b["id"]))
    world = dict(now=now, primary=primary, reader=reader, relay=relay, log=log, publisher=publisher)
    for state, step in (("replied", _settle), ("composed", _send)):
        batch = next((b for b in out if b["state"] == state), None)
        if batch is not None:
            return step(seats, role, batch, **world)
    for batch in (b for b in out if b["state"] == "sent"):   # each batch out is read: an urgent one may sit beside
        said = _read(seats, role, batch, **world)
        if said is not None:
            return said
    if out and not any(i["state"] == "urgent" for i in queue.waiting(doc)):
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


def _send(seats, role, batch, *, now, primary, log, **_) -> str | None:
    if now < float(batch.get("retry_at") or 0):
        return None   # refused a moment ago (the primary's turn in progress): tried again after RETRY_AFTER
    found = None
    try:
        found = (primary or _adopted_primary)(seats)
    except Exception as error:  # noqa: BLE001 — an unreadable reading keeps the last adopted primary
        log("primary-unread", batch=batch["id"], why=" ".join(str(error).split())[:200])
    found = found or seats.holder("primary")
    if found is None:
        return f"{batch['id']} waits: no primary has been adopted"
    receipt = seats.door.send(found.session, batch["text"], key=f"batch:{batch['id']}",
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
        to=found.title, conversation=found.session, message_id=receipt.message_id, text=batch["text"])
    return f"{batch['id']} sent to {found.title} ({receipt.state})"


def _read(seats, role, batch, *, now, reader, log, **_) -> str | None:
    asked = batch.get("asked_again") or {}
    mid = asked.get("message_id") or batch.get("message_id")
    verdict, text = (reader or _reader)(batch.get("conversation"), mid)
    if verdict != "answered":
        return None if verdict == "not yet" else f"{batch['id']}: {verdict}: {text[:120]}"
    lines, odd = parse_reply(text, batch["id"], len(batch["items"]))
    log("answered", batch=batch["id"], lines=len(lines), ignored=odd, text=text, again=bool(asked))
    if lines:
        with queue.edit(seats.store, role) as doc:
            doc["batches"][batch["id"]].update(state="replied", replied_at=now, reply=text, lines=lines, odd=odd)
        return f"{batch['id']} answered: {len(lines)} line{'' if len(lines) == 1 else 's'}"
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
    with queue.edit(seats.store, role) as doc:
        doc["batches"][batch["id"]].update(state="unanswered", answered_at=now)
        for n in batch["items"]:
            item = doc["items"].get(str(n))
            if item and item.get("state") in queue.OPEN:
                item["asked"] = int(item.get("asked") or 0) + 1
        if not doc.get("window"):
            every = policy.window()
            doc["window"] = {"opened_at": now, "every": every, "why": f"{batch['id']} unanswered", "due_at": now + every}
    log("unanswered", batch=batch["id"])
    return f"{batch['id']}: asked once, still no answer line: its items ride the next batch"


def _settle(seats, role, batch, *, now, relay, log, publisher, **_) -> str | None:
    numbers = batch["items"]
    doc = queue.read(seats.store, role)
    items = {n: doc["items"].get(str(n)) or {} for n in numbers}
    lines = batch.get("lines") or []
    hold_all = any(line.get("settle") == "hold" and line.get("item") is None for line in lines)
    via = batch.get("sender") or "Inbox"
    sent, failed, noted, answered = [], [], [], set()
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
        entry.update(item=n, at=now)
        log("relayed", batch=batch["id"], **entry)
        with queue.edit(seats.store, role) as d:
            d["batches"][batch["id"]].setdefault("relays", {})[key] = entry
        (sent if entry["rc"] == 0 else failed).append(entry)
        if entry["rc"] == 0 and n:
            answered.add(n)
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
        d["batches"][batch["id"]].update(state="answered", answered_at=now, left=left)
        if left and not d.get("window"):
            every = policy.window()
            d["window"] = {"opened_at": now, "every": every, "why": f"carried over from {batch['id']}",
                           "due_at": now + every}
    for n in noted:
        log("noted", batch=batch["id"], n=n)
    try:
        (publisher or _publish)()
    except Exception:  # noqa: BLE001 — the Workflowy copy of the log is best effort
        pass
    return (f"{batch['id']} settled: {len(sent)} sent, {len(noted)} noted, {len(failed)} failed, "
            f"{len(left)} still open" + (" (held by the primary)" if hold_all else ""))


def _relay_one(seats, batch, line, item, *, key, via, relay) -> dict:
    """One answer line to its target, once: a standing role's address through seats.deliver (the Door), anything
    else (a program, a worker's socket) through oc_steer's relay, under the store's once-only key. A relay that met the
    keeper's deadline: delivered with only its record missing, it counts as sent; else nothing went out, and it raises
    WorkflowyUnreachable so the batch is settled again next pass."""
    target = line["target"]
    entry = {"target": target, "kind": line["kind"], "under": line.get("under"), "text": line["text"],
             **({"adds": line["adds"]} if line.get("adds") else {})}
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
        return {**entry, "rc": 0 if ok else 1, "to": got.session, "redirect": got.resolved.redirect,
                **({} if ok else {"output": got.receipt.detail})}
    program, sid = reply_target(item) if item else (None, None)
    sid = sid if program and ap_core(program) == ap_core(target) else None
    with seats.store.once(key) as act:
        if act.outcome is not None:
            return {**entry, "rc": 0, "sid": sid, "output": "relayed before"}
        if act.intent is not None:
            return {**entry, "rc": 1, "sid": sid, "output": "a relay of this line began and its outcome is unknown: "
                                                           "never sent again"}
        act.intend({"target": target, "text": line["text"]})
        mark = pass_mark()
        rc, out = (relay or _relay)(target=target, sid=sid, text=line["text"], kind=line["kind"],
                                    under=line.get("under"), number=batch.get("number"), via=via,
                                    adds=line.get("adds"))
        unreachable = rc != 0 and missed_since(mark)   # a Workflowy read or write of the relay met the pass's deadline
        if unreachable and DELIVERED in (out or ""):   # delivered; only its record could not be written
            act.done("sent", {"rc": rc, "record": "not written: Workflowy unreachable"})
            rc = 0
        elif unreachable:   # nothing was delivered: the batch is settled again next pass, never this line dropped
            act.release()
            raise WorkflowyUnreachable(f"the relay to {target} could not reach Workflowy: the batch settles next pass",
                                       what=f"relay to {target}")
        elif rc == 0:
            act.done("sent", {"rc": rc})
        else:
            act.release()   # nothing was sent: the item rides the next batch
    return {**entry, "sid": sid, "rc": rc, **({"output": out[-1500:].strip()} if rc else {}),
            "record": _record_handle(out)}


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


def _log(event: str, **fields) -> None:
    import oc_inbox_agent
    oc_inbox_agent.log_event(event, **fields)


def _publish() -> None:
    import oc_inbox_agent
    oc_inbox_agent.publish()
