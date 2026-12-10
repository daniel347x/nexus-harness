"""Offline, additive Desk import. Only D-4 may execute the flip against real stores."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack, redirect_stderr
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import uuid
import yaml

from .store import Desk, CutoverBlocked, PROTOCOL_VERSION, _insert, _json, _ms, _now
from .delivery import delivery_alert, process_alive

DESK_KINDS = frozenset(("rule", "fate", "mode", "report", "receipts"))
RULINGS = "memory/rulings"
ARCHIVE = "memory/archive/rulings-pre-db"
MODES = "memory/desk-modes.yaml"
ARCHIVE_MODES = "memory/archive/desk-modes-pre-db.yaml"
OUTCOMES = frozenset(("settled", "going-ahead", "decided", "to-dan", "to-manager", "parked", "returned"))
STATES = frozenset(("active", "answered", "confirmed", "overruled", "wiped"))


@dataclass(frozen=True)
class ImportSummary:
    import_run_id: str | None = None
    imported_rulings: int = 0
    import_errors: int = 0
    total_md: int = 0
    imported_deliveries: int = 0
    moved_requests: int = 0
    pinned_head: str | None = None
    archive_commit: str | None = None
    phase: str = "pre_cutover"
    already_live: bool = False
    dry_run: bool = False
    preflight: dict | None = None


def _counters(store):
    with store.read_snapshot() as snap:
        if not snap.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_counters'"):
            return {}
        return {r["key"]: dict(r) for r in snap.read("SELECT * FROM desk_counters")}


def _counter(tx, key, value, text, at):
    tx.execute("INSERT INTO desk_counters VALUES (?,?,?,?) ON CONFLICT(key) DO UPDATE SET"
               " value=excluded.value, text_value=excluded.text_value, updated_at_ms=excluded.updated_at_ms",
               (key, value, text, at))


def _read_json(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _delivery(rec):
    value = rec.get("delivery")
    return value if isinstance(value, dict) else {"claim": {"malformed": True}}


def _requests(state, *, errors=None):
    """Read active requests; a dry-run diagnostic sink keeps unreadable rows visible without treating them as valid."""
    rows = []
    for path in sorted((state / "requests/active").glob("*.json")):
        try:
            rec = _read_json(path)
            if not isinstance(rec, dict) or (rec.get("kind") in DESK_KINDS and not isinstance(rec.get("id"), str)):
                raise ValueError("Request must be a mapping with a Desk request ID")
        except (ValueError, OSError) as exc:
            if errors is not None:
                diagnostic = f"Unreadable active request {path}: {exc}"
                if diagnostic not in errors:
                    errors.append(diagnostic)
                continue
            raise CutoverBlocked(f"Unreadable active request {path}: {exc}") from exc
        if rec.get("kind") in DESK_KINDS:
            rows.append((path, rec))
    return rows


def _proc_census():
    """Match Python script argv, not a shell's quoted command. The importer excludes only its own PID."""
    blocked = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit() or int(path.name) == os.getpid():
            continue
        try:
            argv = (path / "cmdline").read_bytes().split(b"\0")
            stat = (path / "stat").read_text()
            state = stat[stat.rfind(")") + 2:].split()[0]
        except (OSError, IndexError):
            continue
        scripts = [os.fsdecode(a).replace("\\", "/").rsplit("/", 1)[-1] for a in argv[1:] if a]
        if state in ("R", "S", "D", "T", "t", "I") and any(a in ("oc_desk.py", "oc_export.py") for a in scripts):
            blocked.append({"pid": int(path.name), "state": state, "script": next(
                a for a in scripts if a in ("oc_desk.py", "oc_export.py"))})
    return blocked


def _unit_census():
    result = []
    for scope in ([], ["--user"]):
        done = subprocess.run(["systemctl", *scope, "list-units", "--all", "--no-legend", "--plain",
                               "--type=service"], capture_output=True, text=True)
        if done.returncode:
            raise CutoverBlocked("Cannot census service units: " + done.stderr.strip())
        for line in done.stdout.splitlines():
            fields = line.split()
            if len(fields) < 4:
                continue
            name, _, active, _ = fields[:4]
            matches = (re.fullmatch(r"oc-desk-(?:offer|explain|ingest|deliver)(?:-.*)?\.service", name)
                       or name in ("oc-export.service", "oc-mem-ingest.service", "oc-mem-claims.service"))
            if matches and active in ("active", "activating", "deactivating", "reloading"):
                result.append(name)
    return result


