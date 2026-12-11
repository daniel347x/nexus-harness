"""Migration of today's registries into the store (spec [ap:D0GOY0] §11.4, §19.1): ``oc.sh standing migrate``.

Every registered session becomes a tenure numbered as **its page is titled**, the number on Dan's screen, so the
allocator's registry Allocator-001…035 become tenures 024…058 and the inbox's Inbox-001 becomes 012 (Inbox-013…036
keep theirs); each keeps its registry title as ``legacy_title``. The next allocator is then Allocator-059 and the next
inbox Inbox-037: one number per role, and no second count anywhere.

What moves: both registries (``current``, ``sessions``) → ``seats_tenures``; the inbox's items, batches, counters,
window and findings → its role queue (``queue.py``); the allocator's next wake → its ``wake`` duty row; the host's
armed check-in (when given) → the ``watch`` role's ``check-in`` duty row; the inbox's published log pages → its
findings (``📜 YYYY-MM-DD``). The inbox's watches are the Switchboard's to carry (``engine.switchboard.watches.
migrate_plan``/``migrate_apply``, which ``oc.sh standing migrate`` runs beside this), so the state file is wholly moved.

``plan(…)`` is pure and prints; ``apply(store, plan)`` writes it in one transaction and is idempotent: a role the store
already holds tenures for, or a queue it already holds items for, is left exactly as it is.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import time

from . import clock, queue, tenures
from .tenures import backend_of

ROLES = {"inbox": "Inbox", "allocator": "Allocator"}


@dataclass
class Plan:
    tenures: list[dict] = field(default_factory=list)
    queue: dict | None = None
    duties: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def next_numbers(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for row in self.tenures:
            out[row["role"]] = max(out.get(row["role"], 0), row["number"] + 1)
        return out


def page_number(title: str | None, name: str) -> int | None:
    m = re.search(rf"\b{name}-(\d+)\b", str(title or ""))
    return int(m.group(1)) if m else None


def _ap(handle) -> str | None:
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return f"[ap:{m.group(1).upper()}]" if m else None


def role_tenures(role: str, state: dict, titles: dict[str, str], plan: Plan) -> list[dict]:
    """The registry of one role as tenures, numbered by their pages' titles."""
    name = ROLES[role]
    sessions = state.get("sessions") or {}
    current = state.get("current")
    ordered = sorted(sessions.items(), key=lambda kv: (kv[1].get("started_at") or 0, kv[0]))
    rows: list[dict] = []
    for i, (sid, record) in enumerate(ordered):
        page = record.get("page")
        number = page_number(titles.get(_ap(page) or page or ""), name)
        if number is None:
            plan.problems.append(f"{role}: {sid} (registry {record.get('title') or '?'}) has page {page or 'none'}, "
                                 "whose title could not be read as " f"{name}-NNN")
            continue
        following = ordered[i + 1][1] if i + 1 < len(ordered) else None
        stopped = record.get("stopped_at")
        if sid == current and stopped is None and following is None:
            ended, ending = None, None                        # the holder now
        elif following is None:
            ended, ending = (stopped or record.get("started_at") or 0), "stood_down"
        else:                                                 # handed over: at its stand-down or its successor's start
            ended = min(x for x in (stopped, following.get("started_at") or 0) if x is not None)
            ending = "handover"
        try:
            backend = backend_of(sid)
        except ValueError:
            plan.problems.append(f"{role}: {sid!r} is not an exact session id")
            continue
        rows.append({"role": role, "number": number, "title": f"{name}-{number:03d}", "session": sid,
                     "backend": backend, "page": page, "started_at": float(record.get("started_at") or 0),
                     "ended_at": ended, "ending": ending, "successor_of": rows[-1]["number"] if rows else None,
                     "agent": record.get("agent"), "legacy_title": record.get("title")})
    numbers = [r["number"] for r in rows]
    if len(set(numbers)) != len(numbers) or numbers != sorted(numbers):
        plan.problems.append(f"{role}: the page numbers do not rise one tenure after another ({numbers})")
    if sum(1 for r in rows if r["ended_at"] is None) > 1:
        plan.problems.append(f"{role}: more than one open tenure")
    return rows


