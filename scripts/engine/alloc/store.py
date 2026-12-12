"""Whole-row allocator codecs, versioned writes and the one-time legacy cutover.

Steady-state reads never initialize a schema or inspect a Workflowy note or state file.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import time
from contextlib import contextmanager

from ..store import Store, StoreError
from .schema import ensure

UNSET = object()
STATES = frozenset(("active", "paused", "stopped", "halted"))
SOURCES = frozenset(("allocator_loop", "allocator_seat", "manager", "dan", "seed"))
FAMILIES = frozenset(("claude", "chatgpt", "grok", "kimi", "glm", "go", "ollama", "cmdcode",
                      "opendesign", "neon", "openrouter"))
JSON_FIELDS = frozenset(("closed_families", "role_seats", "extra_seats", "hard_accounts",
                         "closed_routes", "watch_accounts"))


class ConflictError(StoreError):
    """The caller's observed version is stale; no update or event was committed."""


class CoverageError(StoreError):
    """Allocator storage or an encoded row cannot be read as the contracted authority."""


def canonical_program(program):
    text = str(program or "").strip().removeprefix("program:")
    match = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]|([A-Za-z0-9]+)", text, re.I)
    if not match:
        raise ValueError("expected a program AP handle")
    return f"[ap:{(match[1] or match[2]).upper()}]"


def _scope(value):
    return "*" if value == "*" else "program:" + canonical_program(value)


def _number(value, name):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _strings(value, name, *, allowed=None):
    if not isinstance(value, (list, tuple, set, frozenset)) or any(
            not isinstance(v, str) or not v.strip() for v in value):
        raise ValueError(f"{name} must be a list of nonempty strings")
    out = sorted(set(value))
    if allowed is not None and set(out) - allowed:
        raise ValueError(f"{name} has unknown values: {', '.join(sorted(set(out) - allowed))}")
    return out


def _seats(value):
    if not isinstance(value, dict) or any(
            not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
            for k, v in value.items()):
        raise ValueError("role_seats must map role names to seat names")
    return {" ".join(k.lower().split()): v for k, v in value.items()}


def _routes(value):
    if not isinstance(value, dict) or any(not isinstance(k, str) or not k.strip() for k in value):
        raise ValueError("closed_routes must be an account mapping")
    # Reasons are bounded atomic JSON supplied by the look owner, not SQL selection fields.
    json.dumps(value, allow_nan=False)
    return value


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _decode(row):
    if row is None:
        return None
    out = dict(row)
    try:
        for key in JSON_FIELDS & out.keys():
            out[key] = json.loads(out[key])
        if "program" in out:
            canonical_program(out["program"])
            if out["state"] not in STATES or out["source"] not in SOURCES:
                raise ValueError("unknown policy enum")
            _strings(out["closed_families"], "closed_families", allowed=FAMILIES)
            _seats(out["role_seats"])
            _strings(out["extra_seats"], "extra_seats")
        else:
            _scope(out["scope"])
            _strings(out["hard_accounts"], "hard_accounts")
            _strings(out["watch_accounts"], "watch_accounts")
            _routes(out["closed_routes"])
    except (ValueError, TypeError, KeyError) as error:
        raise CoverageError(f"invalid allocator row: {error}") from error
    return out


def present(store):
    return store.table_exists("alloc_program_policy") and store.table_exists("alloc_look_state")


def read_policy(store, program):
    """Read an existing whole policy row without initializing storage."""
    if not present(store):
        return None
    rows = store.read("SELECT * FROM alloc_program_policy WHERE program=?", (canonical_program(program),))
    return _decode(rows[0]) if rows else None


def read_look(store, program):
    """Read the global and optional program look, with no schema admission."""
    if not present(store):
        return None, None
    scopes = ("*", "program:" + canonical_program(program)) if program else ("*",)
    decoded = [_decode(r) for r in store.read(
        f"SELECT * FROM alloc_look_state WHERE scope IN ({','.join('?' for _ in scopes)})", scopes)]
    found = {row["scope"]: row for row in decoded}
    return found.get("*"), found.get(scopes[1]) if len(scopes) > 1 else None