def _seat_census(store, *, state=None, manager_transitions=None):
    """Exclude proved idle historical Desk seats, not live or active-run-owned seats, from the Meta census.

    The optional mapping is keyed by exact session ID, with ``last_input`` and ``launcher`` in each value.
    It records the runbook's confirmed switch to unpinned oc.sh, not an exemption for the calling Manager.
    A missing or stale witness leaves an open/resumable Manager in the blocking cohort.
    Run references override closed/idle proof: a running Desk can resume its closed proxy. An unreadable
    run cannot disprove ownership of any Desk/proxy seat, so those seats remain blocking.
    Pre-stamp Neon Managers use the shared Manager predicate directly: Meta's older place projection
    excludes that backend. A role-only card supplies the Manager agent only when the stored agent is absent.
    """
    import session_card
    from ..meta import index, rules
    from oc_running import is_manager_session
    from published_source import stable_entry
    exists = store.read("SELECT 1 FROM engine_schema WHERE name='meta.index'")
    rows = index.sessions(store) if exists else []
    result = {"active_seats": [], "manager_seats": [], "transitioned_managers": []}
    active_run_seats, terminal_run_seats, unreadable_run = set(), set(), False
    if state is not None:
        for path in sorted((Path(state) / "desk/runs").glob("DK-*/run.json")):
            try:
                run = _read_json(path)
                if not isinstance(run, dict):
                    raise ValueError("A Desk run must be a mapping")
                sessions = [run.get(key) for key in ("desk_session", "session", "proxy_session")]
                if any(sid is not None and not isinstance(sid, str) for sid in sessions):
                    raise ValueError("Desk run session references must be session IDs")
            except (OSError, ValueError):
                unreadable_run = True
                continue
            terminal = run.get("state") in ("finished", "failed", "withdrawn", "none accepted", "abandoned")
            (terminal_run_seats if terminal else active_run_seats).update(sid for sid in sessions if sid)
    transitions = manager_transitions or {}
    launcher = str(stable_entry("scripts/oc.sh", origin=__file__))
    for row in rows:
        if bool(row.get("archived")) or row.get("state") in ("ended", "gone", "archived"):
            continue
        facts = row.get("facts") or {}
        labels = row.get("labels") or facts.get("metadata") or facts.get("labels") or {}
        if isinstance(labels, str):
            labels = json.loads(labels)
        kind = labels.get("memory_role") or labels.get("kind") or row.get("kind")
        identity = _mapping(_mapping(facts.get("card1")).get("identity"))
        neon_manager = (row.get("backend") == "antigravity" and kind is None
                        and is_manager_session({**facts, "agent": facts.get("agent") or (
                            "manager" if identity.get("role") == "Manager" else None)}))
        manager = (kind in ("manager", "manager_fork")
                   or row.get("place") in ("FORK", "FORKLIFT")
                   or (kind == "fork" and (facts.get("fork_source") == "manager"
                                          or labels.get("fork_source") == "manager"))
                   or (kind is None and (row.get("place") == "MANAGER" or rules.is_manager(facts)))
                   or neon_manager)
        if kind in ("desk", "proxy"):
            card1 = facts.get("card1")
            eff = session_card.effective_phase(
                card1, watched_count=facts.get("watched") or 0)
            phases = (
                (eff,)
                if (row.get("state") == "closed" and isinstance(card1, dict) and eff not in (None, "unknown"))
                else (row.get("phase"), eff)
            )
            active = (bool(row.get("busy")) or row.get("state") == "starting"
                      or any(phase in session_card.LIVE_PHASES for phase in phases)
                      or row["id"] in active_run_seats or unreadable_run)
            idle = (row.get("state") == "closed" or row["id"] in terminal_run_seats
                    or any(phase in ("done", "attention", "gone") for phase in phases))
            if active or not idle:
                result["active_seats"].append(row["id"])
        elif manager:
            witness = transitions.get(row["id"])
            transitioned = (isinstance(witness, dict) and row.get("last_input") is not None
                            and witness.get("last_input") == row["last_input"] and witness.get("launcher") == launcher)
            result["transitioned_managers" if transitioned else "manager_seats"].append(row["id"])
    return result


def _preflight(store, state, checks, *, dry_run=False, manager_transitions=None):
    """Report every exclusion on a read-only rehearsal; enforce the same census before staging or flipping."""
    checks = checks or {}
    malformed = []
    pending = [rec["id"] for _, rec in _requests(state, errors=malformed if dry_run else None)
               if rec.get("state") == "pending"]
    if pending and not dry_run:
        raise CutoverBlocked("Pending Desk S10 requests: " + ", ".join(pending))
    defaults = {}
    if "active_seats" not in checks or "manager_seats" not in checks:
        defaults = _seat_census(store, state=state, manager_transitions=manager_transitions)
    report = {"pending_requests": pending, "malformed_requests": malformed,
              "transitioned_managers": defaults.get("transitioned_managers", [])}
    for key, reader in (("active_seats", lambda: defaults["active_seats"]),
                        ("units", _unit_census), ("pids", _proc_census),
                        ("manager_seats", lambda: defaults["manager_seats"])):
        value = checks[key] if key in checks else reader()
        value = value() if callable(value) else value
        report[key] = value
        if value and not dry_run:
            raise CutoverBlocked(f"Cutover exclusion {key}: {value}")
    return report


@contextmanager
def _locks(repo, state):
    """Canonical four-lock order; run_lock is a context manager, lock returns its owner."""
    from memory.gitwriter import requests_lock
    with ExitStack() as stack:
        stack.enter_context(repo.run_lock(wait=True))
        repo.lock(wait=True)
        stack.callback(repo.unlock)
        state.mkdir(parents=True, exist_ok=True)
        handle = stack.enter_context((state / "ingest.lock").open("a"))
        fcntl.flock(handle, fcntl.LOCK_EX)
        stack.enter_context(requests_lock(state))
        yield


def _git(repo, *args, input_bytes=None):
    done = subprocess.run(["git", "-C", str(repo.path), *args], input=input_bytes,
                          capture_output=True, timeout=600)
    if done.returncode:
        raise CutoverBlocked(done.stderr.decode("utf-8", "replace").strip())
    return done.stdout


