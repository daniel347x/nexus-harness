"""Read-only OpenCode extraction, shared ownership classification, usage-tap and billing-identity enrichment."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

import allocator_providers as provider_table
import oc_stamp
from oc_claude_usage import read_host
from engine.meta.rules import is_manager_agent, session_of
from oc_running import program_handle
import anchor_ids  # the one AP codec
# Canonical declared role-label lookup (rules.label_role, no title parsing); the ledger's reading this file writes
# (role) is the word Meta's derived role reading starts from (rules.role_reading, ruling [ap:72T3YU] item 3).
from engine.meta.rules import label_role as role_of_label
from engine.meta.rules import ViewEntries
from opencode_parts import has_parts
from usage_db_login import record_native_login_failure, record_sampled_login_success, record_unscoped_authorizations
from usage_db_store import (attribution_kind_of, attribution_source_of, decompose_session_id, fold_skip_counts,
                            program_unit_fields, resolve_session_role_fields, skip_folded, state_get, state_put,
                            unmatched_tap_count, upsert_call, upsert_session)

OC_DB = Path.home() / ".local/share/opencode/opencode.db"
# An assistant row's split parts (OpenCode 2.4.2's session_part), read in SQL like its inline content: the tools in
# ordinal order, and the first reasoning/tool/text part's start wrapped in an array (NULL: no such part). OpenCode
# reads the parts back ahead of any inline content (opencode_parts.with_parts); only a database with the table.
PART_COLUMNS = """,
        (SELECT json_group_array(json_object('name',json_extract(p.data,'$.name'),
                  'parallel',json_extract(p.data,'$.state.input.tool_uses')))
         FROM (SELECT data FROM session_part WHERE message_id=session_message.id AND type='tool'
               AND session_message.type='assistant' ORDER BY ordinal) p) AS part_tools,
        (SELECT json_array(json_extract(data,'$.time.created')) FROM session_part
         WHERE message_id=session_message.id AND type IN ('reasoning','tool','text')
         AND session_message.type='assistant' ORDER BY ordinal LIMIT 1) AS part_first"""
HOST_DB = Path.home() / ".local/state/opencode-companion/claude-headless/host.sqlite3"
TAP = Path.home() / ".local/state/opencode-companion/openai-usage-*.jsonl"
BILLING = Path.home() / ".local/state/opencode-companion/billing-identity"
NOT_PERSISTED = "Provider credential is not persisted on this source call"
TAP_DAY = re.compile(r"openai-usage-(\d{4}-\d{2}-\d{2})\.jsonl")


# @beacon[
#   id=usage-db-sources@tap_files,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=The shared newest-first inventory of UTC day tap files and the single transition file; an explicit file path remains exact.,
# ]
def tap_files(path=TAP):
    """The tap's day files and transition file, newest first; an exact path stays exact."""
    if path is None:
        return []
    path = Path(path)
    if path.is_dir():
        path = path / TAP.name
    if "*" not in path.name:
        return [path] if path.is_file() else []
    paths = set(path.parent.glob(path.name))
    legacy = path.parent / "openai-usage.jsonl"
    if legacy.is_file():
        paths.add(legacy)
    def order(p):
        match = TAP_DAY.fullmatch(p.name)
        day = match[1] if match else datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).date().isoformat()
        return day, p.stat().st_mtime_ns, p.name
    return sorted((p for p in paths if p.is_file()), key=order, reverse=True)


def _has_tap_state(db) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='tap_state' AND type='table'").fetchone() is not None


def _tap_cursor_get(db, path) -> dict:
    """One tap file's stored cursor: tap_state first, then the legacy state row a pre-v6 ledger kept."""
    key = "tap:" + str(path)
    old = state_get(db, key, {}) or {}
    if _has_tap_state(db):
        row = db.execute("SELECT offset, inode, since, schema_v FROM tap_state WHERE path=?",
                         (str(path),)).fetchone()
        if row is not None:
            old = {"offset": row[0] or 0, "inode": row[1], "since": row[2], "schema": row[3]}
    if not isinstance(old.get("since"), (int, float)):
        old.pop("since", None)
    return old


def _tap_cursor_put(db, path, *, offset, inode, since, schema=3):
    """Store one tap file's cursor in tap_state, mirroring the legacy state row a pre-v6 reader still reads."""
    if _has_tap_state(db):
        db.execute("INSERT INTO tap_state(path, offset, inode, since, schema_v, updated_at) VALUES (?,?,?,?,?,?) "
                   "ON CONFLICT(path) DO UPDATE SET offset=excluded.offset, inode=excluded.inode, "
                   "since=excluded.since, schema_v=excluded.schema_v, updated_at=excluded.updated_at",
                   (str(path), int(offset), int(inode), since, int(schema), time.time()))
    state_put(db, "tap:" + str(path), {"offset": offset, "inode": inode, "since": since, "schema": schema})


def _tap_cursor_delete(db, path):
    """Forget one retired tap file's cursor in both stores: its bytes are gone."""
    if _has_tap_state(db):
        db.execute("DELETE FROM tap_state WHERE path=?", (str(path),))
    db.execute("DELETE FROM state WHERE key=?", ("tap:" + str(path),))