def _queue(inbox: dict) -> dict:
    items = {}
    for key, item in (inbox.get("items") or {}).items():
        item = dict(item)
        if item.get("sender_kind") == "allocator":
            item["reply"] = "role:allocator"   # §12.2: the allocator's notices are answered to the role, never a page
        items[str(key)] = item
    window = inbox.get("window") or None
    if window:   # the delivery table's window, always (§17): an hourly window kept while Claude ran hot is cut to it
        from . import policy
        window = dict(window)
        window["every"] = min(float(window.get("every") or policy.window()), policy.window())
        window["due_at"] = float(window.get("opened_at") or time.time()) + window["every"]
    findings = {k: dict(v) for k, v in (inbox.get("findings") or {}).items()}
    for day, pages in (inbox.get("published") or {}).items():   # oc_inbox_agent.PUBLISHED: the day's log pages
        if isinstance(pages, dict) and pages:
            at = time.mktime(time.strptime(day, "%Y-%m-%d")) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else time.time()
            findings[f"📜 {day}"] = {"at": at, "state": "published", "pages": dict(pages)}
    return {"items": items, "batches": {k: dict(v) for k, v in (inbox.get("batches") or {}).items()},
            "next_item": int(inbox.get("next_item") or 1), "next_batch": int(inbox.get("next_batch") or 1),
            "findings": findings, "window": window}


# @beacon[
#   id=engine-seats@migrate_plan,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh standing migrate's plan (§19.1): both registries as tenures numbered by their pages' titles (the next allocator Allocator-059, the next inbox Inbox-037), the inbox's queue (items, batches, counters, window cut to the delivery table's, findings; the allocator's notices answered to role:allocator), the allocator's next wake and the host's armed check-in as duty rows. Pure; problems refuse the apply.,
# ]
def plan(inbox: dict, allocator: dict, titles: dict[str, str], *, coverage: dict | None = None) -> Plan:
    """The migration of the two state files (and the host's coverage reading, when given)."""
    out = Plan()
    out.tenures += role_tenures("inbox", inbox, titles, out)
    out.tenures += role_tenures("allocator", allocator, titles, out)
    out.queue = _queue(inbox)
    current = (allocator.get("sessions") or {}).get(allocator.get("current")) or {}
    if current.get("next_wake_at") is not None or current.get("last_wake_at") is not None:
        out.duties.append({"role": "allocator", "duty": "wake", "due_at": current.get("next_wake_at"),
                           "last_done_at": current.get("last_wake_at"), "state": "done"})
    if coverage and coverage.get("next_wake_at") is not None:
        out.duties.append({"role": "watch", "duty": "check-in", "due_at": coverage["next_wake_at"],
                           "last_done_at": coverage.get("last_check_at"), "state": "done"})
    for role, number in sorted(out.next_numbers().items()):
        out.notes.append(f"the next {role} is {ROLES[role]}-{number:03d}")
    return out


def apply(store, migration: Plan) -> list[str]:
    """Write the plan in one transaction; what the store already holds is left alone. → what was written."""
    if migration.problems:
        raise ValueError("the migration has problems; nothing written: " + "; ".join(migration.problems))
    tenures.ensure(store)
    queue.ensure(store)
    clock.ensure(store)
    done: list[str] = []
    with store.write("seats") as tx:
        for role in ROLES:
            rows = [r for r in migration.tenures if r["role"] == role]
            held = tx.execute("SELECT COUNT(*) FROM seats_tenures WHERE scope='' AND role=?", (role,)).fetchone()[0]
            if held:
                done.append(f"{role}: the store already holds {held} tenure(s): left as it is")
                continue
            tx.executemany("INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, "
                           "page, started_at, ended_at, ending, successor_of, agent, legacy_title, state, source, "
                           "version, briefs_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           [("", r["role"], r["number"], "", r["title"], r["session"], r["backend"], r["page"],
                             r["started_at"], r["ended_at"], r["ending"], r["successor_of"], r["agent"],
                             r["legacy_title"], "open" if r["ended_at"] is None else "ended", "backfill", 1, "[]")
                            for r in rows])
            done.append(f"{role}: {len(rows)} tenure(s)")
        doc = migration.queue
        held = tx.execute("SELECT COUNT(*) FROM seats_items WHERE role='inbox'").fetchone()[0]
        if doc is not None and not held:
            empty = queue._load(lambda sql, args: tx.execute(sql, args).fetchall(), "inbox")
            queue._save(tx, "inbox", empty, doc)
            done.append(f"inbox queue: {len(doc['items'])} item(s), {len(doc['batches'])} batch(es), next 📥"
                        f"{doc['next_item']}, next B{doc['next_batch']:04d}")
        elif doc is not None:
            done.append(f"inbox queue: the store already holds {held} item(s): left as it is")
        for row in migration.duties:
            seen = tx.execute("SELECT 1 FROM seats_duties WHERE role=? AND duty=?", (row["role"], row["duty"])).fetchone()
            if seen:
                done.append(f"{row['role']}:{row['duty']}: already set: left as it is")
                continue
            clock.write(tx, row["role"], row["duty"], due_at=row["due_at"], last_done_at=row["last_done_at"],
                        state=row["state"])
            done.append(f"{row['role']}:{row['duty']}: due {row['due_at']}")
    return done