def _generation(repo, state, *, request_errors=None):
    """One pinned tree walk, one batch blob read and one history pass; no per-ruling git show."""
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    listing = _git(repo, "ls-tree", "-r", "-z", head)
    paths = {}
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, raw_path = entry.split(b"\t", 1)
        _, kind, blob = meta.decode().split()
        path = os.fsdecode(raw_path)
        if kind == "blob" and (path.startswith(RULINGS + "/") or path.startswith(ARCHIVE + "/")
                               or path in (MODES, ARCHIVE_MODES)):
            paths[path] = blob
    archived = any(p.startswith(ARCHIVE + "/") or p == ARCHIVE_MODES for p in paths)
    root = ARCHIVE if archived else RULINGS
    selected = {p: b for p, b in paths.items() if p.startswith(root + "/") or p == (ARCHIVE_MODES if archived else MODES)}
    blobs = list(dict.fromkeys(selected.values()))
    output = _git(repo, "cat-file", "--batch", input_bytes=("".join(b + "\n" for b in blobs)).encode())
    bodies, offset = {}, 0
    for blob in blobs:
        end = output.index(b"\n", offset)
        header = output[offset:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise CutoverBlocked("Pinned blob is unreadable: " + blob)
        size, offset = int(header[2]), end + 1
        bodies[blob] = output[offset:offset + size]
        offset += size + 1
    history = _git(repo, "log", head, "--format=%H", "--name-only", "--", root,
                   ARCHIVE_MODES if archived else MODES).decode("utf-8", "replace")
    archive_commit = next((line for line in history.splitlines() if re.fullmatch(r"[0-9a-f]{40}", line)), head)
    commits, commit = {}, None
    for line in history.splitlines():
        if re.fullmatch(r"[0-9a-f]{40}", line):
            commit = line
        elif line.startswith(root + "/"):
            commits.setdefault(line, commit)
    runs = {}
    for path in sorted((state / "desk/runs").glob("DK-*/run.json")):
        runs[path.parent.name] = {"run": _read_json(path, {}), "batch": _read_json(path.with_name("batch.json"), {}),
                                  "cards": _read_json(path.with_name("cards.json"), [])}
    tree = (_git(repo, "rev-parse", head + ":" + root).decode().strip()
            if any(p.startswith(root + "/") for p in selected) else None)
    return {"head": head, "root": root, "tree": tree, "archived": archived, "archive_commit": archive_commit,
            "paths": selected, "blobs": bodies,
            "commits": commits, "runs": runs, "counters": _read_json(state / "counters.json", {}),
            "requests": _requests(state, errors=request_errors)}


def _target(rec):
    d, p = _delivery(rec), _mapping(rec.get("payload"))
    argv = d.get("argv")
    target = p.get("to") or d.get("target_address")
    if argv is not None and (not isinstance(argv, list) or not all(isinstance(a, str) for a in argv)):
        return None
    if isinstance(argv, list):
        managers = [a for a in argv if a == "--manager" or a.startswith("--manager=")]
        if managers:
            if len(managers) != 1:
                return None
            option = managers[0]
            i = argv.index(option)
            value = (option.split("=", 1)[1] if "=" in option else
                     argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("-") else "current")
            target = "role:" + value
        elif argv and isinstance(argv[0], str) and not argv[0].startswith("-"):
            target = argv[0]
        elif "--sid" in argv:
            i = argv.index("--sid")
            if i + 1 < len(argv):
                target = "session:" + argv[i + 1]
    return target


def is_old_standing_role(rec, *, seats=None) -> bool:
    """Primary Manager sends use the direct hook; role syntax errors stay ambiguous, but internal store errors escape."""
    d, p = _delivery(rec), _mapping(rec.get("payload"))
    if "_standing_role" in rec:
        return rec["_standing_role"]
    argv = d.get("argv")
    if argv is not None and (not isinstance(argv, list) or not all(isinstance(a, str) for a in argv)):
        return True
    roles = [str(p.get("to") or ""), str(d.get("target_address") or ""), *(argv or [])]
    if any(a.startswith("role:") and a != "role:primary" for a in roles):
        return True
    target = _target(rec)
    if not target:
        return True
    if target == "role:primary":
        # This exemption must precede Seats.resolve: primary resolves to kind='role' too,
        # but its transport is run_manager, not the old unbound standing-role sender.
        if not isinstance(argv, list):
            return True
        import oc_steer
        try:
            with redirect_stderr(io.StringIO()):
                args = oc_steer.build_parser().parse_args(
                    argv if any(a == "--file" or a.startswith("--file=") for a in argv)
                    else [*argv, "--file", "unused"])
        except SystemExit:
            return True
        return (args.sid is not None or args.manager not in (None, "primary")
                or args.program not in (None, "role:primary")
                or bool(args.manager and args.program))
    if seats is not None:
        from ..seats.roles import UnknownRole
        try:
            return seats.resolve(target).kind == "role"
        except (ValueError, UnknownRole):
            return True
    return not str(target).startswith(("program:", "socket:", "session:", "[ap:", "ses_", "cc-", "agy-")) and target != "role:primary"


def _resolve_old_routes(store, gen):
    """Resolve aliases on a read-only file snapshot without a writable opener's cold schema cache.

    No registered tenure schema means no aliases. Memory stores cannot open a second connection: resolve through
    their owner outside a read snapshot, where an already registered schema can safely warm its version cache.
    Unexpected resolver or Store failures propagate rather than converting an ordinary target into a standing role.
    """
    from ..seats import Seats
    from ..store import Store
    with ExitStack() as stack:
        reader = stack.enter_context(Store.reader(store.path)) if store.path is not None else store
        if store.path is not None:
            stack.enter_context(reader.read_snapshot())
        registered = reader.read("SELECT 1 FROM engine_schema WHERE name='seats.tenures'")
        seats = Seats(reader) if registered else None
        for _, rec in gen["requests"]:
            if rec.get("delivery") is not None:
                rec["_standing_role"] = is_old_standing_role(rec, seats=seats)


def _delivery_class(rec, effective):
    outer, d = rec.get("state"), _delivery(rec)
    dispatch, receipt = d.get("dispatched"), d.get("receipt")
    standing = is_old_standing_role(rec)
    diagnostic = None
    native = _mapping(receipt).get("state")
    if outer == "pending":
        raise CutoverBlocked("Pending Desk S10 request: " + str(rec.get("id")))
    state, legacy = "uncertain", 1
    if outer == "committed" and rec.get("delivery") is not None and all(d.get(k) is None for k in ("claim", "dispatched", "receipt")):
        state, legacy = ("pending" if effective else "superseded"), 0
    elif outer == "delivering":
        if standing:
            diagnostic = "legacy_s10_unbound_standing_role_delivering" if dispatch is None else "legacy_s10_bound_standing_role_delivering"
        elif dispatch is None and receipt is None:
            state, legacy = ("pending" if effective else "superseded"), 0
    elif outer == "uncertain":
        diagnostic = "legacy_s10_unbound_uncertain" if dispatch is None else "legacy_s10_bound_uncertain"
    elif outer in ("delivered", "done"):
        if native in ("delivered", "queued", "logged"):
            state = native
        elif native == "failed":
            proof = dispatch is None and (not standing or re.search(r"REFUSED:|Unheld", str(_mapping(receipt).get("output") or "")))
            if proof:
                state, legacy = ("failed" if effective else "superseded"), 0
        else:
            diagnostic = "legacy_s10_missing_or_unknown_delivery_receipt"
    if state == "uncertain" and diagnostic is None:
        diagnostic = "legacy_s10_malformed_or_unproved_delivery"
    return state, legacy, native, diagnostic


def _validated(rec):
    """Validate all constrained children before the transaction, so a malformed file cannot half-import."""
    if not re.fullmatch(r"DR-\d{8}-\d+", str(rec.get("id", ""))):
        raise ValueError("Invalid ruling identity")
    if rec.get("outcome") not in OUTCOMES or rec.get("state", "active") not in STATES:
        raise ValueError("Invalid ruling outcome or state")
    if not isinstance(rec.get("item"), dict) or not isinstance(rec.get("written"), dict):
        raise ValueError("Missing ruling item or written identity")
    for field in ("sent", "fate", "report"):
        if rec.get(field) is not None and not isinstance(rec[field], dict):
            raise ValueError("Invalid ruling mapping: " + field)
    for field in ("title", "question", "ruling", "recommend"):
        if rec.get(field) is not None and not isinstance(rec[field], str):
            raise ValueError("Invalid ruling text: " + field)
    for parent, fields in (("written", ("by", "run", "desk")), ("item", ("ref", "program", "from", "inbox_n")),
                           ("report", ("id", "folder", "writer", "error"))):
        if any(isinstance(_mapping(rec.get(parent)).get(k), (dict, list)) for k in fields):
            raise ValueError("Invalid ruling identity fields")
    _ms(rec["written"].get("at"))
    if rec.get("report"):
        _ms(rec["report"].get("opened_at"))
    seen = set()
    for i, note in enumerate(rec.get("notes") or [], 1):
        n = int(note.get("n", i))
        if n in seen or note.get("basis") not in ("quoted", "fact", "inferred"):
            raise ValueError("Invalid or duplicate ruling note")
        if note.get("load_bearing") not in (None, 0, 1, False, True):
            raise ValueError("Invalid note load-bearing flag")
        if any(isinstance(note.get(k), (dict, list)) for k in (
                "level", "q", "a", "quote", "ref", "date_text", "pointer", "checked_at")):
            raise ValueError("Invalid note scalar")
        seen.add(n)
    for field in ("show_dan", "bar_met", "undoable"):
        if rec.get(field) not in (None, 0, 1, False, True):
            raise ValueError("Invalid ruling boolean: " + field)
    if rec.get("attention") not in (None, 1, 2, 3):
        raise ValueError("Invalid ruling attention")
    for ev in rec.get("rests_on") or []:
        if any(isinstance(v, (dict, list)) for v in ev.values()):
            raise ValueError("Invalid evidence scalar")
        if any(ev.get(k) not in (None, 0, 1, False, True) for k in ("current", "verified")):
            raise ValueError("Invalid evidence boolean")
    return rec


def _prepare(gen):
    from memory import formats
    good, errors, ids = [], [], set()
    gen["omitted_active_cards"] = []
    for path, blob in gen["paths"].items():
        if not path.startswith(gen["root"] + "/") or not path.endswith(".md"):
            continue
        raw = gen["blobs"][blob]
        rec = None
        try:
            rec = formats.parse_ruling_file(raw.decode("utf-8"))
            _validated(rec)
            if rec["id"] in ids:
                raise ValueError("Duplicate ruling identity")
            ids.add(rec["id"])
            good.append((path, blob, rec))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, UnicodeError, yaml.YAMLError) as exc:
            if isinstance(rec, dict) and rec.get("outcome") == "to-dan" and rec.get("state", "active") == "active":
                gen["omitted_active_cards"].append(path)
            errors.append((path, blob, rec.get("id") if isinstance(rec, dict) else None,
                           str(exc), hashlib.sha256(raw).hexdigest()))
    return good, errors