# @beacon[
#   id=usage-db-sources@retire_tap_files,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=After committed ingest, removes day files at least seven UTC days old only when the stored tap_state offset is at EOF on the same inode and the file has not changed for 24 hours, then forgets that file's cursor in both stores.,
# ]
def retire_tap_files(db, path=TAP, *, now=None):
    """After the build commits: delete only drained day files at least seven UTC days old."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, timezone.utc).date()
    removed = []
    for file in tap_files(path):
        match = TAP_DAY.fullmatch(file.name)
        if not match:
            continue  # The single transition file has its explicit activation command.
        try:
            day = datetime.strptime(match[1], "%Y-%m-%d").date()
        except ValueError:
            continue
        if (today - day).days < 7:
            continue
        old = _tap_cursor_get(db, file)
        try:
            stat = file.stat()
            if (old.get("inode") == stat.st_ino and old.get("offset") == stat.st_size
                    and now - stat.st_mtime >= 86400):
                file.unlink()
                removed.append(str(file))
                _tap_cursor_delete(db, file)
        except FileNotFoundError:
            pass
    return removed


# @beacon[
#   id=usage-db-sources@retire_legacy_tap,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=The explicit activation command after old proxy writers drain: ingests the single tap to its end from its tap_state cursor, commits its offset and deletes only a fully drained file, forgetting its cursor; a partial tail or late append waits for another run.,
# ]
def retire_legacy_tap(db, path=TAP):
    """Manager activation act after old proxy writers drain: ingest, commit, then check and retire the single file."""
    file = Path(path).parent / "openai-usage.jsonl"
    receipt = ingest_tap(db, file, _tap_cursor_get(db, file).get("since", 0), time.time())
    db.commit()
    old = _tap_cursor_get(db, file)
    try:
        stat = file.stat()
    except FileNotFoundError:
        return {"retired": False, "path": str(file), "reason": "The single tap file is absent", "ingest": receipt}
    if old.get("inode") != stat.st_ino or old.get("offset") != stat.st_size:
        return {"retired": False, "path": str(file), "reason": "The single tap file is not fully ingested", "ingest": receipt}
    file.unlink()
    _tap_cursor_delete(db, file)
    db.commit()             # the activation act leaves no transaction open for its caller
    return {"retired": True, "path": str(file), "ingest": receipt}


def open_source(path):
    db = sqlite3.connect(Path(path).expanduser().resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def decoded(value, default=None):
    if value is None:
        return default
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return default


def model_parts(model):
    model = decoded(model, model)
    if isinstance(model, dict):
        return model.get("providerID"), model.get("id"), model.get("variant")
    ref, _, level = str(model or "").partition("#")
    provider, _, name = ref.partition("/")
    return provider or None, name or None, level or None


# Birth-stamped non-program accounting owners and registry-backed display helpers.
_GENERIC_OWNERS = frozenset({"program", "manager", "standing"})
_COMPAT_LANE_TITLES = {
    "managers": "Manager conversations",
    "forks": "Forks and forklifts",
    "boom": "Boom seats",
    "unattributed": "Unattributed",
}


def _program_owner_handle(value) -> str | None:
    """Return canonical '[ap:CORE]' if value is an AP program owner handle, else None (a UUID or a lane name is not)."""
    if not isinstance(value, str):
        return None
    handle = anchor_ids.try_parse_handle(value.strip())
    return handle.canonical if handle is not None and handle.kind == "ap" else None


def birth_lane_owner(value) -> str | None:
    """Return a normalized birth-stamped non-program accounting_owner, or None if absent, program, or generic."""
    if not isinstance(value, str):
        return None
    owner = value.strip()
    if not owner or owner in _GENERIC_OWNERS or _program_owner_handle(owner):
        return None
    if owner.startswith("standing:"):
        role_name = owner.split(":", 1)[1].strip()
        return f"standing:{role_name}" if role_name else None
    return owner


def normalize_lane_key(owner: str) -> str:
    """Map a birth-stamped accounting_owner (or 'lane:<owner>' root) to its short lane key."""
    text = str(owner or "").strip()
    if text.startswith("lane:"):
        text = text.removeprefix("lane:").strip()
    if text.startswith("standing:"):
        return text.split(":", 1)[1].strip()
    return text


def standing_roles() -> dict:
    """Held standing role declarations from config/standing_roles.toml (OC_STANDING_ROLES aware)."""
    try:
        from engine.seats import roles as standing_decl
        loaded = standing_decl.load()
        return {name: decl for name, decl in loaded.roles.items() if decl.how == "held"}
    except Exception:  # noqa: BLE001 — unreadable declarations file in an isolated unit test
        return {}


def standing_seat_role(role_name: str) -> str:
    """Ledger seat_role label for a held standing role (preserves 'inbox agent' and 'allocator')."""
    name = role_name.strip()
    return "inbox agent" if name == "inbox" else name


def standing_row_roles() -> dict[str, str]:
    """Map each held standing role's oc_stamp row code to its ledger seat_role."""
    roles = standing_roles()
    if not roles:
        return {"MGR_TOOL.allocator": "allocator", "MGR_TOOL.inbox": "inbox agent"}
    return {decl.row: standing_seat_role(name) for name, decl in roles.items() if decl.row}


def standing_row_lanes() -> dict[str, str]:
    """Map uppercase standing oc_stamp row code to its lane key (e.g. 'MGR_TOOL.INBOX' -> 'inbox')."""
    roles = standing_roles()
    if not roles:
        return {"MGR_TOOL.ALLOCATOR": "allocator", "MGR_TOOL.INBOX": "inbox"}
    return {decl.row.upper(): name for name, decl in roles.items() if decl.row}


def unique_default_row_lanes() -> dict[str, str]:
    """Pre-cutover fallback: map uppercase default_row -> accounting_owner from config/session_kinds.toml
    only when exactly one non-program accounting owner declares that row (shared rows like MGR_TOOL are excluded)."""
    by_row: dict[str, set[str]] = defaultdict(set)
    try:
        import session_kinds
        for sk in session_kinds.list_kinds():
            owner = birth_lane_owner(sk.accounting_owner)
            if sk.default_row and owner:
                by_row[sk.default_row.upper()].add(owner)
    except Exception:  # noqa: BLE001
        return {}
    return {row: next(iter(owners)) for row, owners in by_row.items() if len(owners) == 1}


def lane_display_name(owner: str) -> str:
    """Display title for a lane key or birth-stamped accounting_owner.

    Consults config/standing_roles.toml for held standing roles, keeps well-known compatibility
    labels, and formats any registered or historical birth-stamped owner cleanly without a closed allowlist.
    """
    raw = str(owner or "").strip()
    key = normalize_lane_key(raw)
    if not key:
        return _COMPAT_LANE_TITLES["unattributed"]
    if key in _COMPAT_LANE_TITLES:
        return _COMPAT_LANE_TITLES[key]
    roles = standing_roles()
    if key in roles and getattr(roles[key], "title", None):
        return f"{roles[key].title} agent"
    if not roles and key in ("inbox", "allocator"):
        return f"{key.capitalize()} agent"
    if raw.removeprefix("lane:").startswith("standing:"):
        words = [part.capitalize() for part in re.split(r"[_-]+", key) if part]
        return f"{' '.join(words)} agent" if words else "Standing agent"
    words = [part.capitalize() for part in re.split(r"[_-]+", key) if part]
    return " ".join(words) if words else key


