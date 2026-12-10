"""Unit D-2 acceptance contract, owned by TEST_AUTHOR and read-only to implementers.

Contract: [ap:T938KJ] rev 2.8, [ap:3TBSI8] rev 9, B2, [ap:FJZJ5K] rev 4 and LG-38.
The joined production base is tree 75dcc026c560560b7bfd6d7fcba2779d9225d95b.
Tests derive from that contract, never the reverse. All fixtures are local and private.
The Conductor's continuation classifies readme seeding as an inherited baseline red;
it must not be made green by restoring the retired open-card helper in a fixture.
"""
from __future__ import annotations

import ast
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

import oc_desk
import oc_engine
import oc_export
from engine.desk import Desk, DeliverySeam, import_legacy, sweep
from engine.door import Door, Native
from engine.seats import Seats, queue
from engine import store as engine_store
from memory import desk_records as records, formats, gitwriter, seats as memory_seats, store as memory_store, units
from memory.gitwriter import MemoryWriter
from oc_export_git import Repo, proc_start_time

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
PROGRAM = "[ap:D2TEST]"
SESSION = "cc-11111111-2222-4333-8444-555555555555"
RUN = "DK-20261209-120000"
REF = "h:claude:cc-d2-fixture#11111111-2222¶0"
WORDS = "Use one database authority and recover the current state."