def _import_run(desk, tx, run_id, generation, at):
    bundle = generation["runs"].get(run_id)
    rec = bundle["run"] if bundle else {}
    state = rec.get("state") or "imported_orphan"
    if state not in ("starting", "running", "finished", "failed", "withdrawn", "none accepted", "abandoned", "imported_orphan"):
        state = "abandoned"
    creator = rec.get("creator_pid")
    ticks = rec.get("creator_start_ticks")
    if state == "starting" and not process_alive(creator, ticks):
        state = "abandoned"
    offer = rec.get("offer") or {}
    desk.create_run(run_id, rec.get("desk"), rec.get("batch"), state=state,
                    desk_session=rec.get("desk_session") or rec.get("session"),
                    proxy_session=rec.get("proxy_session"), proxy_round=rec.get("proxy_round") or 0,
                    proxy_round_completed=rec.get("proxy_round_completed") or 0, offer=offer,
                    offer_accepted_at_ms=rec.get("offer_accepted_at_ms"), first_input_uuid=rec.get("first_input_uuid"),
                    creator_pid=creator, creator_start_ticks=ticks, mode_by_program=rec.get("mode_by_program"),
                    why=rec.get("why"), now_ms=_ms(rec.get("started_at")) or at)
    explain = rec.get("explain") or {}
    tx.execute("UPDATE desk_runs SET finished_at_ms=?, explain_enrolled_at_ms=?, explain_done_at_ms=? WHERE run_id=?",
               (_ms(rec.get("finished_at")), _ms(rec.get("explain_enrolled_at") or explain.get("enrolled_at")),
                _ms(rec.get("explain_done_at") or explain.get("done_at")), run_id))
    source_items = {i["ref"]: i for i in ((bundle or {}).get("batch") or {}).get("items", [])}
    for item in rec.get("items", []):
        ref = item["ref"]
        source = {**source_items.get(ref, {}), **item}
        _insert(tx, "desk_run_items", dict(run_id=run_id, item_ref=ref, inbox_n=source.get("inbox_n"),
            program_ap=source.get("program"), sender=source.get("sender"), reply_address=source.get("reply_address"),
            asked_at_ms=_ms(source.get("at")), accepted=int(item.get("accepted", True)),
            unaccepted_why=item.get("why"), item_payload_json=_json(source)))