def role(session, conductor=False, forked=False, forked_by=0, row=None):
    """One session's ledger role and the evidence for it, from typed metadata, launch stamp row and agent alone
    (never title words), first match wins.

    ``forked`` says the session is itself a fork (it has a fork parent);
    ``forked_by`` counts the non-quick sessions forked from it. A pre-pass is
    a seat other seats fork, so its own reading is ``pre-pass / base`` whatever
    role its dispatch named; a fork whose socket names no role is a
    ``pre-pass fork`` (a seat-base fork too), not an unknown. ``row`` is the
    launch stamp's codebook row: the allocator and the inbox agent
    (``MGR_TOOL.allocator`` / ``MGR_TOOL.inbox``) are ``allocator`` and
    ``inbox agent``, not ``quick worker``.
    """
    md = session.get("metadata") or {}
    if row is None and md.get("stamp_v") and isinstance(md.get("row"), str):
        row = md["row"]
    # A Conductor's fork of itself (oc_seat.sh fork --self) is the Conductor at work for one return: a slice of its
    # own beside "Conductor", ahead of the rules that would take it for a Conductor (an OpenCode fork keeps the
    # conductor agent) or a pre-pass fork (a Claude fork is kind fork).
    if md.get("fork_source") == "conductor" or md.get("kind") == "conductor_fork":
        return "Conductor fork", "Stored Conductor fork metadata"
    if conductor or md.get("kind") == "conductor" or (
            session.get("agent") == "conductor"
            and md.get("kind") not in ("seat", "helper", "warm", "fork", "seat_fork")):
        return "Conductor", "Shared view classification"
    if md.get("kind") == "helper":
        return "helper", "Stored helper metadata"
    if md.get("pre_pass") or md.get("kind") in ("base", "warm"):
        return "pre-pass / base", "Stored base metadata"
    # A Manager's fork or forklift has no seat role.
    if (md.get("forked_from") and md.get("quick")) or md.get("kind") == "manager_fork":
        return "fork / forklift", "Stored quick fork metadata"
    standing_rows = standing_row_roles()
    if row in standing_rows:
        return standing_rows[row], "Launch row"
    standing_role = md.get("standing_role")
    if not standing_role:
        stamped_owner = birth_lane_owner(md.get("accounting_owner"))
        if stamped_owner and stamped_owner.startswith("standing:"):
            standing_role = stamped_owner.split(":", 1)[1]
    if isinstance(standing_role, str) and standing_role.strip() and not md.get("agent_id"):
        return standing_seat_role(standing_role), "Birth-stamped standing role"
    raw = str(md.get("seat_role") or "")
    existing = role_of_label(raw)
    if existing:
        return {"CONDUCTOR": "Conductor", "RECON": "RECON"}.get(existing, existing.lower()), "Stored seat role metadata"
    own = re.sub(r"[\s_-]+", " ", raw).strip().casefold()
    alias = oc_stamp.resolve_seat_role_alias(own)
    if alias is not None:
        return alias, "Stored seat role metadata"
    ledger = oc_stamp.ledger_seat_role(row)
    if ledger is not None:
        return ledger, "Launch row"
    if is_manager_agent(session.get("agent"), md.get("kind")) and not md.get("quick"):
        return "Manager", "Stored Manager agent"
    owner_lane = birth_lane_owner(md.get("accounting_owner"))
    if owner_lane and owner_lane != "base" and not owner_lane.startswith("standing:") and not md.get("agent_id"):
        return owner_lane, "Birth-stamped accounting owner"
    if md.get("quick"):
        return "quick worker", "Stored quick metadata"
    if forked_by:
        return "pre-pass / base", f"Forked by {forked_by} seat(s); no own role"
    if forked or md.get("kind") in ("fork", "seat_fork") or md.get("seat_base"):
        return "pre-pass fork", "Fork of a pre-pass or seat base; its socket names no role"
    return "unknown", "No supported own role evidence"