def _json_file(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def _commit_files(repo, files, message="Create an isolated acceptance fixture."):
    for name, content in files.items():
        repo.write(name, content.encode("utf-8") if isinstance(content, str) else content)
    repo.add(list(files))
    repo.commit(message)


def _counter(desk, key, value, text=None, at=None):
    with desk.store.write("desk") as tx:
        tx.execute(
            "INSERT INTO desk_counters VALUES (?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
            "value=excluded.value,text_value=excluded.text_value,updated_at_ms=excluded.updated_at_ms",
            (key, value, text, int(time.time() * 1000) if at is None else at),
        )


def _live(desk):
    _counter(desk, "cutover_state", 1, "live")


def _rows(desk, table, where="", args=()):
    return [dict(row) for row in desk.store.read("SELECT * FROM " + table + where, args)]


def _delivery(env, key):
    rows = _rows(env.desk, "desk_deliveries", " WHERE delivery_key=?", (key,))
    return rows[0] if rows else None


def _run_row(env, run=RUN):
    rows = _rows(env.desk, "desk_runs", " WHERE run_id=?", (run,))
    return rows[0] if rows else None


def _snapshot(desk):
    tables = desk.store.read(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'desk_%' ORDER BY name"
    )
    return {row[0]: sorted(json.dumps(r, sort_keys=True) for r in _rows(desk, row[0]))
            for row in tables}


def _draft(ref="B0001.1", outcome="decided", *, shown=False):
    return {
        "item": ref, "outcome": outcome, "title": "One database authority",
        "question": "Use the current database state?", "waiting": {"what": "the ruling", "critical": False},
        "gate1": {"hard_to_reverse": False, "surprising_without_context": False,
                  "real_tradeoff": False, "why": "A bounded reversible decision."},
        "undoable": True, "ruling": "Use the database state.",
        "recommend": "Use the database state." if outcome in records.CARDS else None,
        "show_dan": shown,
        "notes": [{"n": 1, "basis": "quoted", "load_bearing": True, "q": "What did Dan say?",
                   "a": "Use one authority.", "ref": REF, "quote": WORDS}],
        "grill": {"used": False, "rounds": 0}, "see_also": [PROGRAM],
    }


def _seed_run(env, refs=("B0001.1",), *, run=RUN, offer=None, state="running"):
    items = [{"ref": ref, "program": PROGRAM, "sender": "Fixture Conductor", "inbox_n": i,
              "text": "Use the current state?", "at": records.iso(env.now)}
             for i, ref in enumerate(refs, 1)]
    env.desk.create_run(
        run, "Desk-001", "B0001", items, state=state, desk_session=SESSION,
        offer=offer, now_ms=env.now,
    )
    return items


def _issue(env, outcome="decided", *, ref="B0001.1", run=RUN, shown=False, standing=False):
    draft = _draft(ref, outcome, shown=shown)
    evaluation = records.evaluate({**draft, "program": PROGRAM}, env.index, {"now_ms": env.now})
    assert evaluation.allowed, evaluation.reasons
    item = {"ref": ref, "program": PROGRAM, "sender": "Fixture Conductor", "at": records.iso(env.now)}
    payload = records.build_ruling(
        draft, evaluation, item, ruling_id="allocated by Desk", desk="Desk-001", run=run,
        session=SESSION, now=env.now, to="program:" + PROGRAM, label="Desk-001",
    )
    return env.desk.commit_ruling(
        run, ref, payload,
        delivery={"target_address": "role:allocator" if standing else
                  "role:primary" if outcome == "to-manager" else "program:" + PROGRAM,
                  "voice_label": "Desk-001", "message_text": records.compose_message(payload)},
        now_ms=env.now,
    )


def _notice(env, *, shown=False, mixed=False):
    refs = ("B0001.1", "B0001.2") if mixed else ("B0001.1",)
    _seed_run(env, refs)
    first, _, _ = _issue(env, "decided" if shown else "to-dan", shown=shown)
    second = _issue(env, ref="B0001.2", shown=True)[0] if mixed else None
    run, notice = env.desk.finish_run(
        RUN, card_notice_payload={"message_text": "A notice for cards or shown information."}, now_ms=env.now,
    )
    assert run["state"] == "finished" and notice["kind"] == "card_notice"
    return first, second, notice


class _NativeBoundary:
    """A local runtime adapter; Door, Seats and their durable guards remain the real implementations."""

    def __init__(self):
        self.backend = "claude"
        self.messages, self.sends = {}, []
        self.next_id = 0

    def mint(self):
        self.next_id += 1
        return "d2-native-" + str(self.next_id)

    def send(self, session, message, *, message_id, stamp, when):
        self.sends.append((session, message_id, message))
        self.messages[(session, message_id)] = message
        return self.look(session, message_id)

    def look(self, session, message_id):
        text = self.messages.get((session, message_id))
        return None if text is None else Native("delivered", "Exact fixture receipt.", text)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Only resource locations and external effects are substituted, never Desk or DeliverySeam behavior."""
    assert not str(tmp_path.resolve()).startswith("/mnt/"), "The project runner must supply an ext4 tmp_path."
    path = tmp_path / "desk-test.sqlite3"
    desk = Desk.open(path)
    repo = Repo(tmp_path / "nexus")
    repo.init()
    state = tmp_path / "memory-state"
    state.mkdir()
    now = int(time.time() * 1000)
    index = memory_store.open_index(tmp_path / "index.sqlite3")
    index.upsert_doc(
        {"key": REF.rsplit("¶", 1)[0], "level": 1, "kind": "turn", "author": "dan",
         "session": "Manager-Session-fixture", "event_ts": now, "state": None},
        [{"class": "said", "text": WORDS}],
    )
    index.commit()
    cfg = {
        "nexus_data": str(repo.path), "state_dir": str(state), "cache_dir": str(tmp_path / "cache"),
        "index_path": str(tmp_path / "index.sqlite3"), "fresh_days": 30,
        "workflowy": {"permission_page": "[ap:9CZAZP]", "working_parent": "[ap:D2WORK]"},
        "seats": {"desk": {"model": "fixture/desk", "effort": "high", "context_target": 0.6},
                  "proxy": {"model": "fixture/proxy", "effort": "high", "context_target": 0.6}},
        "desk_reports": {"dock": "[ap:D2DOCK]", "writer": "fixture-writer",
                         "for": ["to-dan", "show_dan"]},
    }
    e = SimpleNamespace(root=tmp_path, path=path, desk=desk, repo=repo, state=state, index=index,
                        cfg=cfg, now=now, sends=[], spawns=[], starts=[], briefs=[], report_starts=[],
                        caller={"category": "terminal", "run": None, "labels": {},
                                "identity": {"label": "Fixture operator", "conversation": "cc-d2-operator"}})
    monkeypatch.setattr(engine_store, "default_path", lambda: path)
    monkeypatch.setattr(oc_desk.config, "load", lambda: cfg)
    monkeypatch.setattr(memory_seats, "caller_details", lambda: deepcopy(e.caller))
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda *_: "Local conversation fixture.")
    monkeypatch.setenv("OC_MEMORY_STATE_DIR", str(state))
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(tmp_path / "export-settings.json"))

    def start_seat(kind, directory, first, **kwargs):
        session = kwargs.get("new_execution_id", lambda: SESSION)()
        text = first(session) if callable(first) else first
        e.starts.append((kind, Path(directory), text, kwargs))
        return {"execution_id": session}

    import oc_usage_wake
    import oc_steer
    import oc_seat
    import memory.l1_history
    import engine.desk.delivery as delivery_module
    import phone_links_server
    e.native = _NativeBoundary()

    def seat_transport(store):
        return Seats(store, door=Door(store, {"claude": e.native, "opencode": e.native}))

    def spawn(argv, **kwargs):
        e.spawns.append((list(argv), kwargs))
        return SimpleNamespace(pid=99999999)

    async def steer_transport(args):
        text = Path(args.file).read_text(encoding="utf-8")
        mid = "direct-" + str(len(e.sends) + 1)
        hook = getattr(args, "on_dispatch", None)
        if hook is not None:
            hook({"conversation": SESSION, "backend": "claude", "message_id": mid,
                  "message_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
            bound = desk.store.read(
                "SELECT state FROM desk_deliveries WHERE dispatched_message_id=?", (mid,)
            )
            if bound:
                assert bound[0][0] == "dispatched", "Dispatch must bind durably before the external send."
        e.sends.append((args, text))
        e.native.messages[(SESSION, mid)] = text
        print("delivered")
        return 0

    def wait_proxy(session, *, result_text=None, **kwargs):
        if result_text is not None:
            result_text.append(formats._dump({"answers": [{"n": 1, "status": "none", "leads": []}]}))
        return 0

    def report_door(argv, brief, fds=()):
        import oc_receipt
        e.briefs.append(brief)
        ident = "D2RPT1"
        folder = repo.path / "reports" / ident
        start = ["bash", "/fixture/oc_seat.sh", "quick", "--agent", "fixture-writer",
                 "--socket", "[ap:" + ident + "]", "--no-wait"]
        receipt = oc_receipt.build_receipt(
            "ok", socket="[ap:" + ident + "]",
            report={"id": "[ap:" + ident + "]", "folder": str(folder), "start": start},
        )
        return 0, oc_receipt.format_receipt(receipt), ""

    def report_start(argv):
        import oc_receipt
        e.report_starts.append(list(argv))
        return 0, oc_receipt.format_receipt(
            oc_receipt.build_receipt("ok", session="ses_d2report", socket="[ap:D2RPT1]",
                                    agent="fixture-writer", allocation="created", ignited=True)), ""

    monkeypatch.setattr(memory_seats, "start_seat", start_seat)
    monkeypatch.setattr(memory_seats, "new_input_ids", lambda *_: (SESSION, "fixture-first-input"))
    monkeypatch.setattr(oc_usage_wake, "_SPAWN", spawn)
    monkeypatch.setattr(oc_steer, "run", steer_transport)
    monkeypatch.setattr(oc_seat, "wait_any", wait_proxy)
    monkeypatch.setattr(memory.l1_history, "live_turns", lambda *a, **k: [])
    monkeypatch.setattr(delivery_module, "Seats", seat_transport)
    monkeypatch.setattr(Door, "_adapter", lambda self, session: e.native)
    monkeypatch.setattr(oc_desk, "explain_door", report_door)
    monkeypatch.setattr(oc_desk, "explain_start", report_start)
    monkeypatch.setattr(oc_desk, "explain_dock_pages", lambda *_: [])
    monkeypatch.setattr(oc_desk, "explain_socket_sessions", lambda *_: [])
    monkeypatch.setattr(oc_desk, "explain_first_input", lambda *_: {"sent": True, "state": "delivered"})
    monkeypatch.setattr(phone_links_server, "address", lambda ident: "https://fixture.invalid/r/" + ident)
    monkeypatch.setattr(oc_desk.claude_crunch, "desk_reports_auto", lambda: True)
    e.batch = _json_file(tmp_path / "batch.json", {
        "format": "desk-batch/1", "batch": "B0001", "source": "hand", "made_at": records.iso(now),
        "items": [{"ref": "B0001.1", "program": PROGRAM, "sender": "Fixture Conductor",
                   "inbox_n": 1, "at": records.iso(now), "text": "Use the database?"}],
    })
    e.draft = tmp_path / "draft.yaml"
    e.draft.write_text(formats._dump(_draft()), encoding="utf-8")
    e.round = tmp_path / "round.yaml"
    e.round.write_text(formats._dump({
        "round": 1, "bar": [1, 2], "program": PROGRAM, "context": "One database.",
        "questions": [{"n": 1, "q": "What did Dan say?", "recommended": "Use one authority."}],
    }), encoding="utf-8")
    yield e
    index.close()
    desk.close()


def _cli(env, *words):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = oc_desk.main(list(words))
        except SystemExit as exc:
            code = exc.code
    text = out.getvalue()
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    return SimpleNamespace(code=code, value=value, out=text, err=err.getvalue())


def _ok(result):
    assert result.code == 0, result.err or result.out
    return result.value


def _observe(monkeypatch, owner, name):
    """Passthrough observation: the contractual method still executes and returns its real result."""
    calls, original = [], getattr(owner, name)

    def observed(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, observed)
    return calls


def _legacy_io(monkeypatch):
    """Record forbidden operational fallback I/O without replacing its implementation."""
    calls = []
    original_read = Path.read_text
    original_glob = Path.glob
    original_iterdir = Path.iterdir
    original_show = Repo.show
    original_git = getattr(oc_desk, "git", None)

    def read(path, *args, **kwargs):
        if path.name in ("run.json", "cards.json", "desk-modes.yaml", "desk-rulings.sqlite3"):
            calls.append(str(path))
        return original_read(path, *args, **kwargs)

    def glob(path, pattern, *args, **kwargs):
        if "run.json" in pattern or "requests/active" in str(path):
            calls.append(str(path / pattern))
        return original_glob(path, pattern, *args, **kwargs)

    def show(repo, path, *args, **kwargs):
        if str(path).startswith("memory/rulings/") or path == "memory/desk-modes.yaml":
            calls.append(str(path))
        return original_show(repo, path, *args, **kwargs)

    def iterdir(path):
        if "requests/active" in path.as_posix():
            calls.append(str(path))
        return original_iterdir(path)

    def git(nexus, *args, **kwargs):
        if any("memory/rulings" in str(arg) or "memory/desk-modes.yaml" in str(arg) for arg in args):
            calls.append("Git read of retired Desk paths")
        return original_git(nexus, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(Path, "glob", glob)
    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(Repo, "show", show)
    if original_git is not None:
        monkeypatch.setattr(oc_desk, "git", git)
    return calls


def _gate_argv(env, command):
    return {
        "run": ["run", "--batch-file", str(env.batch)],
        "rule": ["rule", "--run", RUN, "--file", str(env.draft)],
        "finish": ["finish", "--run", RUN],
        "cards": ["cards", "--open", "--json"],
        "settled": ["settled", "--since", "24h", "--json"],
        "history": ["history", "--json"],
        "status": ["status", "--json"],
        "mode": ["mode", "--show", "--json"],
        "explain": ["explain", "--json"],
        "ask-proxy": ["ask-proxy", "--run", RUN, "--round-file", str(env.round)],
        "resolve-delivery": ["resolve-delivery", "ruling:DR-20261209-001", "--confirm"],
        "deliver": ["deliver", "ruling:DR-20261209-001"],
        **{verb: [verb, "DR-20261209-001"] for verb in ("close", "confirm", "overrule", "wipe")},
    }[command]


# P1: live CLI, B2, LG-38, and retained read protocols.

@pytest.mark.parametrize("protocol", [(0, "pre_cutover"), (0, "live"), (1, "importing"), (2, "live")],
                         ids=["not flipped", "text alone", "not live", "wrong protocol"])
@pytest.mark.parametrize("command", [
    "run", "rule", "finish", "cards", "settled", "history", "status", "mode", "explain",
    "close", "confirm", "overrule", "wipe", "ask-proxy", "resolve-delivery", "deliver",
])
def test_p1_live_commands_require_exact_live_protocol(env, monkeypatch, command, protocol):
    _seed_run(env)
    _counter(env.desk, "cutover_state", *protocol)
    before = _snapshot(env.desk)
    gate = _observe(monkeypatch, Desk, "require_live")
    legacy = _legacy_io(monkeypatch)
    result = _cli(env, *_gate_argv(env, command))
    assert gate, f"P1 {command} did not call the real Desk.require_live: {result.err or result.out}"
    assert result.code == 75, result.err or result.out
    assert _snapshot(env.desk) == before
    assert legacy == [] and env.sends == [] and env.starts == [] and env.spawns == []


def test_p1_deliver_parser_replaces_deliver_request(env):
    result = _cli(env, "deliver", "missing")
    assert result.code == 75, "B2 deliver must parse and reach the pre-flip gate, not parser exit 2."
    with pytest.raises(SystemExit) as error:
        oc_desk.build_parser().parse_args(["deliver-request", "retired"])
    assert error.value.code == 2


@pytest.mark.parametrize("state", [
    "missing", "delivered", "logged", "queued", "superseded", "resolved_legacy", "legacy_imported",
])
def test_p1_deliver_explicit_noops(env, state):
    _live(env.desk)
    key = "missing"
    if state != "missing":
        _seed_run(env)
        _, delivery, _ = _issue(env)
        key = delivery["delivery_key"]
        with env.desk.store.write("desk") as tx:
            tx.execute("UPDATE desk_deliveries SET state=?,legacy_imported=? WHERE delivery_key=?",
                       ("pending" if state == "legacy_imported" else state, int(state == "legacy_imported"), key))
    before = _snapshot(env.desk)
    _ok(_cli(env, "deliver", key))
    assert env.sends == [] and env.native.sends == []
    assert _snapshot(env.desk) == before


@pytest.mark.parametrize("case,method", [
    ("pending", "deliver"), ("due failed", "deliver"), ("dead direct claim", "deliver"),
    ("dead standing claim", "recover_standing_claim"), ("dispatched", "reconcile"), ("uncertain", "reconcile"),
])
def test_p1_deliver_routes(env, monkeypatch, case, method):
    _live(env.desk)
    _seed_run(env)
    _, delivery, _ = _issue(env, standing=case == "dead standing claim")
    key = delivery["delivery_key"]
    if case == "dead standing claim":
        Seats(env.desk.store).hand_over("allocator", to=SESSION, tell=False, now=env.now / 1000)
    if case in ("dead direct claim", "dead standing claim"):
        DeliverySeam(env.desk).claim_delivery(key, pid=99999999, start_ticks="dead", now_ms=env.now - 1000)
    elif case == "due failed":
        with env.desk.store.write("desk") as tx:
            tx.execute("UPDATE desk_deliveries SET state='failed',retry_count=1,next_retry_at_ms=? WHERE delivery_key=?",
                       (env.now - 1000, key))
    elif case in ("dispatched", "uncertain"):
        message = delivery["message_text"]
        with env.desk.store.write("desk") as tx:
            tx.execute(
                "UPDATE desk_deliveries SET state=?,dispatched_session=?,dispatched_backend='claude',"
                "dispatched_message_id='bound',dispatched_at_ms=? WHERE delivery_key=?",
                (case, SESSION, env.now, key),
            )
        env.native.messages[(SESSION, "bound")] = message
        monkeypatch.setattr("engine.door.ClaudeAdapter", lambda: env.native)
    first = _delivery(env, key)["first_claimed_at_ms"]
    routes = {name: _observe(monkeypatch, DeliverySeam, name)
              for name in ("deliver", "recover_standing_claim", "reconcile")}
    _ok(_cli(env, "deliver", key))
    assert routes[method] and routes[method][0][0][1] == key
    assert _delivery(env, key)["state"] == "delivered"
    assert _delivery(env, key)["first_claimed_at_ms"] == (first if first is not None else
                                                        _delivery(env, key)["claimed_at_ms"])
    if method == "reconcile":
        assert not routes["deliver"] and env.sends == [] and env.native.sends == []
    elif case == "dead standing claim":
        assert not routes["deliver"] and len(env.native.sends) == 1
    else:
        assert len(env.sends) == 1


def test_p1_deliver_live_claim_does_not_send_twice(env):
    _live(env.desk)
    _seed_run(env)
    _, delivery, _ = _issue(env)
    key = delivery["delivery_key"]
    DeliverySeam(env.desk).claim_delivery(
        key, pid=os.getpid(), start_ticks=str(proc_start_time(os.getpid())), now_ms=env.now,
    )
    before = _delivery(env, key)
    _ok(_cli(env, "deliver", key))
    assert _delivery(env, key) == before and env.sends == [] and env.native.sends == []


def test_p1_sweep_spawned_deliver_command_advances_obligation(env):
    _live(env.desk)
    _seed_run(env)
    _, delivery, _ = _issue(env)
    spawned = []
    report = sweep(env.desk.store, env.cfg, spawn_fn=lambda unit, argv: spawned.append((unit, argv)),
                   meta_reader=lambda *_: {"state": "running"}, now_ms=env.now)
    assert report.spawned and len(spawned) == 1
    unit, argv = spawned[0]
    assert unit.startswith("oc-desk-deliver-")
    assert argv[0] == "/bin/bash" and Path(argv[1]).name == "oc.sh"
    assert argv[2:] == ["desk", "deliver", delivery["delivery_key"]]
    _ok(_cli(env, *argv[3:]))
    assert _delivery(env, delivery["delivery_key"])["state"] == "delivered" and len(env.sends) == 1


def _capture_direct(env, delivery):
    seen = []

    def transport(argv, *, on_dispatch):
        seen.append(list(argv))
        text = Path(argv[argv.index("--file") + 1]).read_text(encoding="utf-8")
        on_dispatch({"conversation": SESSION, "backend": "claude", "message_id": "capture",
                     "message_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
        return 0, "delivered"

    seam = DeliverySeam(env.desk, steer_fn=transport)
    row = seam.claim_delivery(delivery["delivery_key"], now_ms=env.now)
    assert row is not None
    assert seam._direct(row, env.now).state == "delivered"
    return seen[0]


@pytest.mark.parametrize("outcome", ["settled", "going-ahead", "decided", "returned"])
def test_p1_program_delivery_records_ruling(env, outcome):
    _seed_run(env)
    _, delivery, _ = _issue(env, outcome)
    assert "--record" in _capture_direct(env, delivery), "LG-38 requires program ruling records, including returned."


@pytest.mark.parametrize("kind", ["ruling_to_manager", "card_notice"])
def test_preserved_p1_nonprogram_delivery_does_not_record(env, kind):
    if kind == "card_notice":
        _, _, delivery = _notice(env)
    else:
        _seed_run(env)
        _, delivery, _ = _issue(env, "to-manager")
    assert "--record" not in _capture_direct(env, delivery)


@pytest.fixture
def imported(env):
    """Independent expected legacy records enter through the real flip, then their operational files disappear."""
    cohort, files = [], {}
    outcomes = ["to-dan", "to-manager", "settled", "going-ahead", "decided", "decided", "to-dan"]
    for pos, outcome in enumerate(outcomes, 1):
        draft = _draft("B0001." + str(pos), outcome, shown=pos == 5)
        evaluation = records.evaluate({**draft, "program": PROGRAM}, env.index, {"now_ms": env.now})
        assert evaluation.allowed, evaluation.reasons
        rid = "DR-20261209-" + str(100 + pos)
        item = {"ref": draft["item"], "program": PROGRAM, "sender": "Fixture Conductor",
                "inbox_n": pos, "at": records.iso(env.now)}
        ruling = records.build_ruling(
            draft, evaluation, item, ruling_id=rid, desk="Desk-009", run=RUN, session=SESSION,
            now=env.now - pos * 1000,
            to="role:primary" if outcome == "to-manager" else "program:" + PROGRAM, label="Desk-009",
        )
        ruling["sent"].update(state="delivered" if outcome in (*records.TO_PROGRAM, "to-manager") else "none",
                              receipt="A preserved native receipt.")
        if pos == 6:
            ruling["state"] = "wiped"
            ruling["fate"].update(wiped="Manager turn 6", note="Retracted by the Manager.")
        if pos == 7:
            ruling["state"] = "answered"
            ruling["fate"].update(answered_by="Manager turn 7", note="Already answered.")
        if pos == 1:
            ruling["report"] = {"id": "D2RPT1", "folder": "reports/D2RPT1",
                                "opened_at": records.iso(env.now), "writer": "ses_d2report", "error": None}
            _json_file(env.repo.path / "reports/D2RPT1/lead.json", {"markdown": "The independent report lead."})
        cohort.append(ruling)
        files[formats.ruling_path(rid, PROGRAM, ruling["title"])] = formats.render_ruling(ruling)
    files["memory/desk-modes.yaml"] = formats.write_modes(records.DEFAULT_MODES)
    _commit_files(env.repo, files)
    directory = env.state / "desk/runs" / RUN
    _json_file(directory / "run.json", {
        "run": RUN, "desk": "Desk-009", "session": SESSION, "state": "finished", "batch": "B0001",
        "started_at": records.iso(env.now), "finished_at": records.iso(env.now), "items": [
            {"ref": r["item"]["ref"], "accepted": True, "ruling": r["id"], "outcome": r["outcome"]}
            for r in cohort],
    })
    _json_file(directory / "batch.json", {"items": [r["item"] for r in cohort]})
    _json_file(directory / "cards.json", [cohort[0]["id"]])
    summary = import_legacy(
        env.desk.store, env.cfg, flip=True,
        preflight_checks={"active_seats": [], "manager_seats": [], "units": [], "pids": []}, now_ms=env.now,
    )
    assert summary.imported_rulings == len(cohort) and env.desk.is_live()
    for name in ("run.json", "cards.json", "batch.json"):
        (directory / name).unlink()
    env.cohort = cohort
    return env


@pytest.mark.parametrize("selection", ["cards", "settled"])
def test_p1_imported_cards_and_settled_reader_parity(imported, monkeypatch, selection):
    env = imported
    legacy = _legacy_io(monkeypatch)
    result = _cli(env, "cards", "--open", "--json") if selection == "cards" else _cli(
        env, "settled", "--since", "24h", "--json")
    data = _ok(result)
    wanted = {r["id"] for r in env.cohort if
              (r["outcome"] in records.CARDS and r["state"] == "active" if selection == "cards" else
               r["outcome"] in records.WITHOUT_DAN and r["state"] != "wiped")}
    assert {r["id"] for r in data} == wanted and legacy == []


@pytest.mark.parametrize("selection", ["window", "id"])
def test_p1_history_projection_and_app_compatibility(imported, monkeypatch, selection):
    env = imported
    monkeypatch.syspath_prepend(str(ROOT / "transcription-pane"))
    import desk_history
    rid = env.cohort[0]["id"]
    words = ["--id", rid] if selection == "id" else ["--since", "24h"]
    result = _cli(env, "history", *words, "--json")
    data = _ok(result)
    expected = [r for r in env.cohort if selection != "id" or r["id"] == rid]
    expected.sort(key=lambda r: (r["written"]["at"], r["id"]), reverse=True)
    expected = deepcopy(expected)
    expected[0]["report"] = {
        **expected[0]["report"], "state": "landed", "lead": "The independent report lead.",
        "address": "https://fixture.invalid/r/D2RPT1",
    }
    assert set(data) == {"schemaVersion", "since", "count", "rulings", "unreadable"} | (
        {"id"} if selection == "id" else set())
    assert data == {"schemaVersion": 1, "since": "one" if selection == "id" else "24h",
                    **({"id": rid} if selection == "id" else {}), "count": len(expected),
                    "rulings": expected, "unreadable": []}

    def runner(argv, cwd, timeout):
        answer = _cli(env, *argv[3:])
        return answer.code, answer.out, answer.err

    app = desk_history.DeskHistory(runner=runner, start=lambda work: work(), clock=lambda: env.now / 1000)
    code, served = app.history(id=rid) if selection == "id" else app.history("24h")
    assert code == 200 and served["ok"] is True
    assert served["rulings"] == [desk_history.slim(r) for r in expected]
    assert served["rulings"][0]["sent"]["receiptChars"] == len(expected[0]["sent"]["receipt"])
    assert "receipt" not in served["rulings"][0]["sent"]


@pytest.mark.parametrize("legacy_open", [False, True], ids=["ordinary", "legacy open"])
def test_p1_status_reads_database(imported, monkeypatch, legacy_open):
    env = imported
    legacy_key = "ruling:" + env.cohort[1]["id"]
    with env.desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_deliveries SET state='uncertain' WHERE delivery_key=?", (legacy_key,))
    native_run = "DK-20261209-130000"
    _seed_run(env, run=native_run)
    _, native_delivery, _ = _issue(env, run=native_run)
    legacy = _legacy_io(monkeypatch)
    value = _ok(_cli(env, "status", *(["--legacy-open"] if legacy_open else []), "--json"))
    text = json.dumps(value)
    if legacy_open:
        assert RUN in text and legacy_key in text and "uncertain" in text
    else:
        assert native_run in text and native_delivery["delivery_key"] in text and "pending" in text
    assert legacy == []


@pytest.mark.parametrize("action", ["show", "update"])
def test_p1_mode_reads_and_writes_database(env, monkeypatch, action):
    _live(env.desk)
    env.desk.set_mode("default", bar=[6], grill_mode="off")
    legacy = _legacy_io(monkeypatch)
    if action == "show":
        data = _ok(_cli(env, "mode", "--show", "--json"))
        assert data["default"]["bar"] == [6] and data["default"]["grill"] == "off"
    else:
        _ok(_cli(env, "mode", PROGRAM, "--bar", "1,2", "--grill", "required", "--json"))
        mode = env.desk.get_modes()["programs"][PROGRAM]
        assert mode["bar"] == [1, 2] and mode["grill"] == "required"
    assert legacy == [] and not list((env.state / "requests/active").glob("*.json"))


@pytest.mark.parametrize("action", ["reconcile", "confirm", "supersede"])
@pytest.mark.parametrize("caller", ["manager", "terminal", "desk"])
def test_p1_resolve_delivery_uses_legacy_api(env, monkeypatch, action, caller):
    _live(env.desk)
    _seed_run(env)
    ruling, delivery, _ = _issue(env)
    key = delivery["delivery_key"]
    with env.desk.store.write("desk") as tx:
        tx.execute(
            "UPDATE desk_deliveries SET legacy_imported=1,state='uncertain',"
            "dispatched_session=?,dispatched_backend='claude',dispatched_message_id='legacy-bound' "
            "WHERE delivery_key=?", (SESSION, key))
    env.native.messages[(SESSION, "legacy-bound")] = delivery["message_text"]
    env.caller.update(category=caller, run=RUN if caller == "desk" else None)
    calls = _observe(monkeypatch, Desk, "resolve_legacy_delivery")
    result = _cli(env, "resolve-delivery", key, "--" + action, "--note", "Operator resolution.", "--json")
    if caller == "desk":
        assert result.code == 1 and calls == []
    else:
        _ok(result)
        assert calls and calls[0][0][1] == key and calls[0][1]["action"] == action
        assert _delivery(env, key)["state"] == {
            "reconcile": "delivered", "confirm": "resolved_legacy", "supersede": "superseded"}[action]
    assert env.sends == [] and env.native.sends == []
    with pytest.raises(SystemExit):
        oc_desk.build_parser().parse_args(["resolve-delivery", key, "--resend-to", SESSION])


@pytest.mark.parametrize("words", [
    ["import-legacy", "--flip", "--json"], ["import-legacy", "--dry-run", "--json"],
    ["import-legacy", "--manager-transitions-file", "fixture.json", "--json"], ["sweep", "--json"],
], ids=["flip", "dry run", "Manager transitions", "sweep"])
def test_preserved_p1_import_and_sweep_parser_flags(words):
    args = oc_desk.build_parser().parse_args(words)
    assert args.command == words[0] and args.json
    if "--flip" in words:
        assert args.flip
    if "--dry-run" in words:
        assert args.dry_run
    if "--manager-transitions-file" in words:
        assert args.manager_transitions_file == "fixture.json"


# P2: every live producer and its deletion postconditions.

@pytest.mark.parametrize("offered", [False, True], ids=["hand", "offered"])
def test_p2_run_creates_database_lifecycle(env, monkeypatch, offered):
    _live(env.desk)
    flags = []
    if offered:
        Seats(env.desk.store)
        with queue.edit(env.desk.store, "inbox") as document:
            document["batches"]["B0001"] = {
                "id": "B0001", "state": "pending", "created_at": env.now / 1000,
                "desk": {"state": "offering", "token": "d2-offer", "refs": {"B0001.1": 1}},
            }
        flags = ["--offer-role", "inbox", "--offer-batch", "B0001", "--offer-token", "d2-offer"]
    labels = _observe(monkeypatch, Desk, "allocate_desk_label")
    created = _observe(monkeypatch, Desk, "create_run")
    _ok(_cli(env, "run", "--batch-file", str(env.batch), *flags, "--json"))
    runs = _rows(env.desk, "desk_runs")
    assert labels and created and len(runs) == 1, "cmd_run must allocate and persist through Desk, not run.json."
    run = runs[0]
    assert run["desk_label"].startswith("Desk-") and run["state"] == "running"
    assert len(_rows(env.desk, "desk_run_items", " WHERE run_id=?", (run["run_id"],))) == 1
    assert not list((env.state / "desk/runs").glob("*/run.json"))
    assert not list((env.state / "desk/runs").glob("*/cards.json"))
    if offered:
        with queue.edit(env.desk.store, "inbox") as document:
            held = document["batches"]["B0001"]["desk"]
            assert held["state"] == "accepted" and held["run"] == run["run_id"]
        assert run["offer_accepted_at_ms"] is not None


def _reader_observation(monkeypatch):
    opened = []
    original = memory_store.open_reader

    def reader(*args, **kwargs):
        db = original(*args, **kwargs)
        assert db.read_only is True and db.execute("PRAGMA query_only").fetchone()[0] == 1
        opened.append(True)
        return db

    def writer_open(*args, **kwargs):
        pytest.fail("D-3 adoption requires open_reader, never open_index, on this command's read path.")

    monkeypatch.setattr(memory_store, "open_reader", reader)
    monkeypatch.setattr(memory_store, "open_index", writer_open)
    return opened


def test_p2_rule_validates_quotes_through_open_reader(env, monkeypatch):
    _live(env.desk)
    _seed_run(env)
    env.draft.write_text(formats._dump(_draft(outcome="settled")), encoding="utf-8")
    opened = _reader_observation(monkeypatch)
    commits = _observe(monkeypatch, Desk, "commit_ruling")
    _ok(_cli(env, "rule", "--run", RUN, "--file", str(env.draft), "--json"))
    assert opened and commits
    ruling = env.desk.run_rulings(RUN)[0]
    assert ruling["outcome"] == "settled" and ruling["bar_met"] is True
    assert ruling["notes"][0]["quote"] == WORDS and ruling["rests_on"][0]["verified"] is True


def test_p2_rule_atomic_commit_and_idempotent_retry(env, monkeypatch):
    _live(env.desk)
    _seed_run(env)
    commits = _observe(monkeypatch, Desk, "commit_ruling")
    _ok(_cli(env, "rule", "--run", RUN, "--file", str(env.draft), "--json"))
    assert commits and len(env.desk.run_rulings(RUN)) == 1
    ruling = env.desk.run_rulings(RUN)[0]
    rid = ruling["id"]
    for table in ("desk_ruling_bodies", "desk_ruling_notes", "desk_ruling_evidence"):
        assert _rows(env.desk, table, " WHERE ruling_id=?", (rid,))
    assert _rows(env.desk, "desk_run_items")[0]["ruling_id"] == rid
    assert _delivery(env, "ruling:" + rid)["state"] in ("delivered", "queued", "logged")
    env.desk.finish_run(RUN, now_ms=env.now + 1)
    before = _snapshot(env.desk)
    sent = len(env.sends)
    _ok(_cli(env, "rule", "--run", RUN, "--file", str(env.draft), "--json"))
    assert _snapshot(env.desk) == before and len(env.sends) == sent


def test_p2_rule_withdrawn_offer_exits_one(env):
    _live(env.desk)
    Seats(env.desk.store)
    _seed_run(env, offer={"role": "inbox", "batch": "B0001", "token": "withdrawn-token"})
    result = _cli(env, "rule", "--run", RUN, "--file", str(env.draft), "--json")
    assert result.code == 1, "OfferWithdrawn must map to exit 1, not a legacy file error: " + result.err
    assert env.desk.run_rulings(RUN) == [] and env.sends == []


def test_p2_rule_delivery_and_detached_ingest(env, monkeypatch):
    _live(env.desk)
    _seed_run(env)
    deliveries = _observe(monkeypatch, DeliverySeam, "deliver")
    _ok(_cli(env, "rule", "--run", RUN, "--file", str(env.draft), "--json"))
    ruling = env.desk.run_rulings(RUN)[0]
    assert deliveries and _delivery(env, "ruling:" + ruling["id"])["state"] == "delivered"
    ingest = [(argv, kwargs) for argv, kwargs in env.spawns
              if kwargs.get("unit_prefix", "").startswith("oc-desk-ingest-")]
    assert ingest and all(kwargs.get("start_new_session") is True for _, kwargs in ingest)
    assert all("ingest" in argv and "mem" in argv for argv, _ in ingest)


def test_p2_finish_refuses_unruled_accepted_item(env):
    _live(env.desk)
    _seed_run(env)
    result = _cli(env, "finish", "--run", RUN, "--json")
    assert result.code == 1, "Finish must refuse the DB pending item, not fail to read run.json: " + result.err
    assert _run_row(env)["state"] == "running" and env.spawns == [] and env.sends == []


@pytest.mark.parametrize("case", ["card", "shown active", "shown confirmed", "mixed"])
def test_p2_finish_notice_and_explain_enrollment(env, monkeypatch, case):
    _live(env.desk)
    _seed_run(env, ("B0001.1", "B0001.2") if case == "mixed" else ("B0001.1",))
    first = _issue(env, "to-dan" if case in ("card", "mixed") else "decided",
                   shown=case.startswith("shown"))[0]
    if case == "shown confirmed":
        env.desk.record_fate(first["id"], "confirm", actor_kind="manager", now_ms=env.now)
    if case == "mixed":
        _issue(env, ref="B0001.2", shown=True)
    finished = _observe(monkeypatch, Desk, "finish_run")
    delivered = _observe(monkeypatch, DeliverySeam, "deliver")
    _ok(_cli(env, "finish", "--run", RUN, "--json"))
    run = _run_row(env)
    notice = _delivery(env, "notice:" + RUN)
    assert finished and delivered and run["state"] == "finished"
    assert run["explain_enrolled_at_ms"] is not None and run["explain_done_at_ms"] is None
    assert notice["kind"] == "card_notice" and notice["state"] == "delivered"
    cards = [first] if case in ("card", "mixed") else []
    mine = env.desk.run_rulings(RUN)
    shown = [r for r in mine if r.get("show_dan") and r["outcome"] not in records.CARDS]
    expected = records.card_notice(
        {"run": RUN, "desk": run["desk_label"], "batch": run["batch_id"]}, cards,
        sum(r["outcome"] in records.WITHOUT_DAN for r in mine), shown,
    )
    assert notice["message_text"] == expected
    assert any("explain" in argv and kwargs.get("unit_prefix", "").startswith("oc-desk-explain")
               and kwargs.get("start_new_session") is True for argv, kwargs in env.spawns)


def test_p2_finish_crunch_keeps_explain_owed(env, monkeypatch):
    _live(env.desk)
    _seed_run(env)
    _issue(env, "to-dan")
    monkeypatch.setattr(oc_desk.claude_crunch, "desk_reports_auto", lambda: False)
    _ok(_cli(env, "finish", "--run", RUN, "--json"))
    run = _run_row(env)
    assert run["state"] == "finished" and run["explain_enrolled_at_ms"] is not None
    assert run["explain_done_at_ms"] is None
    assert not any("explain" in argv for argv, _ in env.spawns)


@pytest.mark.parametrize("command,state", [
    ("close", "answered"), ("confirm", "confirmed"), ("overrule", "overruled"), ("wipe", "wiped"),
])
@pytest.mark.parametrize("authority", ["desk", "manager", "dan", "legacy_fate"])
def test_p2_fate_uses_attested_authority(env, monkeypatch, command, state, authority):
    _live(env.desk)
    _seed_run(env)
    ruling, _, _ = _issue(env)
    if authority != "desk":
        with env.desk.store.write("desk") as tx:
            tx.execute("UPDATE desk_rulings SET authority_actor=? WHERE ruling_id=?", (authority, ruling["id"]))
    env.caller.update(category="desk", run=RUN)
    calls = _observe(monkeypatch, Desk, "record_fate")
    result = _cli(env, command, ruling["id"], "--by-turn", "not an identity", "--note", "A newer note.", "--json")
    assert result.code == (0 if authority == "desk" else 1), result.err or result.out
    assert calls, "The CLI must delegate the attested fate to Desk."
    assert env.desk.ruling_by_id(ruling["id"])["state"] == (state if authority == "desk" else "active")
    if authority != "desk":
        env.caller.update(category="manager", run=None)
        _ok(_cli(env, command, ruling["id"], "--note", "Manager transition.", "--json"))
        env.caller.update(category="terminal")
        _ok(_cli(env, command, ruling["id"], "--note", "Dan transition.", "--json"))
        fates = env.desk.fates_for(ruling["id"])
        assert [f["actor_kind"] for f in fates] == ["manager", "dan"]
        assert [f["note"] for f in fates] == ["Manager transition.", "Dan transition."]


@pytest.mark.parametrize("initial", ["pending", "claimed", "failed", "dispatched"])
@pytest.mark.parametrize("kind,command,expected", [
    ("ruling_to_program", "close", "superseded"),
    ("ruling_to_program", "overrule", "superseded"),
    ("ruling_to_program", "wipe", "superseded"),
    ("ruling_to_program", "confirm", None),
    ("ruling_to_manager", "confirm", "superseded"),
    ("ruling_to_manager", "close", "superseded"),
    ("ruling_to_manager", "overrule", "superseded"),
    ("ruling_to_manager", "wipe", "superseded"),
    ("card_notice", "confirm", "superseded"),
    ("card_notice", "close", "superseded"),
    ("card_notice", "overrule", "superseded"),
    ("card_notice", "wipe", "superseded"),
])
def test_p2_fate_supersedes_unsent_deliveries(env, kind, command, expected, initial):
    _live(env.desk)
    if kind == "card_notice":
        ruling, _, delivery = _notice(env)
    else:
        _seed_run(env)
        ruling, delivery, _ = _issue(env, "to-manager" if kind == "ruling_to_manager" else "decided")
    key = delivery["delivery_key"]
    with env.desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_deliveries SET state=?,dispatched_message_id=? WHERE delivery_key=?",
                   (initial, "wire-bound" if initial == "dispatched" else None, key))
    _ok(_cli(env, command, ruling["id"], "--json"))
    assert _delivery(env, key)["state"] == (
        "dispatched" if initial == "dispatched" else initial if expected is None else expected)


def test_p2_fate_keeps_mixed_notice_until_cards_and_shown_are_gone(env):
    _live(env.desk)
    card, shown, delivery = _notice(env, mixed=True)
    _ok(_cli(env, "close", card["id"], "--json"))
    assert _delivery(env, delivery["delivery_key"])["state"] == "pending"
    _ok(_cli(env, "confirm", shown["id"], "--json"))
    assert _delivery(env, delivery["delivery_key"])["state"] == "pending"
    _ok(_cli(env, "wipe", shown["id"], "--json"))
    assert _delivery(env, delivery["delivery_key"])["state"] == "superseded"


@pytest.mark.parametrize("explicit", [True, False], ids=["explicit", "backlog"])
def test_p2_explain_reads_database_and_updates_report(env, monkeypatch, explicit):
    _live(env.desk)
    _seed_run(env)
    ruling, _, _ = _issue(env, "to-dan")
    env.desk.finish_run(RUN, enroll_explain=True, now_ms=env.now)
    reads = _observe(monkeypatch, Desk, "ruling_by_id" if explicit else "run_rulings")
    updates = _observe(monkeypatch, Desk, "update_report")
    shows = _observe(monkeypatch, Repo, "show")
    _ok(_cli(env, "explain", *([ruling["id"]] if explicit else []), "--json"))
    saved = env.desk.ruling_by_id(ruling["id"])
    assert reads and updates and shows == []
    assert saved["report"]["id"] == "D2RPT1" and saved["report"]["writer"] == "ses_d2report"
    assert env.briefs and f"oc.sh desk history --id {ruling['id']} --json" in env.briefs[0]
    assert "memory/rulings/" not in env.briefs[0]
    if not explicit:
        assert _run_row(env)["explain_done_at_ms"] is not None
    assert not list((env.state / "desk/runs").glob("*/run.json"))


@pytest.mark.parametrize("collect", [False, True], ids=["start", "collect"])
def test_p2_ask_proxy_uses_database_and_reader(env, monkeypatch, collect):
    _live(env.desk)
    _seed_run(env)
    directory = env.state / "desk/runs" / RUN / "rounds"
    directory.mkdir(parents=True)
    if collect:
        _json_file(directory / "pending.json", formats._load(env.round.read_text(encoding="utf-8")))
        with env.desk.store.write("desk") as tx:
            tx.execute("UPDATE desk_runs SET proxy_session=?,proxy_round=1 WHERE run_id=?", (SESSION, RUN))
    opened = _reader_observation(monkeypatch)
    _ok(_cli(env, "ask-proxy", "--run", RUN,
             *(["--collect"] if collect else ["--round-file", str(env.round)]), "--json"))
    run = _run_row(env)
    assert opened and run["proxy_session"] and run["proxy_round"] == run["proxy_round_completed"] == 1
    assert not (directory.parent / "run.json").exists()


def test_p2_retired_symbols_and_fallback_references_are_deleted():
    retired = (
        "read_rulings", "_read_rulings_cached", "ruling_files", "sync_receipts", "allocate",
        "send_state", "deliver_rule_request", "steer", "cmd_deliver_request",
    )
    assert not [name for name in retired if hasattr(oc_desk, name)], "Retired Desk symbols must be deleted."
    source = (SCRIPTS / "oc_desk.py").read_text(encoding="utf-8")
    assert not [word for word in ("MemoryWriter", "gitwriter", "l45_files.read_open_cards",
                                  "desk-rulings.sqlite3") if word in source]


# P3: retirement of Desk Git writes, while retained kinds still use the real drainer.

def test_p3_non_desk_kind_vocabulary():
    assert gitwriter.VALID_KINDS == ("claim", "horizon", "seed", "artifact")
    assert gitwriter.PURE_GIT_KINDS == frozenset(("claim", "horizon", "seed", "artifact"))


@pytest.mark.parametrize("kind,part", [
    ("rule", None), ("fate", None), ("receipts", None), ("report", None), ("mode", None),
    ("seed", "desk_modes"), ("seed", "open_cards"),
])
def test_p3_submit_rejects_retired_desk_requests(env, kind, part):
    writer = MemoryWriter(env.repo.path, env.state)
    with pytest.raises(ValueError):
        writer.submit(kind, "retired request", {"part": part, "message": "No retired Desk write."})
    assert not list((env.state / "requests/active").glob("*.json"))


@pytest.mark.parametrize("part", ["desk_modes", "open_cards"])
def test_p3_legacy_desk_seed_appliers_are_explicit_noops(env, part):
    before = env.repo.head()
    files, message, result = gitwriter._apply_seed(env.repo, {"part": part, "message": "Retire this legacy seed."})
    assert files == {} and message == "Retire this legacy seed." and result == {"retired": True}
    assert env.repo.head() == before and not (env.repo.path / "memory/desk-modes.yaml").exists()


@pytest.mark.parametrize("root_readme", ["old writer line", "unrecognized line"])
def test_p3_readme_seed_writes_only_readmes(env, root_readme):
    text = units.OLD_README_LINE if root_readme == "old writer line" else "An unrelated README stays unchanged."
    _commit_files(env.repo, {"README.md": text + "\n"})
    writer = MemoryWriter(env.repo.path, env.state)
    req = writer.submit("seed", "seed:readme", {"part": "readme", "message": "Seed only the README files."})
    result = writer.complete(req["id"], wait_s=5)
    assert result["state"] == "done"
    assert env.repo.show("memory/README.md") == units.MEMORY_README
    paths = env.repo.git("diff-tree", "--no-commit-id", "--name-only", "-r", result["commit"]).splitlines()
    assert set(paths) <= {"memory/README.md", "README.md"} and "memory/README.md" in paths
    assert env.repo.show("memory/rulings/open-cards.json") is None
    if root_readme == "unrecognized line":
        assert env.repo.show("README.md") == text + "\n"


@pytest.mark.parametrize("path", [
    "memory/rulings/2026/12/09/DR-20261209-001.md",
    "memory/rulings/open-cards.json", "memory/desk-modes.yaml",
])
def test_p3_paths_reject_retired_desk_locations(env, path):
    with pytest.raises(ValueError):
        gitwriter._paths(env.repo, {path: b"No operational Desk Git store."})


def test_p3_desk_appliers_delivery_and_projection_helpers_are_deleted():
    retired = (
        "_apply_rule", "_apply_fate", "_apply_receipts", "_apply_report", "_apply_mode",
        "claim_delivery", "record_dispatched", "mark_delivered", "mark_uncertain", "reconcile_delivery",
        "resolve_delivery", "advance_delivered", "advance_active", "migrate_unsynced_runs_once",
        "active_requests_for_run", "find_existing_rule",
    )
    assert not [name for name in retired if hasattr(gitwriter, name)]


def _retained_payload(env, kind):
    if kind == "horizon":
        return {"now_iso": records.iso(env.now), "by": "Fixture operator", "reason": "Compile the local horizon."}
    if kind == "claim":
        return {
            "action": "add", "day": "20261209", "by": "Fixture operator", "reason": "Preserve a retained claim.",
            "claims": [{"item": 1, "topic_title": "Database authority", "topic_header": "One authority.",
                        "claim": {"topic": "database-authority", "heading": "Use one authority",
                                  "kind": "rule", "scope": "standing", "state": "active", "supersedes": [],
                                  "quotes": [{"ref": REF, "text": WORDS, "said_at": records.iso(env.now),
                                              "session": "Manager-Session-fixture", "class": "said"}],
                                  "written": {"by": "Fixture operator", "at": records.iso(env.now)}}}],
        }
    folder = env.repo.path / "reports/2026/12/D2ART1"
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("<!doctype html><title>A retained artifact</title>", encoding="utf-8")
    return {"folder": str(folder.relative_to(env.repo.path)), "ident": "D2ART1",
            "title": "A retained artifact", "reason": "Keep non-Desk artifacts working.", "lead_action": "keep"}


@pytest.mark.parametrize("kind", ["claim", "horizon", "artifact"])
def test_preserved_p3_non_desk_submit_and_drain(env, kind):
    writer = MemoryWriter(env.repo.path, env.state)
    req = writer.submit(kind, "retained:" + kind, _retained_payload(env, kind))
    done = writer.complete(req["id"], wait_s=5)
    assert done["state"] == "done" and done["commit"] == env.repo.head()
    assert not list((env.state / "requests/active").glob("*.json")) and not env.repo.staged()
    assert env.repo.show({"claim": "memory/claims/database-authority.md", "horizon": "memory/horizon.md",
                          "artifact": "reports/2026/12/D2ART1/index.html"}[kind]) is not None


def test_p3_units_submit_only_readme_seed(env):
    submitted = []

    class ObservedWriter(MemoryWriter):
        def submit(self, kind, key, payload, **kwargs):
            submitted.append((kind, key, deepcopy(payload)))
            return super().submit(kind, key, payload, **kwargs)

    failure = None
    try:
        units.write_nexus_files(env.cfg, writer=ObservedWriter(env.repo.path, env.state))
    except AttributeError as error:
        failure = error
    assert [(kind, key) for kind, key, _ in submitted] == [("seed", "seed:readme")], (
        "units must stop submitting the retired Desk seed before draining readme: " + str(failure))
    assert failure is None
    assert env.repo.show("memory/desk-modes.yaml") is None


def test_p3_export_run_retires_desk_drivers_but_drains_non_desk(env, monkeypatch):
    req = MemoryWriter(env.repo.path, env.state).submit("horizon", "horizon", _retained_payload(env, "horizon"))
    settings = oc_export.Settings(repository=env.repo.path)
    settings.configured = True
    monkeypatch.setattr(oc_export, "load_settings", lambda: settings)
    monkeypatch.setattr(oc_export, "_memory_state_for_repo", lambda repo: env.state)
    calls = []
    for name in ("migrate_unsynced_runs_once", "advance_active"):
        if hasattr(gitwriter, name):
            calls.append((name, _observe(monkeypatch, gitwriter, name)))
    drains = _observe(monkeypatch, oc_export.Exporter, "drain_pending")

    async def empty_workflowy_source(repo, settings, body, **kwargs):
        exporter = oc_export.Exporter(repo, None, settings, memory_state_dir=env.state)
        return await body(exporter)

    async def no_new_work(exporter):
        return []

    monkeypatch.setattr(oc_export, "with_source", empty_workflowy_source)
    monkeypatch.setattr(oc_export.Exporter, "tick", no_new_work)
    monkeypatch.setattr(oc_export.Exporter, "sweep_due", lambda self: False)
    assert oc_export.cmd_run(SimpleNamespace(sweep=False)) == 0
    assert drains and not [(name, entries) for name, entries in calls if entries], (
        "cmd_run must retain actual non-Desk draining without either retired Desk driver.")
    result = gitwriter.read_request(env.state, req["id"])
    assert result["state"] in ("committed", "done") and env.repo.show("memory/horizon.md") is not None


# P4: templates and read-only health, with no service activation.

@pytest.mark.parametrize("suffix", ["service", "timer"])
def test_p4_sweep_unit_templates_render(suffix):
    path = SCRIPTS / "systemd" / ("oc-desk-sweep." + suffix)
    assert path.is_file(), "P4 requires the Desk sweep " + suffix + " template."
    template = path.read_text(encoding="utf-8")
    rendered = oc_engine.unit_text(path.name, user="fixture-user", home="/fixture-home")
    assert not any(token in rendered for token in ("@USER@", "@HOME@", "@OC_SH@"))
    if suffix == "service":
        assert 'ExecStart=/bin/bash "@OC_SH@" desk sweep' in template
        assert all(line in template for line in ("Type=oneshot", "@USER@", "@HOME@"))
        assert "fixture-user" in rendered and "/fixture-home" in rendered and " desk sweep" in rendered
    else:
        assert all(line in rendered for line in (
            "OnCalendar=*-*-* *:*:00", "Persistent=false", "AccuracySec=10s",
        ))


def _job(unit):
    matches = [job for job in oc_engine.JOBS if job.unit == unit]
    assert len(matches) == 1, "P4 requires exactly one JOBS row named " + unit
    return matches[0]


def test_p4_jobs_append_sweep_and_health():
    sweep_job, health = _job("oc-desk-sweep"), _job("desk-health")
    assert sweep_job.every == health.every == oc_engine.MINUTE and health.answers == "desk-health"
    names = [job.unit for job in oc_engine.JOBS]
    assert names.index("oc-desk-sweep") > names.index("wsl-backup-watchdog")
    assert names.index("desk-health") > names.index("oc-desk-sweep")
    assert all(name in ("oc-desk-sweep", "desk-health")
               for name in names[names.index("oc-desk-sweep"):])


def _health(env, *, now=None):
    function = getattr(oc_engine, "desk_health_reading", None)
    assert callable(function), "P4 desk_health_reading is missing."
    before, head = _snapshot(env.desk), env.repo.head()
    with Desk.reader(env.path) as reader:
        result = function(cfg=env.cfg, desk=reader, now_ms=env.now if now is None else now)
    assert _snapshot(env.desk) == before and env.repo.head() == head, "Desk health is strictly read-only."
    return result


def _healthy(env):
    _live(env.desk)
    _counter(env.desk, "archive_commit", 0, env.repo.head())
    _counter(env.desk, "sweep_heartbeat", env.now, at=env.now)


@pytest.mark.parametrize("protocol", [(0, "pre_cutover"), (0, "live"), (1, "importing"), (2, "live")],
                         ids=["not flipped", "text alone", "not live", "wrong protocol"])
def test_p4_health_is_off_before_exact_live_protocol(env, protocol):
    _counter(env.desk, "cutover_state", *protocol)
    reading = _health(env)
    assert "off" in reading
    verdict = oc_engine._job_verdict(env.now / 1000, _job("desk-health"), {"answer": reading}, None, {})
    assert verdict["state"] == "off" and not verdict.get("launch")


def test_p4_health_reports_healthy_database_without_writes(env):
    _healthy(env)
    assert _health(env)["ok"] is True
    before = _snapshot(env.desk)
    assert oc_engine.answer(_job("desk-health"))["ok"] is True
    assert _snapshot(env.desk) == before


@pytest.mark.parametrize("path", ["memory/rulings/DR-20261209-001.md", "memory/desk-modes.yaml"])
def test_p4_health_detects_retired_head_paths(env, path):
    _healthy(env)
    _commit_files(env.repo, {path: "A stale operational Desk path.\n"})
    assert _health(env)["ok"] is False


def test_p4_health_detects_stale_heartbeat_with_active_delivery(env):
    _healthy(env)
    _seed_run(env)
    _issue(env)
    _counter(env.desk, "sweep_heartbeat", env.now - 300001, at=env.now - 300001)
    assert _health(env)["ok"] is False
    _counter(env.desk, "sweep_heartbeat", env.now, at=env.now)
    assert _health(env)["ok"] is True


@pytest.mark.parametrize("state", ["pending", "dispatched"])
def test_p4_health_detects_stalled_delivery(env, state):
    _healthy(env)
    _seed_run(env)
    _, delivery, _ = _issue(env)
    with env.desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_deliveries SET state=?,created_at_ms=?,updated_at_ms=? WHERE delivery_key=?",
                   (state, env.now - 600001, env.now - 600001, delivery["delivery_key"]))
    assert _health(env)["ok"] is False


@pytest.mark.parametrize("kind", ["uncertain", "failed", "abandoned"])
def test_p4_health_detects_troubled_work(env, kind):
    _healthy(env)
    _seed_run(env)
    if kind == "abandoned":
        env.desk.update_run_state(RUN, "abandoned")
    else:
        _, delivery, _ = _issue(env)
        with env.desk.store.write("desk") as tx:
            tx.execute("UPDATE desk_deliveries SET state=? WHERE delivery_key=?", (kind, delivery["delivery_key"]))
    assert _health(env)["ok"] is False


def test_preserved_guard_three_and_seven_on_acceptance_file(tmp_path):
    """Use the repository's actual scanners on just this file, not unrelated baseline violations."""
    from test_engine_guards import store_file_openers, meta_tables_outside
    scope = tmp_path / "guard-scope"
    script = scope / "scripts" / Path(__file__).name
    script.parent.mkdir(parents=True)
    script.write_bytes(Path(__file__).read_bytes())
    engine = scope / "scripts/engine"
    assert store_file_openers(scope, engine) == []
    assert meta_tables_outside(scope, engine) == []
    tree = ast.parse(script.read_text(encoding="utf-8"))
    decorators = [ast.unparse(d) for node in ast.walk(tree)
                  if isinstance(node, ast.FunctionDef) for d in node.decorator_list]
    assert not any("mark.skip" in d or "mark.xfail" in d for d in decorators)