def _import_ruling(desk, tx, path, blob, p, gen, at):
    rid, item, written = p["id"], p["item"], p["written"]
    run_id, ref = written.get("run") or "imported:" + rid, item.get("ref") or "imported:" + rid
    if not tx.execute("SELECT 1 FROM desk_runs WHERE run_id=?", (run_id,)).fetchone():
        _import_run(desk, tx, run_id, gen, at)
    if not tx.execute("SELECT 1 FROM desk_run_items WHERE run_id=? AND item_ref=?", (run_id, ref)).fetchone():
        _insert(tx, "desk_run_items", dict(run_id=run_id, item_ref=ref, inbox_n=item.get("inbox_n"),
            program_ap=item.get("program"), sender=item.get("from"), item_payload_json=_json(item)))
    when = _ms(written.get("at")) or at
    day = datetime.fromtimestamp(when / 1000, timezone.utc).strftime("%Y-%m-%d")
    report, sent, fate = p.get("report") or {}, p.get("sent") or {}, p.get("fate") or {}
    seq = tx.execute("SELECT value FROM desk_counters WHERE key='ruling_seq'").fetchone()[0] + 1
    dstate = sent.get("state") or "none"
    if dstate not in ("none", "pending", "claimed", "dispatched", "delivered", "logged", "failed", "uncertain",
                      "queued", "sending", "superseded", "resolved_legacy"):
        dstate = "uncertain"
    _insert(tx, "desk_rulings", dict(ruling_id=rid, run_id=run_id, item_ref=ref, inbox_n=item.get("inbox_n"),
        program_ap=item.get("program"), outcome=p["outcome"], state=p.get("state", "active"), authority_actor="legacy_fate"
        if any(fate.get(k) for k in ("answered_by", "confirmed_by", "overruled_by", "wiped")) else "desk",
        bar_json=_json(p.get("bar")), bar_met=p.get("bar_met"), undoable=p.get("undoable"),
        show_dan=p.get("show_dan"), attention=p.get("attention"), desk_label=written.get("desk"),
        written_by=written.get("by"), written_at_ms=when, written_day=day, delivery_state=dstate, legacy_imported=1,
        report_id=report.get("id"), report_folder=report.get("folder"), report_opened_at_ms=_ms(report.get("opened_at")),
        report_writer=report.get("writer"), report_error=report.get("error"), updated_seq=seq, updated_at_ms=when))
    _insert(tx, "desk_ruling_bodies", dict(ruling_id=rid, title=p.get("title"), question=p.get("question"),
        ruling_text=p.get("ruling"), recommend=p.get("recommend"), waiting_json=_json(p.get("waiting", {})),
        gate1_json=_json(p.get("gate1", {})), grill_json=_json(p.get("grill", {})), see_also_json=_json(p.get("see_also", [])),
        item_meta_json=_json(item), extra_json=_json({k: v for k, v in p.items() if k not in (
            "notes", "rests_on", "item", "written", "report", "title", "question", "ruling", "recommend")}),
        legacy_git_path=path, legacy_git_blob=blob, legacy_git_commit=gen["commits"].get(path)))
    for i, note in enumerate(p.get("notes") or [], 1):
        _insert(tx, "desk_ruling_notes", dict(ruling_id=rid, note_n=note.get("n", i), basis=note["basis"],
            load_bearing=int(note.get("load_bearing") or False),
            **{k: note.get(k) for k in ("level", "q", "a", "quote", "ref", "date_text", "pointer", "checked_at")}))
    for i, ev in enumerate(p.get("rests_on") or [], 1):
        _insert(tx, "desk_ruling_evidence", dict(ruling_id=rid, seq=i, **{k: ev.get(k) for k in (
            "ref", "level", "effective_level", "climbs_to", "said_at", "age_days", "current", "verified")}))
    for i, (key, command, state) in enumerate((("answered_by", "close", "answered"), ("confirmed_by", "confirm", "confirmed"),
                                             ("overruled_by", "overrule", "overruled"), ("wiped", "wipe", "wiped")), 1):
        if fate.get(key):
            _insert(tx, "desk_ruling_fates", dict(ruling_id=rid, fate_seq=i, command=command, new_state=state,
                actor_kind="legacy_fate", by_turn=str(fate[key]), note=fate.get("note"), at_ms=when))
    tx.execute("UPDATE desk_run_items SET ruling_id=? WHERE run_id=? AND item_ref=?"
               " AND (ruling_id IS NULL OR ? != 'wiped')", (rid, run_id, ref, p.get("state", "active")))
    kind = ("ruling_to_program" if p["outcome"] in ("settled", "going-ahead", "decided", "returned")
            else "ruling_to_manager" if p["outcome"] == "to-manager" else None)
    if kind and sent.get("to"):
        key = "ruling:" + rid
        target = sent["to"]
        d = desk._new_delivery(tx, key, run_id, rid, kind,
            {"target_address": target, "message_text": "", "voice_label": sent.get("label")}, at)
        tx.execute("UPDATE desk_deliveries SET state=?, legacy_imported=1, receipt_text=?, settled_at_ms=?"
                   " WHERE delivery_key=?", (dstate if dstate != "none" else "logged", sent.get("receipt"),
                                            _ms(sent.get("at")), key))
        tx.execute("UPDATE desk_rulings SET delivery_key=? WHERE ruling_id=?", (key, rid))
    desk._advance_ruling(tx, rid, when)


def _import_request(desk, tx, rec, at):
    p, d = _mapping(rec.get("payload")), _delivery(rec)
    if rec.get("delivery") is None or rec.get("kind") != "rule":
        return None
    rid = p.get("ruling_id")
    ruling = tx.execute("SELECT * FROM desk_rulings WHERE ruling_id=?", (rid,)).fetchone()
    if ruling is None:
        raise CutoverBlocked("Desk S10 request has no imported ruling: " + str(rec.get("id")))
    key, run_id = "ruling:" + rid, ruling["run_id"]
    kind = "ruling_to_manager" if ruling["outcome"] == "to-manager" else "ruling_to_program"
    effective = ruling["state"] in (("active",) if kind == "ruling_to_manager" else ("active", "confirmed"))
    target = _target(rec)
    state, legacy, native, diagnostic = _delivery_class(rec, effective)
    if not target:
        target, state, legacy, diagnostic = "unresolved:legacy:" + rec["id"], "uncertain", 1, "legacy_s10_ambiguous_target"
    route = "standing_role" if is_old_standing_role(rec) and kind == "ruling_to_program" else "direct_steer"
    dispatch, receipt, claim = _mapping(d.get("dispatched")), _mapping(d.get("receipt")), _mapping(d.get("claim"))
    message = p.get("composed_message") or d.get("message_text") or ""
    tx.execute("DELETE FROM desk_deliveries WHERE delivery_key=?", (key,))
    desk._new_delivery(tx, key, run_id, rid, kind, {"target_address": target, "message_text": message,
        "voice_label": p.get("desk"), "route_kind": route, "message_sha256": dispatch.get("message_sha256")}, at)
    tx.execute("UPDATE desk_deliveries SET state=?, legacy_imported=?, s10_request_id=?, delivery_native_state=?,"
        " dispatched_session=?, dispatched_backend=?, dispatched_message_id=?,"
        " message_sha256=COALESCE(?,message_sha256), receipt_text=?, last_error=?,"
        " claim_pid=?, claim_start_ticks=?, claim_unit=?, first_claimed_at_ms=?, claimed_at_ms=?,"
        " reconcile_checks=?, next_retry_at_ms=?, settled_at_ms=? WHERE delivery_key=?",
        (state, legacy, rec["id"], native, dispatch.get("conversation"), dispatch.get("backend"), dispatch.get("message_id"),
         dispatch.get("message_sha256"), receipt.get("output"), diagnostic, claim.get("pid"),
         str(claim["start_time"]) if claim.get("start_time") is not None else None, claim.get("unit"),
         int(claim["claimed_at"] * 1000) if claim.get("claimed_at") is not None else None,
         int(claim["claimed_at"] * 1000) if claim.get("claimed_at") is not None else None,
         d.get("reconcile_checks") or 0, at if state == "failed" and not legacy else None,
         _ms(receipt.get("at")), key))
    tx.execute("UPDATE desk_rulings SET delivery_key=?, delivery_state=? WHERE ruling_id=?", (key, state, rid))
    desk._advance_ruling(tx, rid, at)
    return diagnostic