def preview_policy(store, program, *, state=UNSET, closed_families=UNSET, add_closed=(), remove_closed=(),
                   role_seats=UNSET, set_seats=None, extra_seats=UNSET, add_extra=(), lines_cap=UNSET,
                   line_summary=UNSET, source, updated_by, expect_version=None, now=None):
    """Validate one policy change and compute the row a write would store, with ZERO writes (the ``--dry-run`` path).

    The ONE merge rule, shared with the writer: the exact validation, the ``expect_version`` ``ConflictError`` and the
    merged next row (``version + 1``) over the admitted store. It opens no transaction and runs no schema ``ensure``, so
    a read-only ``Store.reader()`` answers a preview. → (the stored row before, ``None`` for a program with no policy;
    the row a write would store).
    """
    program = canonical_program(program)
    if source not in SOURCES:
        raise ValueError(f"unknown policy source: {source}")
    if not isinstance(updated_by, str) or not updated_by.strip():
        raise ValueError("updated_by must name the writer")
    at = _number(time.time() if now is None else now, "now")
    added = _strings(add_closed, "add_closed", allowed=FAMILIES)
    removed = _strings(remove_closed, "remove_closed", allowed=FAMILIES)
    old = read_policy(store, program)
    version = old["version"] if old else 0
    if expect_version is not None and expect_version != version:
        raise ConflictError(f"{program}: expected version {expect_version}, found {version}")
    row = dict(old or {"program": program, "state": "active", "closed_families": [], "role_seats": {},
                       "extra_seats": [], "lines_cap": None, "line_summary": None})
    for key, value in (("state", state), ("closed_families", closed_families), ("role_seats", role_seats),
                       ("extra_seats", extra_seats), ("lines_cap", lines_cap), ("line_summary", line_summary)):
        if value is not UNSET:
            row[key] = value
    if row["state"] not in STATES:
        raise ValueError(f"unknown policy state: {row['state']}")
    row["closed_families"] = sorted((set(_strings(row["closed_families"], "closed_families",
                                                 allowed=FAMILIES)) | set(added)) - set(removed))
    row["role_seats"] = _seats({**_seats(row["role_seats"]), **_seats(set_seats or {})})
    row["extra_seats"] = sorted(set(_strings(row["extra_seats"], "extra_seats"))
                                | set(_strings(add_extra, "add_extra")))
    cap = row["lines_cap"]
    if cap is not None and (not isinstance(cap, int) or isinstance(cap, bool) or cap < 0):
        raise ValueError("lines_cap must be a nonnegative integer or null")
    if row["line_summary"] is not None and not isinstance(row["line_summary"], str):
        raise ValueError("line_summary must be text or null")
    row.update(source=source, updated_by=updated_by, updated_at=at, version=version + 1)
    return old, row