# @beacon[
#   id=usage-db-sources@classify_sessions,
#   slice_labels=opc-basic,opc-data-map,opc-usage-store,
#   kind=ast,
#   comment=Classify OpenCode Claude and additive native telemetry sessions through Meta's one ownership and role ladder; honor birth-stamped accounting_owner (and helper/subagent parent-lane inheritance) for non-program lanes ('lane:<owner>') with display names from config/standing_roles.toml without re-attributing past rows on registry edits. Each row also carries its v6 identity (native_id and is_subagent from the id, never a LIKE pattern), seat role from the sole config/stamp_rows.json registry (launch-stamp rows, legacy aliases, the allocator's seat kind), work kind, attribution kind and source, launched_by and its program's unit kind and owner; already-ingested native subagents are read back by is_subagent.,
# ]
def classify_sessions(db, source, records, native_sessions=()):
    """Use one ownership and role classifier for existing sessions and normalized native telemetry."""
    from usage_db_turns import launch_stamp
    sessions = []
    forks = {}
    stamps, warnings = {}, Counter()
    for row in source.execute("SELECT id,parent_id,title,agent,model,metadata,time_created,time_updated,fork_session_id,fork_boundary FROM session_v2"):
        md = decoded(row["metadata"], {}) or {}
        sessions.append({"id": row["id"], "parentID": row["parent_id"], "title": row["title"] or "",
                         "agent": row["agent"], "model": decoded(row["model"], {}), "metadata": md,
                         "time": {"created": row["time_created"], "updated": row["time_updated"]}})
        forks[row["id"]] = (row["fork_session_id"], row["fork_boundary"])
        if isinstance(md, dict) and "stamp_v" in md:
            stamps[row["id"]] = launch_stamp(md, warnings)
    for record in records.values():
        s = session_of(record)
        if s.get("id"):
            sessions.append(s)
            # The launch stamp is in the record's labels, which session_of's projection drops.
            if "stamp_v" in (record.get("labels") or {}):
                stamps[s["id"]] = launch_stamp(record, warnings)
            labels = record.get("labels") or {}
            # The shared view projection drops these labels; the role ladder needs them.
            for key in ("pre_pass", "seat_base", "fork_source"):
                if labels.get(key):
                    s.setdefault("metadata", {})[key] = labels[key]
            first = record.get("fork_first_call") or {}
            forks[s["id"]] = (record.get("forked_from") or labels.get("seat_base"),
                                labels.get("fork_entry") or first.get("message_id") or labels.get("fork_call"))
    for session in native_sessions:
        sessions.append(session)
        if "stamp_v" in (session.get("metadata") or {}):
            stamps[session["id"]] = launch_stamp(session["metadata"], warnings)
    # Already ingested native children are real jobs, not part of a Manager's
    # conversation. Supply their parent link to the same shared grouping owner.
    known = {s["id"] for s in sessions}
    for row in db.execute("SELECT * FROM sessions WHERE backend='claude' AND is_subagent=1"):
        if row["id"] not in known:
            md = decoded(row["metadata"], {}) or {}
            md["quick"] = True
            md.pop("forked_from", None)
            sessions.append({"id": row["id"], "parentID": row["parent_session"],
                             "title": row["title"] or "", "agent": md.get("agent_type") or "native subagent",
                             "model": {"providerID": row["provider"], "id": row["model"]},
                             "backend": "claude", "metadata": md, "time": {}})
    # Pre-merge stored metadata so birth-stamped fields survive partial live records and feed parent inheritance.
    by_id = {}
    for s in sessions:
        sid = s["id"]
        previous = db.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
        prev_md = decoded(previous[0], {}) or {} if previous else {}
        inc_md = s.get("metadata") or {}
        md = {**prev_md, **inc_md}
        for key in ("accounting_owner", "lifetime_class", "standing_role", "kind", "fork_source"):
            if inc_md.get(key) not in (None, ""):
                md[key] = inc_md[key]
            elif prev_md.get(key) not in (None, "") and md.get(key) in (None, ""):
                md[key] = prev_md[key]
        s["metadata"] = md
        by_id[sid] = s

    def _parent_id(s_dict):
        md = s_dict.get("metadata") or {}
        parent = s_dict.get("parentID") or md.get("parent_seat") or md.get("conductor_sid")
        if not parent and isinstance(s_dict.get("id"), str) and "/agent-" in s_dict["id"]:
            parent = s_dict["id"].split("/agent-", 1)[0]
        return parent

    def _stored_session(sid):
        row = db.execute("SELECT parent_session, program_root, metadata FROM sessions WHERE id=?", (sid,)).fetchone()
        if not row:
            return None
        return {"id": sid, "parentID": row["parent_session"], "program_root": row["program_root"],
                "metadata": decoded(row["metadata"], {}) or {}}

    def _effective_birth_lane(sid, seen=()):
        if sid in seen or len(seen) >= 16:
            return None, False
        s_dict = by_id.get(sid) or _stored_session(sid)
        if not s_dict:
            return None, False
        md = s_dict.get("metadata") or {}
        own = birth_lane_owner(md.get("accounting_owner"))
        if own:
            return own, False
        stored_root = s_dict.get("program_root")
        if isinstance(stored_root, str) and stored_root.startswith("lane:"):
            own = birth_lane_owner(stored_root.removeprefix("lane:"))
            if own:
                return own, False
        is_child = (md.get("kind") in ("helper", "seat_fork")
                    or bool(md.get("agent_id"))
                    or (isinstance(sid, str) and "/agent-" in sid))
        if is_child:
            pid = _parent_id(s_dict)
            if pid and pid != sid:
                parent_lane, _ = _effective_birth_lane(pid, (*seen, sid))
                if parent_lane:
                    return parent_lane, True
        return None, False

    program_unit = "unit_kind" in {r[1] for r in db.execute("PRAGMA table_info(programs)")}
    view = ViewEntries(sessions)
    conductors = {s["id"]: e.numbers.get(s["id"]) for e in view.groups.values() for s in e.conductors}
    # A seat that non-quick seats fork is a pre-pass; a Manager's quick forks do not make it one.
    quick = {s["id"] for s in sessions if (s.get("metadata") or {}).get("quick")}
    forked_by = Counter(parent for child, (parent, _point) in forks.items()
                        if parent and child not in quick)
    for s in sessions:
        sid = s["id"]
        md = s["metadata"]
        owner = view.owners.owner(sid)
        key = view.keys.get(sid, ("session", sid))
        entry = view.groups.get(key)
        stamped_prog = _program_owner_handle(md.get("accounting_owner"))
        is_manager_conv = key[0] == "manager" or (md.get("kind") == "manager" and not md.get("quick"))
        is_manager_fork = (md.get("kind") == "manager_fork"
                           or md.get("fork_source") == "manager"
                           or (bool(md.get("forked_from")) and bool(md.get("quick"))))
        if owner.kind == "program":
            root = owner.identity
            prog_kind = "program"
            name = view.owners.program_names.get(root) or (entry.label if entry else root)
            attribution = owner.evidence + ("; " + owner.problem if owner.problem else "")
        elif stamped_prog:
            root = stamped_prog
            prog_kind = "program"
            name = view.owners.program_names.get(root) or root
            attribution = "Birth-stamped accounting owner"
        elif is_manager_conv or is_manager_fork:
            root = ":".join(str(x) for x in key)
            prog_kind = key[0]
            name = entry.label if entry else root
            attribution = owner.evidence + ("; " + owner.problem if owner.problem else "")
        else:
            owner_lane, inherited = _effective_birth_lane(sid)
            if owner_lane:
                if inherited:
                    md["accounting_owner"] = owner_lane
                root = f"lane:{owner_lane}"
                prog_kind = "lane"
                name = lane_display_name(owner_lane)
                attribution = "Inherited parent accounting owner" if inherited else "Birth-stamped accounting owner"
            else:
                root = ":".join(str(x) for x in key)
                prog_kind = key[0]
                name = entry.label if entry else root
                attribution = owner.evidence + ("; " + owner.problem if owner.problem else "")
        if program_unit:
            unit_kind, owner_ref = program_unit_fields(root, prog_kind)
            db.execute("INSERT INTO programs(id,name,kind,attribution,unit_kind,owner_ref) VALUES (?,?,?,?,?,?) "
                       "ON CONFLICT(id) DO UPDATE SET name=excluded.name,kind=excluded.kind,"
                       "attribution=excluded.attribution,unit_kind=excluded.unit_kind,"
                       "owner_ref=excluded.owner_ref",
                       (root, name, prog_kind, attribution, unit_kind, owner_ref))
        else:
            db.execute("INSERT INTO programs VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,"
                       "kind=excluded.kind,attribution=excluded.attribution",
                       (root, name, prog_kind, attribution))
        provider, model, level = model_parts(s.get("model"))
        fork_parent, fork_point = forks.get(sid, (None, None))
        seat_role, role_evidence = role(s, sid in conductors, forked=bool(fork_parent),
                                        forked_by=forked_by.get(sid, 0), row=(stamps.get(sid) or {}).get("row"))
        stamp_columns = _stamp_columns(stamps.get(sid))
        native_id, is_subagent, agent_part = decompose_session_id(sid, s.get("backend"))
        agent_id = md.get("agent_id") if isinstance(md.get("agent_id"), str) and md.get("agent_id") else agent_part
        seat_role_id, seat_role_source, work_kind = resolve_session_role_fields(
            stamp_columns.get("stamp_row"), seat_role, source="legacy_role")
        launched_by = md.get("launched_by") if isinstance(md.get("launched_by"), str) and md.get("launched_by") else None
        upsert_session(db, {"id": sid, "backend": s.get("backend") or "opencode", "program_root": root,
            "conductor_number": conductors.get(sid) or md.get("conductor_n"), "seat_role": seat_role,
            "agent": s.get("agent") or md.get("agent"), "provider": provider, "model": model,
            "thinking_level": level or md.get("variant"),
            "parent_session": s.get("parentID") or md.get("parent_seat") or md.get("conductor_sid"),
            "socket": md.get("socket"), "fork_parent": fork_parent or md.get("forked_from"),
            "fork_point": fork_point, "title": s.get("title"), "metadata": json.dumps(md),
            "attribution": attribution,
            "role_evidence": role_evidence,
            "native_id": native_id, "is_subagent": is_subagent, "agent_id": agent_id,
            "seat_role_id": seat_role_id, "seat_role_source": seat_role_source, "work_kind": work_kind,
            "attribution_kind": attribution_kind_of(root),
            "attribution_source": attribution_source_of(stamp_columns.get("stamp_program"), attribution),
            "launched_by": launched_by, **stamp_columns})
    result = {"sessions_classified": len(sessions), "groups": len(view.groups)}
    if stamps:
        result["stamped_sessions"] = sum(1 for stamp in stamps.values() if stamp)
    if warnings:
        result["stamp_warnings"] = dict(warnings)
    return result