def _run_receipts(tx, gen):
    """A final S10 receipt may have reached run.json before its receipts Git request was drained."""
    for run_id, bundle in gen["runs"].items():
        for item in bundle["run"].get("items", []):
            rid, sent = item.get("ruling"), item.get("sent")
            if not rid or sent not in ("delivered", "queued", "logged", "failed", "uncertain"):
                continue
            key = "ruling:" + rid
            dispatch = item.get("dispatched") or {}
            tx.execute("UPDATE desk_deliveries SET state=?, legacy_imported=1, receipt_text=COALESCE(?,receipt_text),"
                " dispatched_session=COALESCE(?,dispatched_session), dispatched_backend=COALESCE(?,dispatched_backend),"
                " dispatched_message_id=COALESCE(?,dispatched_message_id), message_sha256=COALESCE(?,message_sha256)"
                " WHERE delivery_key=?", (sent, item.get("receipt"), dispatch.get("conversation"), dispatch.get("backend"),
                    dispatch.get("message_id"), dispatch.get("message_sha256"), key))
            tx.execute("UPDATE desk_rulings SET delivery_state=? WHERE ruling_id=?", (sent, rid))


def _run_notices(desk, tx, gen, good, at):
    """Keep historical notice receipts out of automatic sends, including an unbound interrupted notice."""
    from memory import desk_records
    for run_id, bundle in gen["runs"].items():
        run = bundle["run"]
        if run.get("state") != "finished":
            continue
        mine = [p for _, _, p in good if p["written"].get("run") == run_id]
        cards = [p for p in mine if p["outcome"] == "to-dan" and p.get("state", "active") == "active"]
        shown = [p for p in mine if p.get("show_dan") and p["outcome"] not in ("to-dan", "to-manager")
                 and p.get("state", "active") in ("active", "confirmed")]
        receipt = run.get("card_notice")
        if not cards and not shown and not receipt:
            continue
        key = "notice:" + run_id
        message = desk_records.card_notice(run, cards, sum(p["outcome"] in desk_records.WITHOUT_DAN for p in mine), shown)
        desk._new_delivery(tx, key, run_id, None, "card_notice",
                           {"message_text": message, "voice_label": run.get("desk")}, at)
        native = (receipt or {}).get("state")
        target = native if native in ("delivered", "queued", "logged") else "uncertain"
        tx.execute("UPDATE desk_deliveries SET state=?, delivery_native_state=?, legacy_imported=1,"
                   " receipt_text=?, last_error=? WHERE delivery_key=?",
                   (target, native, (receipt or {}).get("output"),
                    "legacy_unbound_card_notice" if target == "uncertain" else None, key))
        tx.execute("UPDATE desk_runs SET card_notice_delivery_key=? WHERE run_id=?", (key, run_id))