# @beacon[
#   id=engine-alloc@Allocator,
#   slice_labels=opc-allocator,opc-mail,opc-engine,
#   kind=ast,
#   comment=Own allocator policy and look writes with codecs, version CAS and event receipts, plus the Allocator-owned policy and message outbox (set_policy_and_notify) in one literal ("alloc", "msg") transaction. File and memory factories keep engine storage opening inside this package, separate from callers' operational SQLite journals. Readers never initialize schema or scrape legacy records.,
# ]
class Allocator:
    """The sole writer of allocator policy and observed look closures."""

    def __init__(self, store, *, mail=None):
        self.store = store
        self.mail = mail
        ensure(store)

    @classmethod
    @contextmanager
    def open(cls, path=None):
        """Own one file writer's lifetime without exposing an engine file opener to a caller's journal code."""
        with Store.open(path) as store:
            yield cls(store)

    @classmethod
    def memory(cls):
        """The same writer over the Store's in-memory adapter, for isolated tests."""
        return cls(Store.memory())

    def set_policy(self, program, *, state=UNSET, closed_families=UNSET, add_closed=(), remove_closed=(),
                   role_seats=UNSET, set_seats=None, extra_seats=UNSET, add_extra=(), lines_cap=UNSET,
                   line_summary=UNSET, source, updated_by, expect_version=None, now=None):
        """Write one policy change in its own ``alloc`` transaction; → the stored row."""
        with self.store.write("alloc") as tx:
            return self._apply_policy_in_tx(
                tx, program, state=state, closed_families=closed_families, add_closed=add_closed,
                remove_closed=remove_closed, role_seats=role_seats, set_seats=set_seats,
                extra_seats=extra_seats, add_extra=add_extra, lines_cap=lines_cap,
                line_summary=line_summary, source=source, updated_by=updated_by,
                expect_version=expect_version, now=now)

    def _apply_policy_in_tx(self, tx, program, *, state=UNSET, closed_families=UNSET, add_closed=(),
                            remove_closed=(), role_seats=UNSET, set_seats=None, extra_seats=UNSET,
                            add_extra=(), lines_cap=UNSET, line_summary=UNSET, source, updated_by,
                            expect_version=None, now=None):
        """Apply one validated policy change on the caller's open transaction and journal its event."""
        old, row = preview_policy(
            self.store, program, state=state, closed_families=closed_families, add_closed=add_closed,
            remove_closed=remove_closed, role_seats=role_seats, set_seats=set_seats, extra_seats=extra_seats,
            add_extra=add_extra, lines_cap=lines_cap, line_summary=line_summary, source=source,
            updated_by=updated_by, expect_version=expect_version, now=now)
        program, at = row["program"], row["updated_at"]
        keys = tuple(row)
        values = tuple(_dump(row[k]) if k in JSON_FIELDS else row[k] for k in keys)
        if old:
            changed = tx.execute("UPDATE alloc_program_policy SET "
                + ",".join(f"{k}=?" for k in keys if k != "program")
                + " WHERE program=? AND version=?",
                tuple(v for k, v in zip(keys, values) if k != "program") + (program, old["version"])).rowcount
            if changed != 1:
                raise ConflictError(f"{program}: policy changed before update")
        else:
            tx.execute(f"INSERT INTO alloc_program_policy ({','.join(keys)}) "
                       f"VALUES ({','.join('?' for _ in keys)})", values)
        tx.event("alloc.policy_changed", at=at, program=program, subject=program, before=old, policy=row,
                 module="alloc")
        return row

    # @beacon[
    #   id=engine-alloc@Allocator.set_policy_and_notify,
    #   slice_labels=opc-allocator,opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Commit one allocator policy change and its program message in ONE literal ("alloc", "msg") outbox transaction behind Mail.require_live: the policy row and Mail.send(tx=tx) land together and any failure rolls both tables back.,
    # ]
    def set_policy_and_notify(self, program, *, message_body: str, message_key: str,
                              kind: str = "steer", when: str = "now",
                              sender: str = "role:allocator", sender_actor: str = "allocator",
                              sender_class: str = "standing_role", author_kind: str = "agent_steer",
                              authority: str = "system", policy_kinds=(),
                              mail=None,
                              state=UNSET, closed_families=UNSET, add_closed=(), remove_closed=(),
                              role_seats=UNSET, set_seats=None, extra_seats=UNSET, add_extra=(),
                              lines_cap=UNSET, line_summary=UNSET,
                              source, updated_by, expect_version=None, now=None) -> tuple[dict, dict]:
        """Write one policy change and enqueue its program message atomically; → (policy row, message row)."""
        mail_obj = mail if mail is not None else self.mail
        if mail_obj is None:
            from ..msg import Mail
            from ..seats import Seats
            Mail.ensure(self.store)
            mail_obj = Mail(self.store, Seats(self.store))
        mail_obj.require_live()
        prog = canonical_program(program)
        with self.store.write(("alloc", "msg")) as tx:
            policy = self._apply_policy_in_tx(
                tx, prog, state=state, closed_families=closed_families, add_closed=add_closed,
                remove_closed=remove_closed, role_seats=role_seats, set_seats=set_seats,
                extra_seats=extra_seats, add_extra=add_extra, lines_cap=lines_cap,
                line_summary=line_summary, source=source, updated_by=updated_by,
                expect_version=expect_version, now=now)
            message = mail_obj.send(
                key=message_key, kind=kind, when=when, sender=sender, recipient=f"program:{prog}",
                program=prog, body=message_body, authority=authority, sender_actor=sender_actor,
                sender_class=sender_class, author_kind=author_kind, policy_kinds=policy_kinds,
                wake_landed=False, tx=tx)
            return policy, message

    def record_look(self, scope, *, hard_accounts, closed_routes, watch_accounts, look_at, expect_version=None):
        scope = _scope(scope)
        fields = {"hard_accounts": _strings(hard_accounts, "hard_accounts"),
                  "closed_routes": _routes(closed_routes),
                  "watch_accounts": _strings(watch_accounts, "watch_accounts"),
                  "look_at": _number(look_at, "look_at")}
        with self.store.write("alloc") as tx:
            rows = self.store.read("SELECT * FROM alloc_look_state WHERE scope=?", (scope,))
            old = _decode(rows[0]) if rows else None
            version = old["version"] if old else 0
            if expect_version is not None and expect_version != version:
                raise ConflictError(f"{scope}: expected version {expect_version}, found {version}")
            row = {"scope": scope, **fields, "version": version + 1}
            tx.execute("INSERT INTO alloc_look_state "
                       "(scope,hard_accounts,closed_routes,watch_accounts,look_at,version) VALUES (?,?,?,?,?,?) "
                       "ON CONFLICT(scope) DO UPDATE SET hard_accounts=excluded.hard_accounts, "
                       "closed_routes=excluded.closed_routes, watch_accounts=excluded.watch_accounts, "
                       "look_at=excluded.look_at, version=excluded.version",
                       (scope, _dump(fields["hard_accounts"]), _dump(fields["closed_routes"]),
                        _dump(fields["watch_accounts"]), fields["look_at"], version + 1))
            tx.event("alloc.look_recorded", at=fields["look_at"], subject=scope,
                     program=scope.removeprefix("program:") if scope != "*" else None, look=row)
        return row