def _stamp_columns(stamp):
    """sessions.stamp_* from a launch stamp read by oc_stamp; none when the session is unstamped (columns stay NULL)."""
    if not stamp:
        return {}
    return {"stamp_v": stamp.get("v"), "stamp_row": stamp.get("row"), "stamp_row_by": stamp.get("row_by"),
            "stamp_launcher": stamp.get("launcher"), "stamp_program": stamp.get("program"),
            "stamp_socket": stamp.get("socket")}


# @beacon[
#   id=usage-db-sources@ingest_opencode,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Continues the creation-time cursor across gaps and revisits unsettled calls, counting replays skipped before each session's fold mark. Reads inline and split parts, excludes fork copies, names each call's billing provider from the one provider table, and projects native failure clocks and unscoped authorization without assigning a saved login.,
# ]
def ingest_opencode(db, source, since, until):
    """Continue the source cursor; preserve retired calls and observe native, unattributed ChatGPT failures."""
    skipped_before = fold_skip_counts(db)
    path = str(source.execute("PRAGMA database_list").fetchone()[2])
    key = "opencode:" + path
    previous = state_get(db, key, {})
    # The index is on creation, not update. Revisit recent starts plus every
    # unfinished row already in the ledger; delayed tool settlement is not lost.
    low = since
    if previous.get("since", since + 1) <= since and previous.get("until", until + 1) < until:
        low = max(previous["since"], previous["until"] - 300)
    split = has_parts(source)
    # Calls loaded before this reader saw split parts carry no tools and no first output: re-read them once.
    parts_key = "opencode-parts:" + path
    catch_up = split and state_get(db, parts_key) is None
    first_part = source.execute("SELECT min(time_created) FROM session_part").fetchone()[0] if catch_up else None
    reread = min(low, first_part / 1000) if first_part is not None else low
    pending = [r[0].removeprefix("opencode:") for r in db.execute(
        "SELECT id FROM calls WHERE source='opencode' AND (usage_known=0 OR finish IS NULL OR duration_ms IS NULL)")]
    query = """SELECT id,session_id,seq,time_created,time_updated,
        json_extract(data,'$.model','$.tokens','$.time','$.providerState','$.finish','$.error','$.cost') AS fields,
        (SELECT json_group_array(json_object('name',json_extract(t.value,'$.name'),
                  'parallel',json_extract(t.value,'$.state.input.tool_uses')))
         FROM json_each(data,'$.content') t WHERE json_extract(t.value,'$.type')='tool') AS tools,
        (SELECT json_extract(t.value,'$.time.created') FROM json_each(data,'$.content') t
         WHERE json_extract(t.value,'$.type') IN ('reasoning','tool','text') ORDER BY t.key LIMIT 1) AS first_output""" + (
        PART_COLUMNS if split else "") + """
        FROM session_message WHERE {where}
        AND type IN ('assistant','compaction')
        AND length(id)-length(replace(id,'_',''))=1"""
    diagnostics = Counter()
    def consume(rows, lower=reread):
        for row in rows:
            created = row["time_created"] / 1000
            if created >= until or (lower is not None and created < lower):
                continue
            model, tokens, clock, provider_state, finish, error, cost = json.loads(row["fields"])
            model, clock, provider_state = model or {}, clock or {}, provider_state or {}
            tools, first = json.loads(row["tools"] or "[]"), row["first_output"]
            if split:   # the parts come first, then any inline content, as OpenCode reads them back
                tools = json.loads(row["part_tools"] or "[]") + tools
                if row["part_first"] is not None:
                    first = json.loads(row["part_first"])[0]
            names = []
            for tool in tools:
                parallel = decoded(tool.get("parallel"), [])
                if parallel and "parallel" in str(tool.get("name")):
                    names.extend(str(p.get("recipient_name") or p.get("name") or "unknown") for p in parallel)
                else:
                    names.append(tool.get("name") or "unknown")
            usage = tokens or {}
            cache = usage.get("cache") or {}
            known = isinstance(tokens, dict)
            start = (clock.get("created") or row["time_created"]) / 1000
            def duration(field):
                value = clock.get(field)
                return max(0, value - start * 1000) if value is not None else None
            # Time to first output, as telemetry measures it: the first reasoning/tool/text item's
            # stored start (`first`, above). A text item usually has none, so the call keeps NULL, never a guess.
            completed = clock.get("completed")
            first_output_ms = (first - start * 1000 if isinstance(first, (int, float)) and first >= start * 1000
                               and (completed is None or first <= completed) else None)
            from allocator_providers import error_code_of, model_service_tier
            error_code = error_code_of(error, provider=model.get("providerID")) if error else None
            tier = model_service_tier(model.get("id"), service_tier=provider_state.get("serviceTier"))
            call = {"id": "opencode:" + row["id"], "session_id": row["session_id"], "timestamp": start,
                "step_index": row["seq"], "provider": model.get("providerID"), "model": model.get("id"),
                "thinking_level": model.get("variant"), "input_uncached": usage.get("input"),
                "cache_read": cache.get("read"), "cache_write": cache.get("write"),
                "output": usage.get("output"), "reasoning": usage.get("reasoning"),
                "context_tokens": sum((usage.get("input") or 0, cache.get("read") or 0, cache.get("write") or 0)) if known else None,
                "tool_count": len(names), "tool_names": json.dumps(names), "duration_ms": duration("completed"),
                "streamed_duration_ms": duration("streamed"), "first_output_ms": first_output_ms, "source": "opencode",
                "response_id": provider_state.get("responseId"), "service_tier": tier,
                "finish": finish, "error_code": error_code, "source_cost_usd": cost,
                "usage_known": int(known), "source_updated_at": row["time_updated"] / 1000,
                # The round trip's request start and stream end (model work; tools run after the stream).
                "model_start": start, "model_end": (clock.get("streamed") or completed) / 1000
                if isinstance(clock.get("streamed") or completed, (int, float)) else None}
            # Billing account and evidence are the build's (ingest_billing), never reset by a revisit.
            # Do not erase service-tier/response enrichment on a later native update.
            if call["response_id"] is None:
                call.pop("response_id")
            if call["service_tier"] is None:
                call.pop("service_tier")
            call["billing_provider"] = provider_table.normalize_billing_account(model.get("providerID"), None)[0]
            diagnostics["changed_calls"] += upsert_call(db, call)
            record_native_login_failure(db, call, error, completed)
            diagnostics["rows_selected"] += 1
    consume(source.execute(query.format(where="time_created>=? AND time_created<?"), (int(reread * 1000), int(until * 1000))))
    for offset in range(0, len(pending), 400):
        ids = pending[offset:offset + 400]
        consume(source.execute(query.format(where="id IN (" + ",".join("?" for _ in ids) + ")"), ids), lower=None)
    record_unscoped_authorizations(db, source, low, until)
    state_put(db, key, {"since": min(since, previous.get("since", since)), "until": max(until, previous.get("until", until))})
    if catch_up:
        state_put(db, parts_key, {"since": first_part / 1000 if first_part is not None else None})
        diagnostics["parts_reread_since"] = first_part / 1000 if first_part is not None else None
    skipped = fold_skip_counts(db) - skipped_before
    if skipped:
        diagnostics["skipped_folded_rows"] = skipped["calls"]
    return dict(diagnostics)