def _rebuild(desk, gen, good, errors, run_id, at, flip):
    """Phase 2 replacement is permitted only before authority; preserve the schema's one store identity."""
    from memory import formats, desk_records
    with desk.store.write("desk") as tx:
        for table in ("desk_ruling_fates", "desk_ruling_evidence", "desk_ruling_notes", "desk_ruling_bodies",
                      "desk_deliveries", "desk_rulings", "desk_run_items", "desk_runs", "desk_modes",
                      "desk_import_errors", "desk_seq_log"):
            tx.execute(f"DELETE FROM {table}")
        tx.execute("DELETE FROM desk_counters WHERE key != 'store_id'")
        _counter(tx, "ruling_seq", 0, "0" * 64, at)
        _counter(tx, "ruling_chain_hash", 0, "0" * 64, at)
        _counter(tx, "cutover_state", 0, "importing" if flip else "pre_cutover", at)
        _counter(tx, "cutover_phase", 2 if flip else 0, "phase2_staging" if flip else "pre_cutover", at)
        _counter(tx, "cutover_run_id", 0, run_id, at)
        _counter(tx, "import_nexus_head", 0, gen["head"], at)
        source_paths = {p[len(gen["root"]):]: b for p, b in gen["paths"].items() if p.startswith(gen["root"] + "/")}
        _counter(tx, "import_rulings_manifest", 0, _json(source_paths), at)
        _counter(tx, "import_rulings_tree", 0, gen["tree"], at)
        modes_path = ARCHIVE_MODES if gen["archived"] else MODES
        _counter(tx, "import_modes_blob", 0, gen["paths"].get(modes_path), at)
        modes = formats.read_modes(gen["blobs"][gen["paths"][modes_path]].decode()) if modes_path in gen["paths"] else desk_records.DEFAULT_MODES
        for scope, mode in [("default", modes["default"]), *modes.get("programs", {}).items()]:
            desk.set_mode(scope, bar=mode["bar"], grill_mode=mode["grill"], set_by=mode.get("set_by"), now_ms=at)
        for name in gen["runs"]:
            _import_run(desk, tx, name, gen, at)
        for path, blob, p in good:
            _import_ruling(desk, tx, path, blob, p, gen, at)
        _run_receipts(tx, gen)
        _run_notices(desk, tx, gen, good, at)
        # Receipt projection is part of this generation and must be included in its witness head.
        for row in tx.execute("SELECT ruling_id FROM desk_rulings").fetchall():
            desk._advance_ruling(tx, row[0], at)
        for path, blob, rid, error, sha in errors:
            _insert(tx, "desk_import_errors", dict(import_run_id=run_id, source_path=path, source_blob=blob,
                ruling_id=rid, error=error, raw_bytes_sha256=sha, recorded_at_ms=at))
        for path, rec in gen["requests"]:
            if rec.get("state") == "delivering":
                claim = _mapping(_delivery(rec).get("claim"))
                if process_alive(claim.get("pid"), claim.get("start_time")):
                    raise CutoverBlocked("Live Desk S10 deliverer: " + str(rec.get("id")))
            diagnostic = _import_request(desk, tx, rec, at)
            if diagnostic:
                _insert(tx, "desk_import_errors", dict(import_run_id=run_id, source_path="requests/active/" + path.name,
                    ruling_id=(rec.get("payload") or {}).get("ruling_id"), error=diagnostic, recorded_at_ms=at))
        # Every source counter survives above the maxima it previously allocated.
        counters = gen["counters"]
        for key, value in counters.items():
            if isinstance(value, int) and key not in ("ruling_seq", "cutover_state", "cutover_phase", "store_id"):
                normalized = "desk_label" if key == "desk" else key
                _counter(tx, normalized, value, None, at)
        for _, _, p in good:
            _, day, n = p["id"].split("-")
            key, value = "DR-" + day, int(n)
            old = tx.execute("SELECT value FROM desk_counters WHERE key=?", (key,)).fetchone()
            _counter(tx, key, max(old[0] if old else 0, value), None, at)
        label_max = max([int(m.group(1)) for _, _, p in good
                         if (m := re.fullmatch(r"Desk-(\d+)", str(p["written"].get("desk") or "")))] + [0])
        old = tx.execute("SELECT value FROM desk_counters WHERE key='desk_label'").fetchone()
        _counter(tx, "desk_label", max(label_max, old[0] if old else 0), None, at)
        tx.execute("UPDATE desk_runs SET explain_done_at_ms=? WHERE explain_enrolled_at_ms IS NOT NULL"
                   " AND NOT EXISTS (SELECT 1 FROM desk_rulings r WHERE r.run_id=desk_runs.run_id"
                   " AND r.outcome='to-dan' AND r.state='active' AND r.report_id IS NULL)", (at,))
        tx.execute("UPDATE desk_runs SET state='abandoned', why='Legacy run ended with unruled accepted items'"
                   " WHERE state IN ('starting','running') AND EXISTS (SELECT 1 FROM desk_run_items i"
                   " WHERE i.run_id=desk_runs.run_id AND i.accepted=1 AND i.ruling_id IS NULL)")
        manifest = [{"name": path.name, "id": rec["id"]} for path, rec in gen["requests"]]
        _counter(tx, "cutover_requests", len(manifest), _json(manifest), at)
        total = sum(p.endswith(".md") and p.startswith(gen["root"] + "/") for p in gen["paths"])
        count = tx.execute("SELECT COUNT(*) FROM desk_rulings").fetchone()[0]
        if count + len(errors) != total:
            raise CutoverBlocked("Ruling census does not cover the frozen generation")
        expected_cards = {p["id"] for _, _, p in good if p["outcome"] == "to-dan" and p.get("state", "active") == "active"}
        actual_cards = {r[0] for r in tx.execute("SELECT ruling_id FROM desk_rulings WHERE outcome='to-dan' AND state='active'")}
        if expected_cards != actual_cards:
            raise CutoverBlocked("Active to-Dan card census differs")
        if flip and gen["omitted_active_cards"]:
            raise CutoverBlocked("Active to-Dan cards cannot be omitted: " + ", ".join(gen["omitted_active_cards"]))


def _archive(repo, gen):
    if gen["archived"]:
        return gen["archive_commit"]
    # Git moves are one archive commit, never per ruling. Empty source generations need no archive commit.
    moves = []
    if any(p.startswith(RULINGS + "/") for p in gen["paths"]):
        (repo.path / "memory/archive").mkdir(parents=True, exist_ok=True)
        _git(repo, "mv", RULINGS, ARCHIVE)
        moves += [RULINGS, ARCHIVE]
    if MODES in gen["paths"]:
        (repo.path / "memory/archive").mkdir(parents=True, exist_ok=True)
        _git(repo, "mv", MODES, ARCHIVE_MODES)
        moves += [MODES, ARCHIVE_MODES]
    if moves:
        _git(repo, "-c", "gc.auto=0", "commit", "-m", "Archive pre-database Desk rulings and modes", "--", *moves)
    commit = _git(repo, "rev-parse", "HEAD").decode().strip()
    if gen["tree"] and _git(repo, "rev-parse", commit + ":" + ARCHIVE).decode().strip() != gen["tree"]:
        raise CutoverBlocked("Archived ruling tree differs from the pinned imported generation")
    mode_blob = gen["paths"].get(MODES)
    if mode_blob and _git(repo, "rev-parse", commit + ":" + ARCHIVE_MODES).decode().strip() != mode_blob:
        raise CutoverBlocked("Archived modes differ from the pinned imported generation")
    return commit


def _move_requests(state, manifest, run_id):
    from memory.gitwriter import _write_json_atomic
    moved = 0
    for entry in manifest:
        source, dest = state / "requests/active" / entry["name"], state / "requests/done" / entry["name"]
        if source.exists():
            rec = _read_json(source)
            if rec.get("id") != entry["id"] or rec.get("kind") not in DESK_KINDS:
                raise CutoverBlocked("Phase 4 request identity changed: " + entry["name"])
            rec["migrated_to_desk_db"] = run_id
            _write_json_atomic(source, rec, fsync=True)
            os.replace(source, dest)
            moved += 1
        elif not dest.exists() or _read_json(dest).get("migrated_to_desk_db") != run_id:
            raise CutoverBlocked("Phase 4 request disappeared: " + entry["name"])
    return moved