def _legacy_block(note, key):
    """Strict cutover-only parser; malformed active YAML is an error, not an empty policy."""
    import yaml
    blocks = re.findall(r"```ya?ml[^\n]*\n(.*?)```", str(note or ""), re.S | re.I)
    found = []
    for text in blocks:
        if not re.search(rf"(?m)^{re.escape(key)}\s*:", text):
            continue
        body = yaml.safe_load(text)
        value = body.get(key) if isinstance(body, dict) else None
        if not isinstance(value, dict):
            raise ValueError(f"{key} is not a mapping")
        found.append(value)
    return found[-1] if found else None


def _legacy_policy(entry):
    from oc_seat_posture import family_words
    _legacy_block(entry.get("note"), "program_interface")  # Validate active root structure even when no pointer is used.
    policy = _legacy_block(entry.get("note"), "policy") or {}
    quick = entry.get("quick_state") or _legacy_block(entry.get("note"), "quick_state")
    conductor = entry.get("conductor_state") or _legacy_block(
        entry.get("state_note") or entry.get("conductor_note"), "conductor_state")
    block = (conductor or {}).get("allocator") or (quick or {}).get("allocator") or entry.get("allocator") or {}
    if not isinstance(block, dict):
        raise ValueError("legacy allocator is not a mapping")
    summary = block.get("last_line") or block.get("line_summary")
    closed = block.get("closed")
    if closed is None:
        hit = re.search(r"(?:^|·)\s*closed:\s*([^·]*)", str(summary or "").split(" · why: ", 1)[0])
        closed = hit[1] if hit else []
    seats = block.get("seats")
    if seats is None:
        seats = {}
    extra = block.get("extra_seats")
    if extra is None:
        extra = []
    if not isinstance(seats, dict):
        raise ValueError("legacy seats is not a mapping")
    if not isinstance(extra, (list, tuple)):
        raise ValueError("legacy extra_seats is not a list")
    if not seats and summary:
        hit = re.search(r"(?:^|·)\s*seats:\s*([^·]*)", str(summary).split(" · why: ", 1)[0])
        for piece in hit[1].split(";") if hit else ():
            match = re.fullmatch(r"\s*(.+?)\s+([A-Za-z0-9]+(?:-[A-Za-z0-9]+)+)\s*", piece)
            if match:
                seats.update((r.strip(), match[2]) for r in match[1].split(","))
            else:
                extra = [*extra, *re.findall(r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b", piece)]
    state = block.get("state", "active")
    if state == "running":
        state = "active"
    cap = block.get("lines_cap", block.get("lines", policy.get("hold_lines", policy.get("max_lines"))))
    if cap is None and summary:
        hit = re.search(r"(?:^|·)\s*lines\s+(\d+)", str(summary))
        cap = int(hit[1]) if hit else None
    return {"state": state, "closed_families": sorted(family_words(closed)), "role_seats": seats,
            "extra_seats": extra, "lines_cap": cap, "line_summary": summary}


# @beacon[
#   id=engine-alloc@import_legacy,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=One-time idempotent policy and look import with a write-free dry run. Reject malformed active YAML loudly and never overwrite an existing SQLite policy or look; steady-state readers never call this cutover.,
# ]
def import_legacy(store, *, programs, state_json_path, dry_run=True):
    """Programs supply already-read legacy notes; only this explicit cutover reads the legacy look file."""
    report = {"dry_run": bool(dry_run), "policies": [], "looks": [], "skipped": [], "errors": []}
    policies, looks = [], []
    for entry in programs:
        if not isinstance(entry, dict):
            report["errors"].append("legacy program entry is not a mapping")
            continue
        if entry.get("status") == "sealed" or entry.get("active") is False:
            continue
        try:
            program = canonical_program(entry.get("program") or entry.get("handle"))
            if read_policy(store, program):
                report["skipped"].append(program)
                continue
            if entry.get("error"):
                raise ValueError(entry["error"])
            policy = _legacy_policy(entry)
            # Validate in memory through the same sole-writer codecs without touching this store.
            from ..store import Store
            with Store.memory() as probe:
                Allocator(probe).set_policy(program, **policy, source="seed", updated_by="import-legacy")
            policies.append((program, policy))
            report["policies"].append(program)
        except (ValueError, TypeError, StoreError) as error:
            report["errors"].append(f"{entry.get('program') or entry.get('handle')}: {error}")
        except Exception as error:  # YAML parser exceptions are explicit cutover errors.
            report["errors"].append(f"{entry.get('program') or entry.get('handle')}: {error}")
    try:
        path = Path(state_json_path) if state_json_path else None
        state = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
        global_rule = state.get("rule") or {}
        if global_rule or state.get("hard_accounts"):
            looks.append(("*", {"hard_accounts": state.get("hard_accounts") or global_rule.get("hard") or [],
                                "closed_routes": global_rule.get("closed_routes") or {},
                                "watch_accounts": global_rule.get("watch") or [],
                                "look_at": state.get("last_look_at") or state.get("at") or
                                           state.get("updated_at") or time.time()}))
        for program, entry in (state.get("programs") or {}).items():
            rule = entry.get("rule") or {}
            looks.append(("program:" + canonical_program(program),
                          {"hard_accounts": rule.get("hard") or [], "closed_routes": rule.get("closed_routes") or {},
                           "watch_accounts": rule.get("watch") or [],
                           "look_at": state.get("last_look_at") or state.get("at") or
                                      state.get("updated_at") or time.time()}))
        for scope, look in looks:
            if isinstance(look["look_at"], str):
                from datetime import datetime
                look["look_at"] = datetime.fromisoformat(look["look_at"].replace("Z", "+00:00")).timestamp()
            look["look_at"] = _number(look["look_at"], "legacy look_at")
            _strings(look["hard_accounts"], "hard_accounts")
            _strings(look["watch_accounts"], "watch_accounts")
            _routes(look["closed_routes"])
            report["looks"].append(scope)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        report["errors"].append(f"legacy look: {error}")
    if not dry_run and not report["errors"]:
        writer = Allocator(store)
        for program, policy in policies:
            try:
                writer.set_policy(program, **policy, source="seed", updated_by="import-legacy", expect_version=0)
            except ConflictError:
                report["skipped"].append(program)
        for scope, look in looks:
            try:
                writer.record_look(scope, **look, expect_version=0)
            except ConflictError:
                report["skipped"].append(scope)
    return report