# @beacon[
#   id=usage-db-sources@ingest_tap,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Streams every UTC day tap file and the transition file from its own persisted tap_state byte offset (the legacy state row mirrored for a pre-v6 reader), preserving session fold marks and counting skipped replays. Rechecks exact native matches across days by typed match_kind ('unmatched'/'supplemental', never a matched_call pattern), writes 'native' or a typed supplemental call, and its committed offsets authorize the build's seven-day deletion and the explicit single-file retirement.,
# ]
def ingest_tap(db, path, since, until):
    """Drain each present file, then match scalar witnesses; retired observations and calls stay untouched."""
    skipped_before = fold_skip_counts(db)
    paths = tap_files(path)
    if not paths:
        return {"status": "Usage tap is unavailable"}
    diagnostics = Counter()
    for file in paths:
        _ingest_tap_file(db, file, since, diagnostics)
    diagnostics["files"] = len(paths)
    # New native rows may arrive after the tap, so revisit unmatched witnesses.
    observations = db.execute("SELECT * FROM tap_observations WHERE timestamp<? AND "
                              "(match_kind IS NULL OR match_kind IN ('unmatched','supplemental'))", (until,)).fetchall()
    for row in observations:
        if skip_folded(db, "tap_observations", dict(row)):
            continue
        candidates = db.execute("SELECT id FROM calls WHERE response_id=? AND source='opencode'", (row["response_id"],)).fetchall() if row["response_id"] else []
        payload = json.loads(row["payload"])
        usage = payload.get("usage") or {}
        if not candidates and all(isinstance(usage.get(k), int) for k in ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")):
            # Exact usage tuple in one session, close in time; no closest-row guess.
            candidates = db.execute("""SELECT id FROM calls WHERE source='opencode' AND session_id=? AND timestamp BETWEEN ? AND ?
                AND context_tokens=? AND cache_read=? AND output+reasoning=? AND reasoning=?""",
                (row["session_id"], row["timestamp"] - 3600, row["timestamp"] + 5,
                 usage["input_tokens"], usage["cached_tokens"], usage["output_tokens"], usage["reasoning_tokens"])).fetchall()
        if len(candidates) == 1:
            cid = candidates[0][0]
            native = db.execute("SELECT * FROM calls WHERE id=?", (cid,)).fetchone()
            if skip_folded(db, "calls", dict(native)):
                continue
            previous = (db.execute("SELECT * FROM calls WHERE id=?", (row["matched_call"],)).fetchone()
                        if row["match_kind"] == "supplemental" else None)
            if previous is not None and skip_folded(db, "calls", dict(previous)):
                continue
            db.execute("UPDATE calls SET response_id=coalesce(response_id,?), service_tier=coalesce(?,service_tier) WHERE id=?",
                       (row["response_id"], row["service_tier"], cid))
            db.execute("UPDATE tap_observations SET matched_call=?, match_kind='native' WHERE id=?",
                       (cid, row["id"]))
            if row["match_kind"] == "supplemental":
                db.execute("DELETE FROM calls WHERE id=?", (row["matched_call"],))
            diagnostics["matched"] += 1
        elif not candidates and row["response_id"] and usage and row["session_id"] and not db.execute(
                "SELECT 1 FROM calls WHERE session_id=? AND source='opencode' LIMIT 1", (row["session_id"],)).fetchone():
            fields = ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")
            if not all(isinstance(usage.get(k), int) for k in fields):
                continue
            sid = row["session_id"]
            existing = db.execute("SELECT id FROM sessions WHERE id=?", (sid,)).fetchone()
            if not existing:
                root = "unattributed:openai-tap"
                db.execute("INSERT OR IGNORE INTO programs(id,name,kind,attribution) VALUES (?,?,?,?)", (root,
                    "Unattributed direct OpenAI traffic", "unattributed", "Provider response is recorded; program ownership is unavailable"))
                upsert_session(db, {"id": sid, "backend": "proxy", "program_root": root,
                    "seat_role": "unknown", "agent": payload.get("agent"), "title": sid,
                    "attribution": "Usage-tap identity without a native session record",
                    "role_evidence": "No native seat role is recorded",
                    "metadata": json.dumps({"kind": payload.get("kind"), "source": "OpenAI usage tap"})})
            provider, model, level = model_parts(payload.get("model"))
            if model is None:
                model, provider = provider, "openai"
            cid = "tap:" + row["response_id"]
            write = usage.get("cache_write_tokens") or 0
            read = usage["cached_tokens"]
            reasoning = usage["reasoning_tokens"]
            events = payload.get("event_counts") or {}
            tool_count = events.get("response.function_call_arguments.done")
            billing_provider, billing_label, billing_kind = provider_table.normalize_billing_account(
                provider or "openai", None)
            upsert_call(db, {"id": cid, "session_id": sid, "timestamp": row["timestamp"],
                "provider": provider or "openai", "model": model or payload.get("response_model"),
                "thinking_level": level or (payload.get("reasoning") or {}).get("effort"),
                "input_uncached": usage["input_tokens"] - read - write, "cache_read": read,
                "cache_write": write, "output": usage["output_tokens"] - reasoning, "reasoning": reasoning,
                "context_tokens": usage["input_tokens"], "tool_count": tool_count, "tool_names": None,
                "duration_ms": payload.get("ms"), "streamed_duration_ms": payload.get("ms"),
                "source": "tap", "response_id": row["response_id"], "service_tier": row["service_tier"],
                "usage_known": 1, "finish": "provider response recorded",
                "billing_provider": billing_provider, "billing_account_label": billing_label,
                "billing_account_kind": billing_kind,
                "billing_evidence": "Historical account is absent from the usage tap"})
            db.execute("UPDATE tap_observations SET matched_call=?, match_kind='supplemental' WHERE id=?",
                       (cid, row["id"]))
            diagnostics["supplemental_direct_calls"] += 1
    diagnostics["unmatched"] = unmatched_tap_count(db)
    skipped = fold_skip_counts(db) - skipped_before
    if skipped:
        diagnostics["skipped_folded_rows"] = sum(skipped.values())
    return dict(diagnostics)


def _tap_observed_at(row) -> float | None:
    """One tap line's UTC epoch seconds: the ISO ``time`` a v3 writer stamps, or a schema-2 ``observed_at_ms``."""
    value = row.get("time")
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    at = row.get("observed_at_ms")
    if isinstance(at, (int, float)) and at > 0:
        return at / 1000.0
    return None


def _ingest_tap_file(db, path, since, diagnostics):
    """Stage every unread tap line from the file's typed byte cursor, in either the v3 ``time`` or schema-2 shape."""
    stat = path.stat()
    old = _tap_cursor_get(db, path)
    cursor = old.get("offset", 0)
    if old.get("inode") != stat.st_ino or cursor > stat.st_size or since < old.get("since", since) or old.get("schema") != 3:
        cursor = 0
    with path.open("rb") as stream:
        stream.seek(cursor)
        while stream.tell() < stat.st_size:
            begin = stream.tell()
            line = stream.readline(stat.st_size - begin)
            if not line.endswith(b"\n"):
                stream.seek(begin)
                break
            try:
                row = json.loads(line)
                at = _tap_observed_at(row)
                if at is None:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                diagnostics["malformed_lines"] += 1
                continue
            sid = row.get("session") or row.get("session_id")
            # Stage all unread rows, even beyond a historical --until. Neither
            # a timer gap nor a midnight tail may move an offset past lost data.
            payload = {k: row.get(k) for k in ("session", "model", "response_id", "response_service_tier", "usage", "ms", "status", "call_id", "agent", "kind", "reasoning", "response_model", "event_counts")}
            payload["session"] = sid
            rid = row.get("response_id")
            identity = "response:" + rid if rid else hashlib.sha256(line).hexdigest()
            if skip_folded(db, "tap_observations", {"id": identity, "session_id": sid, "timestamp": at}):
                continue
            db.execute("INSERT INTO tap_observations (id, session_id, timestamp, response_id, service_tier, model, "
                       "payload, matched_call, match_kind) VALUES (?,?,?,?,?,?,?,NULL,'unmatched') "
                       "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,service_tier=excluded.service_tier",
                       (identity, sid, at, rid, row.get("response_service_tier"), row.get("model"),
                        json.dumps(payload)))
            diagnostics["observations"] += 1
        cursor = stream.tell()
    _tap_cursor_put(db, path, offset=cursor, inode=stat.st_ino, since=min(since, old.get("since", since)), schema=3)


def _billing_records(root, since, until, sessions):
    """These sessions' step requests (primary, compaction) from every day file that can hold them, oldest first."""
    found, incomplete = defaultdict(list), 0
    day = datetime.fromtimestamp(since, timezone.utc).date() - timedelta(days=1)
    last = datetime.fromtimestamp(until, timezone.utc).date()
    while day <= last:
        path = root / f"{day.isoformat()}.jsonl"
        day += timedelta(days=1)
        try:
            lines = path.read_bytes().splitlines()
        except FileNotFoundError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                incomplete += 1  # a line still being appended, or a damaged one
                continue
            if (isinstance(row, dict) and row.get("session_id") in sessions and row.get("kind") in ("primary", "compaction")
                    and type(row.get("observed_at_ms")) is int):
                found[row["session_id"]].append(row)
    for rows in found.values():
        rows.sort(key=lambda r: r["observed_at_ms"])
    return found, incomplete


# @beacon[
#   id=usage-db-sources@ingest_billing,
#   slice_labels=opc-basic,opc-usage-store,opc-provider-billing,
#   kind=ast,
#   comment=Keeps legacy last-attempt billing attribution and separately projects qualified GPT success from an unambiguous OAuth sample, naming the billed providers from the one provider table and storing each attributed call's typed billing split (provider, bare label, kind). Never treats a sample as ownership of a failed request.,
# ]
def ingest_billing(db, root, since, until):
    """Join billing as before; use stricter, separate evidence for passive login status."""
    diagnostics = Counter()
    billed = provider_table.billed_providers()
    if not billed:
        return dict(diagnostics)
    marks = ",".join("?" for _ in billed)
    calls = db.execute(f"""WITH candidates AS (
        SELECT id, session_id, timestamp, provider, model, model_end, duration_ms, billing_account,
               provider='openai' AND finish IN ('stop','tool-calls') AND error_code IS NULL
               AND usage_known=1 AND (output>0 OR reasoning>0) AND duration_ms IS NOT NULL
               AND model_end IS NOT NULL AS login_success
        FROM calls WHERE source='opencode' AND provider IN ({marks}) AND timestamp>=? AND timestamp<?
        ) SELECT * FROM candidates WHERE billing_account IS NULL OR login_success""",
                       (*billed, since, until)).fetchall()
    if not calls:
        return dict(diagnostics)
    sessions = sorted({c["session_id"] for c in calls})
    try:
        records, diagnostics["incomplete_lines"] = (_billing_records(root, since, until, set(sessions))
                                                     if root.is_dir() else ({}, 0))
    except OSError:
        if any(call["billing_account"] is None for call in calls):
            raise  # Preserve the legacy billing failure when it too needed this input.
        return {}  # Optional evidence alone did not make this an input to a legacy build.
    times = {sid: [r["observed_at_ms"] for r in rows] for sid, rows in records.items()}
    # Every native step of a session, whatever its provider, closes the window of the step after it.
    # OpenCode stamps a step's start after its model.request hook, and again on each retry.
    starts = defaultdict(list)
    ends = defaultdict(dict)
    for offset in range(0, len(sessions), 400):
        chunk = sessions[offset:offset + 400]
        for sid, at, end in db.execute("SELECT session_id, timestamp, coalesce(model_end, timestamp + duration_ms/1000) FROM calls "
                                       "WHERE source='opencode' AND session_id IN ("
                                       + ",".join("?" for _ in chunk) + ") ORDER BY session_id,timestamp", chunk):
            stamp = round(at * 1000)
            starts[sid].append(stamp)
            # Keep the latest preceding stream end, including a long call spanning several starts.
            this_end = round(end * 1000) if end is not None else (float("inf") if at >= since else 0)
            ends[sid][stamp] = max(ends[sid].get(stamp, 0), this_end)
    for values in starts.values():
        values.sort()
    for sid, by_start in ends.items():
        end = 0
        for stamp, this_end in by_start.items():
            by_start[stamp] = end
            end = max(end, this_end)
    accounts = {}
    for call in calls:
        sid, provider, at = call["session_id"], call["provider"], round(call["timestamp"] * 1000)
        earlier = bisect_left(starts[sid], at)
        low = bisect_right(times.get(sid, []), starts[sid][earlier - 1]) if earlier else 0
        window = records.get(sid, [])[low:bisect_right(times.get(sid, []), at)]
        if call["login_success"]:
            next_start = earlier + 1
            overlaps = (
                (window and ends[sid][at] > window[0]["observed_at_ms"])
                or (next_start < len(starts[sid])
                    and starts[sid][next_start] <= round(call["model_end"] * 1000))
            )
            record_sampled_login_success(db, call, window, overlaps)
        if call["billing_account"] is not None:
            continue
        account = None
        if not window:
            evidence = "No billing-identity record for this step (the hook was not active, or its line was not written)"
            diagnostics["unrecorded"] += 1
            db.execute("UPDATE calls SET billing_evidence=? WHERE id=? AND billing_account IS NULL", (evidence, call["id"]))
            continue
        row = window[-1]  # the step's last attempt: its start is the call's timestamp
        connections = {(r.get("connection"), r.get("credential_id")) for r in window}
        tail = (f"; billing-identity hook, {len(window)} request(s) in the step"
                + ("" if len(connections) == 1 else ", an earlier attempt on another connection"))
        cid = row.get("credential_id")
        if row.get("provider") != provider:
            evidence = f"The step's billing-identity record names {row.get('provider')}, not {provider}"
            diagnostics["conflicts"] += 1
        elif row.get("connection") == "credential" and isinstance(cid, str) and cid:
            if (provider, cid) not in accounts:
                try:
                    from oc_subscriptions import billing_account
                    accounts[provider, cid] = (billing_account(provider, cid), None)
                except Exception as exc:  # noqa: BLE001 - an unreadable registry leaves the call for a later build
                    accounts[provider, cid] = (None, type(exc).__name__)
            registry, error = accounts[provider, cid]
            method = f" ({row['method']})" if row.get("method") else ""
            if error:
                evidence = f"Credential {cid}{method} was active for {provider} at the request; the subscription registry is unreadable ({error})"
                diagnostics["registry_unreadable"] += 1
            else:
                # The bare label, as quota readings and Claude's calls store it; the evidence keeps the full account.
                account = registry.split(":", 1)[1] if registry else cid
                evidence = (f"Credential {cid}{method} was active for {provider} at the request; "
                            + (f"registry account {registry}" if registry else "no subscription-registry account names it") + tail)
                diagnostics["attributed"] += 1
        elif row.get("connection") == "env":
            account = "env:" + row["env_name"] if isinstance(row.get("env_name"), str) else "env"
            evidence = f"An environment key was {provider}'s active connection at the request" + tail
            diagnostics["attributed"] += 1
        else:
            evidence = f"No usable {provider} connection at the request ({row.get('connection')})" + tail
            diagnostics["unattributed"] += 1
        billing_provider, billing_label, billing_kind = provider_table.normalize_billing_account(provider, account)
        db.execute("UPDATE calls SET billing_account=?, billing_evidence=?, billing_provider=?, "
                   "billing_account_label=?, billing_account_kind=? WHERE id=? AND billing_account IS NULL",
                   (account, evidence, billing_provider, billing_label, billing_kind, call["id"]))
    return dict(diagnostics)
