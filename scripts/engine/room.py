"""Read-only, compact questions over the existing engine store and its established source readers.

Meta owns session and program facts, Seats owns address resolution, and conversation owns turn copies.
Room only selects and presents their answers; it never migrates or writes the store.
"""
from __future__ import annotations

import base64
from dataclasses import asdict
from functools import wraps
import json
import sqlite3
import time

import session_card
from .meta import Meta, NoSuchProgram, NoSuchSession, NoSuchSocket, calling_session, index, rules
from .meta.views import coverage_state, format_coverage
from .seats import Seats, ResolveStatus
from .seats.address import _page_key
from .store import Store, StoreError


def _query(method):
    """Keep argument, missing-target and unavailable-store failures in the same answer envelope."""
    @wraps(method)
    def read(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except (NoSuchSession, NoSuchProgram, NoSuchSocket) as error:
            return self._answer(error=("not_found", str(error)))
        except ValueError as error:
            return self._answer(error=("invalid_argument", str(error)))
        except (StoreError, sqlite3.Error, OSError) as error:
            return self._answer(data={"state": "unknown"}, coverage={"store": "silent"},
                                stale=[f"store: {error}"], error=("unknown_coverage", str(error)))
    return read


def _limit(value):
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError("limit must be a positive integer")
    return value


def _modes(fresh, index_only):
    if fresh and index_only:
        raise ValueError("fresh and index_only are mutually exclusive")


def _handle(value):
    handle = _page_key(value)
    if handle is None:
        raise ValueError("expected an AP handle or node UUID")
    return handle


def _sid(value):
    text = str(value or "").removeprefix("session:")
    if not text.startswith(("cc-", "ses_", "agy-")) or text in ("cc-", "ses_", "agy-"):
        raise ValueError("expected a prefixed session ID")
    return text


def _cursor(kind, value):
    return base64.urlsafe_b64encode(json.dumps([kind, value]).encode()).decode().rstrip("=")


def _uncursor(kind, value):
    if value is None:
        return None
    try:
        found, key = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        if found != kind:
            raise ValueError
        if kind.startswith(("program:", "socket:")) and not (
                isinstance(key, list) and len(key) == 2 and isinstance(key[0], (int, float))
                and not isinstance(key[0], bool) and isinstance(key[1], str)):
            raise ValueError
        return key
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("invalid cursor for this question") from None


def _session_data(view):
    return {"id": view.id, "backend": view.backend, "program": view.program, "socket": view.socket,
            "parent": view.parent, "kind": view.kind, "role": view.role, "lifetime_class": view.lifetime_class,
            "state": view.lifecycle_state or "unknown", "phase": view.phase,
            "state_at": view.state_at, "state_source": view.state_source,
            "closed_at": view.closed_at, "ended_at": view.ended_at, "end_reason": view.end_reason,
            "decider": view.decider, "created": view.started, "recency": view.recency, "title": view.title,
            "problems": list(view.problems)}


# @beacon[
#   id=engine-room@Room,
#   slice_labels=opc-room-api,opc-engine,
#   kind=ast,
#   comment=Read-only facade over Meta views and index queries, Seats resolution, and the sole conversation copy reader. Program member pages preserve Meta's cold and History snapshots; concrete state filters exclude unread cards and feeds while scanning to fill pages. Me supports fresh reads, sessions is strictly indexed, entity pages default to 20 and event tails to 100 without explicit limit ceilings.,
# ]
class Room:
    """One answer shape for existing facts, with no writer, migration or resident machinery."""

    def __init__(self, store: Store, *, meta: Meta | None = None, seats: Seats | None = None, clock=time.time):
        self.store, self.clock = store, clock
        self.seats = seats if seats is not None else Seats(store)
        self.meta = meta if meta is not None else Meta(store, clock=clock)

    @classmethod
    def open(cls, path=None) -> Room:
        """Open the existing store strictly through Store.reader, without schema admission."""
        return cls(Store.reader(path))

    @classmethod
    def over(cls, store, *, meta=None, seats=None, clock=time.time) -> Room:
        """Reuse the caller's store and optional readers; Room itself still performs no writes."""
        return cls(store, meta=meta, seats=seats, clock=clock)

    def _answer(self, *, data=None, items=None, coverage=None, stale=(), more=False, cursor=None, error=None):
        raw = self.meta._coverage() if coverage is None else coverage
        cov, reasons = {"store": "ok"}, list(stale)
        for source, entry in raw.items():
            state = coverage_state(entry) if isinstance(entry, dict) else str(entry)
            cov[source] = state or "unknown"
            if state in ("silent", "stale", "not_indexed", "not_offered", "unknown", "unnoted") or (
                    isinstance(entry, dict) and entry.get("incomplete")):
                reasons.append(f"{source}: {format_coverage(entry)}")
        code, message = error if error else (None, None)
        return {"ok": code in (None, "unknown_coverage"), "as_of": float(self.clock()), "coverage": cov,
                "stale": list(dict.fromkeys(reasons)), "data": data, "items": items, "has_more": bool(more),
                "next_cursor": cursor, "error": {"code": code, "message": message} if code else None}

    def _standing(self, *, role=None, session=None):
        """The explicitly permitted standing-tenure read, including stores with no standing schema."""
        if not self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_tenures'"):
            return []
        where, args = [], []
        if role is not None:
            where.append("role=?")
            args.append(role)
        if session is not None:
            where.append("session=?")
            args.append(session)
        return [dict(r) for r in self.store.read(
            "SELECT * FROM seats_tenures" + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY number DESC", args)]

    @_query
    def me(self, *, env=None, fresh: bool = False, index_only: bool | None = None) -> dict:
        """Read the caller from the index by default, or from its source when fresh is explicitly requested."""
        index_only = not fresh if index_only is None else index_only
        _modes(fresh, index_only)
        sid = (calling_session() if env is None else
               next((env.get(k) for k in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID",
                                          "OPENCODE_SESSION_ID") if env.get(k)), None))
        if not sid:
            return self._answer(error=("not_found", "this process names no calling session"))
        answer = self.session(sid, fresh=fresh, index_only=index_only)
        if answer["data"] is None:
            return answer
        s = answer["data"]
        held = next((r for r in self._standing(session=sid) if r["ended_at"] is None), None)
        address = (f"role:{held['role']}" if held else f"socket:{s['socket']}" if s["socket"] else
                   f"program:{s['program']}" if s["role"] == "conductor" and s["program"] else f"session:{sid}")
        answer["data"] = {"session": sid, "backend": s["backend"], "address": address,
                          **{k: s[k] for k in ("program", "socket", "lifetime_class", "state", "phase")},
                          "role": held["role"] if held else s["role"]}
        return answer

    @_query
    def resolve(self, address: str, *, fresh: bool = False, index_only: bool = False,
                fallback_program: str | None = None) -> dict:
        _modes(fresh, index_only)
        if not str(address or "").strip():
            raise ValueError("address must not be empty")
        text = str(address).strip().strip("`'\"")
        low = text.lower()
        if low not in ("manager", *self.seats.roles.roles) and not low.startswith("role:"):
            if low.startswith("session:") or text.startswith(("cc-", "ses_", "agy-")):
                _sid(text)
            else:
                _handle(text.split(":", 1)[1] if low.startswith(("program:", "conductor:", "socket:")) else text)
        resolved = self.seats.resolve(address, meta=self.meta, fresh=fresh, index_only=index_only,
                                      fallback_program=fallback_program)
        coverage = self.meta._coverage()
        state, phase = resolved.holder_state, resolved.holder_phase
        # A standing tenure names its holder independently of the runtime's liveness.
        if resolved.kind == "role" and resolved.session:
            view = self.meta.session(resolved.session, fresh=fresh, index_only=index_only)
            coverage = view.coverage
            state, phase = view.lifecycle_state, view.phase
        elif fresh and resolved.session:
            # The resolver's selected evidence was read now; do not relabel it using an old silent cursor.
            coverage = {**coverage, rules.backend_of(resolved.session): {"state": "ok", "fresh": True}}
        data = {"address": address, "canonical": resolved.canonical, "kind": resolved.kind,
                "status": resolved.status.value, "session": resolved.session, "state": state or "unknown",
                "phase": phase or "unknown", "role": resolved.role, "program": resolved.program,
                "socket": resolved.socket, "redirect": resolved.redirect, "reason": resolved.reason,
                "state_at": resolved.holder_state_at, "state_source": resolved.holder_state_source,
                "end_reason": resolved.end_reason}
        if resolved.holder:
            data.update(number=resolved.holder.number, backend=resolved.holder.backend,
                        page=resolved.holder.page, since=resolved.holder.started_at)
        if resolved.status == ResolveStatus.UNKNOWN or (
                resolved.kind == "role" and resolved.session and state is None):
            return self._answer(data=data, coverage=coverage, stale=[resolved.reason or "holder lifecycle is unknown"],
                                error=("unknown_coverage", resolved.reason or "holder lifecycle is unknown"))
        if resolved.status in (ResolveStatus.NO_ROW, ResolveStatus.UNHELD):
            return self._answer(data=data, coverage=coverage, error=("not_found", resolved.reason))
        return self._answer(data=data, coverage=coverage)

    @_query
    def program(self, handle: str, *, sessions: bool = False, state: str | None = None, limit: int = 20,
                cursor: str | None = None, fresh: bool = False, index_only: bool = False,
                include_history: bool = False) -> dict:
        _modes(fresh, index_only)
        _limit(limit)
        p = _handle(handle)
        view = self.meta.program(p, fresh=fresh, index_only=index_only, sessions=sessions)
        reading = rules.acting_conductor(view)
        latest = max((t for t in view.tenures if t.get("session")),
                     key=lambda t: int(t.get("number") or 0), default={})
        current = reading.tenure or latest
        holder = {"session": reading.tenure.get("session") if reading.tenure else None,
                  "number": current.get("number"), "backend": rules.backend_of(current.get("session") or ""),
                  "state": current.get("lifecycle_state") or "unknown", "phase": current.get("phase") or "unknown",
                  "state_at": current.get("state_at"), "state_source": current.get("state_source"),
                  "status": reading.status.value, "why": reading.why, "end_reason": current.get("end_reason"),
                  "since": current.get("since"), "page": current.get("page")}
        data = {"program": p, "name": view.name, "kind": view.kind, "status": view.status,
                "paused": bool((view.pause or {}).get("in_force")), "holder": holder,
                "open_legs": [asdict(leg) for leg in view.running],
                "counts": {"sessions": len(view.members), "tenures": len(view.tenures), "open_legs": len(view.running)}}
        items, more, next_cursor, session_stale = None, False, None, []
        if sessions:
            if fresh or include_history or (
                    not index_only and coverage_state(view.coverage.get("index")) == "not_indexed"):
                # Meta already read these rows, including cold members and History-pruned workers.
                rows = []
                for s in view.session_views:
                    if fresh and s.end_reason != "trimmed":
                        # A linked indexed member may not be in a backend's program selection. Preserve the
                        # explicit fresh read for it, but never ask a live backend to rediscover a History prune.
                        try:
                            s = self.meta.session(s.id, fresh=True)
                        except NoSuchSession:
                            s = self.meta.session(s.id, index_only=True)
                    r = {**_session_data(s), "program": p}
                    if r["state"] == "unknown":
                        session_stale.append(f"{s.id}: session lifecycle is unknown")
                    rows.append(r)
                rows.sort(key=lambda r: (r.get("recency") or r.get("created") or 0, r["id"]), reverse=True)
                if state is not None:
                    rows = [r for r in rows if r["state"] == state]
                key = _uncursor(f"program:{p}", cursor)
                if key is not None:
                    rows = [r for r in rows if [r.get("recency") or r.get("created") or 0, r["id"]] < key]
                more, items = len(rows) > limit, rows[:limit]
                if more:
                    r = items[-1]
                    next_cursor = _cursor(f"program:{p}", [r.get("recency") or r.get("created") or 0, r["id"]])
            else:
                page = self.sessions(program=p, state=state, limit=limit, cursor=cursor)
                if not page["ok"]:
                    return page
                items, more, next_cursor = page["items"], page["has_more"], page["next_cursor"]
        unknown = reading.status.value == "unknown"
        return self._answer(data=data, items=items, coverage=view.coverage, more=more, cursor=next_cursor,
                            stale=[*session_stale, *([reading.why] if unknown else [])],
                            error=("unknown_coverage", reading.why) if unknown else None)

    @_query
    def holder(self, target: str, *, fresh: bool = False, index_only: bool = False) -> dict:
        # A qualified program holder needs only one program read, not resolution followed by a second fresh walk.
        if str(target).lower().startswith(("program:", "conductor:")):
            p = _handle(str(target).split(":", 1)[1])
            answer = self.program(p, fresh=fresh, index_only=index_only)
            if answer["data"] is not None:
                d = answer["data"]["holder"]
                answer["data"] = {"target": target, "canonical": f"program:{p}",
                                  **{k: d.get(k) for k in ("status", "session", "number", "backend", "state",
                                                          "phase", "page", "since")},
                                  "reason": d["why"]}
            return answer
        answer = self.resolve(target, fresh=fresh, index_only=index_only)
        if answer["data"] is None:
            return answer
        d = answer["data"]
        if d["kind"] == "program":
            page = self.program(d["program"], fresh=fresh, index_only=index_only)
            if page["data"] is not None:
                h = page["data"]["holder"]
                answer = page
                d = {**d, **h}
        answer["data"] = {"target": target, **{k: d.get(k) for k in (
            "canonical", "status", "session", "number", "backend", "state", "phase", "page", "since", "reason")}}
        answer["data"]["backend"] = d.get("backend") or (
            rules.backend_of(d["session"]) if d.get("session") else None)
        answer["data"]["reason"] = d.get("reason") or d.get("why") or ""
        return answer

    @_query
    def tenures(self, scope: str, *, limit: int = 20, cursor: str | None = None,
                index_only: bool = False) -> dict:
        _limit(limit)
        role = str(scope).removeprefix("role:").lower()
        coverage = None
        if role == "manager":
            role = self.seats.resolve("manager", meta=self.meta, index_only=index_only).role
        if role in self.seats.roles.roles:
            rows = self._standing(role=role)
            views = self.meta.sessions([r["session"] for r in rows])
            rows = [{**r, "state": views[r["session"]].lifecycle_state or "unknown",
                     "phase": views[r["session"]].phase} for r in rows]
            key_kind = f"tenures:role:{role}"
        else:
            p = _handle(str(scope).removeprefix("program:").removeprefix("conductor:"))
            view = self.meta.program(p, index_only=index_only)
            coverage = view.coverage
            rows = [{**t, "registry_state": t.get("state"), "state": t.get("lifecycle_state") or "unknown",
                     "phase": t.get("phase") or "unknown", "backend": rules.backend_of(t.get("session") or "")}
                    for t in sorted(view.tenures, key=lambda t: int(t.get("number") or 0), reverse=True)]
            key_kind = f"tenures:{p}"
        key = _uncursor(key_kind, cursor)
        if key is not None:
            if not isinstance(key, int):
                raise ValueError("invalid tenure cursor")
            rows = [r for r in rows if int(r["number"]) < key]
        more, items = len(rows) > limit, rows[:limit]
        return self._answer(items=items, coverage=coverage, more=more,
                            cursor=_cursor(key_kind, items[-1]["number"]) if more else None)

    @_query
    def session(self, sid: str, *, fresh: bool = False, index_only: bool = False) -> dict:
        _modes(fresh, index_only)
        view = self.meta.session(_sid(sid), fresh=fresh, index_only=index_only)
        data = _session_data(view)
        unknown = data["state"] == "unknown"
        return self._answer(data=data, coverage=view.coverage,
                            stale=["session lifecycle or card is unknown"] if unknown else (),
                            error=("unknown_coverage", "session lifecycle is unknown") if unknown else None)

    @_query
    def sessions(self, *, running: bool = False, program: str | None = None, kind: str | None = None,
                 state: str | None = None, lifetime_class: str | None = None, backend: str | None = None,
                 limit: int = 20, cursor: str | None = None) -> dict:
        """Page the index only, scanning past unknown evidence before filling a concrete state query."""
        _limit(limit)
        if state is not None and state not in (*rules.SESSION_STATES, "unknown"):
            raise ValueError("state must be starting, open, closed, ended or unknown")
        if backend is not None and backend not in ("claude", "opencode", "antigravity"):
            raise ValueError("backend must be claude, opencode or antigravity")
        if lifetime_class is not None and lifetime_class not in (*session_card.LIFETIME_CLASSES, "unknown"):
            raise ValueError("invalid lifetime class")
        if program is not None:
            program = _handle(program)
        coverage = self.meta._listing(self.meta._coverage())
        rows, after = [], cursor
        # Running and concrete states exclude unknown evidence, even when a stored state was retained.
        while len(rows) <= limit:
            batch = index.sessions(self.store, program=program, state="open" if running else (
                None if state == "unknown" else state), kind=kind, lifetime_class=(
                None if lifetime_class == "unknown" else lifetime_class), backend=backend, limit=limit + 1, cursor=after)
            if not batch:
                break
            for row in batch:
                entry = coverage.get(row["backend"])
                unknown = coverage_state(entry) in ("silent", "not_offered") or rules.session_state(
                    (row.get("facts") or {}).get("card1"))[0] is None
                ph = "unknown" if unknown else session_card.phase((row.get("facts") or {}).get("card1"))
                if running and (unknown or ph not in ("starting", "running", "waiting", "recovering")
                                or state not in (None, "open")):
                    continue
                if state == "unknown" and not unknown:
                    continue
                if state in rules.SESSION_STATES and unknown:
                    continue
                if lifetime_class == "unknown" and row.get("lifetime_class") is not None:
                    continue
                rows.append(row)
                if len(rows) > limit:
                    break
            if len(rows) > limit or len(batch) < limit + 1:
                break
            after = index.session_cursor(batch[-1])
        more = len(rows) > limit
        selected = rows[:limit]
        views = self.meta.sessions([r["id"] for r in selected])
        items = [_session_data(views[r["id"]]) for r in selected]
        return self._answer(items=items, coverage=coverage, more=more,
                            cursor=index.session_cursor(selected[-1]) if more else None)

    @_query
    def socket(self, handle: str, *, limit: int = 20, cursor: str | None = None,
               fresh: bool = False, index_only: bool = False) -> dict:
        _modes(fresh, index_only)
        _limit(limit)
        view = self.meta.socket(_handle(handle), fresh=fresh, index_only=index_only)
        kind = f"socket:{view.handle}"
        key = _uncursor(kind, cursor)
        rows = sorted(view.sessions, key=lambda s: (s.started or 0, s.id), reverse=True)
        if key is not None:
            rows = [s for s in rows if [s.started or 0, s.id] < key]
        more, selected = len(rows) > limit, rows[:limit]
        items = [{"id": s.id, "backend": s.backend, "kind": s.kind, "created": s.started,
                  "state": s.lifecycle_state or "unknown", "phase": s.phase, "lifetime_class": s.lifetime_class,
                  "state_at": s.state_at, "state_source": s.state_source, "end_reason": s.end_reason} for s in selected]
        return self._answer(data={"socket": view.handle, "program": view.program, "leg": view.leg,
                                  "line": view.line, "status": str(view.status).lower(), "sessions": items},
                            items=items, coverage=view.coverage, more=more,
                            cursor=_cursor(kind, [selected[-1].started or 0, selected[-1].id]) if more else None)

    @_query
    def turns(self, sid: str, *, last: int = 20, around: str | None = None, grep: str | None = None,
              body: bool = False, include_tool_bodies: bool = False, tool_name_filter: str | None = None,
              original: bool = False, limit: int = 20, cursor: str | None = None) -> dict:
        from oc_claude_view import CopyUnavailable, conversation
        from oc_client import msg_text, msg_created, msg_type
        sid = _sid(sid)
        _limit(limit)
        _limit(last)
        key = _uncursor(f"turns:{sid}", cursor)
        try:
            copy = conversation(sid, original=original, include_tool_bodies=include_tool_bodies,
                                tool_name_filter=tool_name_filter)
        except CopyUnavailable as error:
            coverage = self.meta._coverage()
            silent = coverage_state(coverage.get(rules.backend_of(sid))) in ("silent", "not_offered")
            return self._answer(data={"session": sid, "backend_unreachable": silent},
                                coverage=coverage, stale=[str(error)], error=("copy_unavailable", str(error)))
        messages = copy["messages"]
        rows = [(n, m, msg_text(m)) for n, m in enumerate(messages)]
        if grep is not None:
            rows = [r for r in rows if grep.casefold() in r[2].casefold()]
        count = limit if last == 20 else min(last, limit)
        end = len(rows)
        if around is not None and key is None:
            at = next((i for i, (n, m, _) in enumerate(rows)
                       if str(m.get("id") or f"#{n + 1}") == around.removeprefix(f"turn:{sid}@")), None)
            if at is None:
                return self._answer(error=("not_found", "no message at that turn address"))
            end = min(len(rows), at + (count + 1) // 2)
        if key is not None:
            if not isinstance(key, int) or key < 0:
                raise ValueError("invalid turn cursor")
            end = min(key, len(rows))
        start = max(0, end - count)
        items = []
        for n, message, text in rows[start:end]:
            mid = str(message.get("id") or f"#{n + 1}")
            tools = [p for p in message.get("content") or () if p.get("type") == "tool"]
            item = {"address": f"turn:{sid}@{mid}", "message_id": mid, "role": msg_type(message),
                    "ts": msg_created(message) / 1000, "preview": " ".join(text.split())[:160],
                    "tool_count": len(tools), "usage": message.get("usage") or message.get("tokens")}
            if body:
                item.update(text=text, tools=tools)
            items.append(item)
        coverage = {**self.meta._coverage(), "conversation": {"state": "ok"}}
        return self._answer(data={"session": sid, **{k: copy.get(k) for k in ("copy", "label", "notes")}},
                            items=items, coverage=coverage, stale=copy.get("notes") or (), more=start > 0,
                            cursor=_cursor(f"turns:{sid}", start) if start > 0 else None)

    @_query
    def changes(self, *, since: int = 0, limit: int = 100, kinds: tuple[str, ...] | None = None) -> dict:
        _limit(limit)
        if not isinstance(since, int) or isinstance(since, bool) or since < 0:
            raise ValueError("since must be a non-negative event ID")
        bounds = self.store.read("SELECT MIN(id) AS floor, MAX(id) AS head FROM engine_events")[0]
        where, args = ["id > ?"], [since]
        if kinds is not None:
            if not all(isinstance(k, str) for k in kinds):
                raise ValueError("event kinds must be strings")
            where.append("kind IN (" + ",".join("?" for _ in kinds) + ")" if kinds else "0")
            args.extend(kinds)
        rows = self.store.read("SELECT id, at, kind, module, program, session, subject FROM engine_events WHERE "
                               + " AND ".join(where) + " ORDER BY id LIMIT ?", (*args, limit + 1))
        more, items = len(rows) > limit, [dict(r) for r in rows[:limit]]
        head, floor = int(bounds["head"] or 0), bounds["floor"]
        return self._answer(data={"since": since, "head": head,
                                  "reset": bool(since > 0 and floor is not None and since < floor - 1)},
                            items=items, coverage={"store": "ok"}, more=more,
                            cursor=str(items[-1]["id"] if more else head))