def import_from_path(cfg, *, flip=False, dry_run=False):
    """CLI connection acquisition stays inside the engine, before the importer's own schema and preflight timing."""
    from ..store import Store
    with (Store.reader() if dry_run else Store.open()) as store:
        return import_legacy(store, cfg, flip=flip, dry_run=dry_run)


# @beacon[
#   id=engine-desk@import_legacy,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,
#   kind=ast,
#   comment=Offline Desk import with real Meta census excluding archived and proved idle historical Desk/proxy rows while blocking busy live-phase unproved or active-run-owned seats including closed proxies; unreadable runs fail closed. Require input-bound canonical-launcher witnesses for stamped and unstamped Claude OpenCode and Neon Managers and Manager forks independent of stale Neon placement. Read-only dry runs report exclusions without self-blocking or locks; staging and flip enforce them under the four-lock protocol. Final Phase 2 rebuilds staged data and witnesses from one frozen generation while preserving store_id; archive and resumable request moves precede the live flip. Fresh file opens resolve S10 aliases on a closed-after-use read-only Seats snapshot; absent tenure schemas stay empty and internal errors propagate. Primary Manager sends remain direct; other roles and malformed routes stay uncertain. Post-live reruns are read-only.,
# ]
def import_legacy(store, cfg, *, flip=False, dry_run=False, check_preconditions=True,
                  preflight_checks=None, now_ms=None) -> ImportSummary:
    """Build D-4's import; cfg.desk_manager_transitions carries the optional Step 4 witness mapping.

    Dry runs report census without enforcing writer exclusion or taking locks. A witness value names the
    exact Meta last_input and the canonical unpinned launcher confirmed for that session by the operator.
    """
    from oc_export_git import Repo
    at, state = _now(now_ms), Path(cfg["state_dir"])
    manager_transitions = cfg.get("desk_manager_transitions")
    if manager_transitions is not None and not isinstance(manager_transitions, dict):
        raise ValueError("Manager transitions must be a mapping keyed by session ID")
    counters = _counters(store)
    live = counters.get("cutover_state", {})
    if (live.get("value"), live.get("text_value")) == (PROTOCOL_VERSION, "live"):
        return ImportSummary(already_live=True, phase="live", dry_run=dry_run)
    repo = Repo(Path(cfg["nexus_data"]))
    preflight = None
    # A failing census does not even create lock scaffolding, a schema or source files.
    if check_preconditions:
        preflight = _preflight(store, state, preflight_checks, dry_run=dry_run,
                               manager_transitions=manager_transitions)
    with ExitStack() as stack:
        if not dry_run and (flip or check_preconditions):
            stack.enter_context(_locks(repo, state))
            if check_preconditions:
                _preflight(store, state, preflight_checks, manager_transitions=manager_transitions)
        counters = _counters(store)
        live = counters.get("cutover_state", {})
        if (live.get("value"), live.get("text_value")) == (PROTOCOL_VERSION, "live"):
            return ImportSummary(already_live=True, phase="live", dry_run=dry_run)
        phase = counters.get("cutover_phase", {}).get("text_value", "pre_cutover")
        run_id = counters.get("cutover_run_id", {}).get("text_value")
        gen, good, errors = None, [], []
        if phase != "phase4_moving":
            gen = _generation(repo, state, request_errors=(preflight or {}).get("malformed_requests", [])
                              if dry_run else None)
            if gen["archived"] and counters.get("import_rulings_tree", {}).get("text_value"):
                if counters["import_rulings_tree"]["text_value"] != gen["tree"]:
                    raise CutoverBlocked("Already archived ruling tree does not match the previous import")
                if counters.get("import_modes_blob", {}).get("text_value") != gen["paths"].get(ARCHIVE_MODES):
                    raise CutoverBlocked("Already archived modes do not match the previous import")
            good, errors = _prepare(gen)
            total = len(good) + len(errors)
            if not dry_run and any(rec.get("state") == "pending" for _, rec in gen["requests"]):
                raise CutoverBlocked("Pending Desk S10 request in frozen generation")
            if dry_run:
                return ImportSummary(imported_rulings=len(good), import_errors=len(errors), total_md=total,
                                     pinned_head=gen["head"], dry_run=True, preflight=preflight)
            _resolve_old_routes(store, gen)
            desk, run_id = Desk(store), str(uuid.uuid4())
            if flip:
                with store.write("desk") as tx:
                    _counter(tx, "cutover_state", 0, "importing", at)
                    _counter(tx, "cutover_phase", 2, "phase2_staging", at)
            _rebuild(desk, gen, good, errors, run_id, at, flip)
            if not flip:
                return ImportSummary(run_id, len(good), len(errors), total,
                    len(store.read("SELECT delivery_key FROM desk_deliveries")), pinned_head=gen["head"])
            archive_commit = _archive(repo, gen)
            with store.write("desk") as tx:
                _counter(tx, "cutover_phase", 3, "phase3_archived", at)
                _counter(tx, "archive_commit", 0, archive_commit, at)
            # This marker is the sole authority to skip the final-generation rebuild after a crash.
            with store.write("desk") as tx:
                _counter(tx, "cutover_phase", 4, "phase4_moving", at)
                _counter(tx, "cutover_run_id", 4, run_id, at)
        elif dry_run or not flip:
            return ImportSummary(import_run_id=run_id, phase=phase, dry_run=dry_run)
        counters = _counters(store)
        manifest = json.loads(counters["cutover_requests"]["text_value"])
        moved = _move_requests(state, manifest, run_id)
        if _requests(state):
            raise CutoverBlocked("Desk requests remain active after Phase 4")
        with store.write("desk") as tx:
            _counter(tx, "cutover_state", PROTOCOL_VERSION, "live", at)
            _counter(tx, "cutover_phase", 5, "live", at)
        for row in store.read("SELECT * FROM desk_deliveries WHERE state='uncertain'"):
            delivery_alert(store, "desk:uncertain-delivery:" + row["delivery_key"], "uncertain_delivery",
                           {"delivery_key": row["delivery_key"], "detail": row["last_error"]}, at)
        return ImportSummary(run_id, len(good) if gen else len(store.read("SELECT ruling_id FROM desk_rulings")),
            len(errors), len(good) + len(errors) if gen else 0, len(store.read("SELECT delivery_key FROM desk_deliveries")),
            moved, counters["import_nexus_head"]["text_value"], counters["archive_commit"]["text_value"], "live")
