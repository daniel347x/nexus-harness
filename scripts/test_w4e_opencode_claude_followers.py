"""W4-E acceptance T, P4: the Manager App's two Room followers, and no listing-revision side channel.

Contract: `UnitSpec · W4-E` rev 2 [ap:HO3JKL] §5.5, §6.4, §9.1 (`P4.1`, `P4.2`) and `MasterSpec` [ap:T938KJ] §6 `W4-E`.

What these two tests pin:

- `OpenCodePrograms` follows `Room.changes(kinds=engine.room.SESSION_EVENT_KINDS)` on its own persistent daemon
  thread (`start()`/`close()`). HTTP `programs()` and `activity()` read immutable snapshots only: they never run
  `pane_room.drain_sessions` on a request thread, a healthy idle system's 20 heartbeat/desk/mark commits cause zero
  drains, one real session event coalesces exactly one background refresh, a retention reset refills exactly once,
  and a failing cold start answers every concurrent caller with the honest `unavailable` dict that carries both
  `windowDays` (`LG-123`) and the exact `observation` (`LG-126`).
- `ClaudeList.follow` passes `kinds=engine.room.SESSION_EVENT_KINDS` (filtered at use to the kinds the store knows),
  `pane_room`/`claude_live` carry no `listing_revision` or `_fill_revision` at all, a `reset=True` answer runs exactly
  ONE clean `_fill`, and `W1-F2b` Conductor slots, `view=week`, the `C6` observation and `room_sessions`'
  batched `Room.sessions_by_id` read stay intact.

Why this fails at the pin (`1fcd7601`): `engine.room` has no `SESSION_EVENT_KINDS`/`PROGRAM_CARD_EVENT_KINDS`
(asserted first in both tests, so a baseline failure is always a W4-E surface); `OpenCodePrograms` has no
`start()`/`close()` and no follower at all — its first read runs `pane_room.drain_sessions` on whichever thread asked;
the cold-start early return omits both `windowDays` and `observation`; `ClaudeList.follow` calls
`room.changes(since=since, limit=100)` with no `kinds` filter; and `claude_live.room_sessions` reads `Room.session`
once per id instead of one batched `Room.sessions_by_id`.

Fixtures are the shared, real ones: `W4EWorld` (a private ext4 `Store.open()` under its own `OC_ENGINE_DIR`) with
zero seeded rows, then this file's own `[ap:W4E01]` program, sessions and — for the Conductor — a real program-scope
`seats_tenures` row (or the pin's legacy `meta_tenures` shape before W4-A). Every App reader opens its OWN
`Store.reader()` Room through `pane_room.open_room()`/`Room.open()` and closes it through `pane_room.close_room`;
nothing here shares a writable store with a no-op closer, and no fixture opens SQLite itself. The native OpenCode HTTP
client is an offline dict; no live service, live engine store or socket is reached.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]

for _path in (ROOT / "scripts", ROOT / "transcription-pane", ROOT / "transcription-pane" / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from engine import store as store_module  # noqa: E402  (EVENT_KINDS/MODULES: the closed kind list and module names)
from engine.meta import _lifecycle, index  # noqa: E402
from engine.room import Room  # noqa: E402
from fixtures.w1_fixtures import T0, make_card1  # noqa: E402
import pane_room  # noqa: E402
from test_engine_program_summaries import W4EWorld  # noqa: E402  (the shared W4-E world fixture)

# The follower's own cadence is the implementation's; these are only how long a test waits for a lap.
LAP_DEADLINE = 45.0        # one follower lap (or a coalesced refresh) must land inside this
CLOSE_DEADLINE = 10.0      # close() must stop the follower thread inside this
PROGRAM = "[ap:W4E01]"
CC_MANAGER = "cc-11111111-1111-4111-8111-111111111111"
CC_WORKER = "cc-22222222-2222-4222-8222-222222222222"
OC_SESSION = "ses_w4e00000001"
WAITING_ERROR = "OpenCode inventory is not readable yet"


def _scratch_settings(tmp_path, monkeypatch):
    """One private Library/lock/archive for the App modules this file constructs (never the live one)."""
    import dataclasses

    import oc_history_settings

    settings = dataclasses.replace(
        oc_history_settings.load(),
        library_dir=str(tmp_path / "library"),
        lock_dir=str(tmp_path / "locks"),
        archive_path=str(tmp_path / "history-copy.db"),
    )
    monkeypatch.setattr(oc_history_settings, "load", lambda *args, **kwargs: settings)
    return settings


def _universe(settings):
    """The App's evidence store over this test's private Library paths, with no live seal-ledger read."""
    from universe import UniverseEvidence

    return UniverseEvidence(settings=settings, ledger=lambda: {})


def _card(sid, *, backend="opencode"):
    """A real card/1 for one session row (the fixture's own constructor; no host and no I/O).

    Deliberately carries only the program label: a Conductor's identity must come from its registry tenure row,
    never from labels."""
    runtime = {"opencode": "opencode", "claude": "claude"}[backend]
    return make_card1(sid, runtime=runtime, phase="done", lifetime_class="job", program=PROGRAM,
                      labels={"program": PROGRAM})


def _session_row(sid, *, backend, kind, role, created=T0 - 1000):
    """One indexed session row, exactly the shape the world's own rows take (canonical card/1 facts)."""
    return _lifecycle({
        "id": sid, "backend": backend, "program": PROGRAM, "socket": None,
        "kind": kind, "role": role, "place": "PROGRAM",
        "created": created, "recency": created, "updated_at": T0,
        "tracked": 1, "busy": 0, "archived": 0,
        "facts": {"card1": _card(sid, backend=backend)},
    }, now=T0)


def _seed(world, sessions, *, conductor=None):
    """One running program, its session rows, and one real program-scope Conductor tenure row."""
    with world.store.write("meta") as tx:
        index.put_program(tx, {"handle": PROGRAM, "core": PROGRAM[4:-1], "root_id": "root-w4e",
                               "name": "W4-E follower fixture", "kind": "quick", "status": "running",
                               "records": {}, "registry": [], "version": 1,
                               "read_at": T0, "updated_at": T0})
        index.put_sessions(tx, sessions)
    if conductor is not None:
        _bind_conductor(world, conductor)


def _bind_conductor(world, sid, *, number=2):
    """A real `seats_tenures` program-scope Conductor row: W4-A's widened shape, or the pin's meta_tenures rows."""
    ddl = world.store.read("SELECT sql FROM sqlite_master WHERE type='table' AND name='seats_tenures'")
    wide = bool(ddl) and "scope" in (ddl[0]["sql"] or "").lower()   # parameterized read PRAGMAs are owner-only
    if wide:
        with world.store.write("seats") as tx:
            tx.execute(
                "INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, state, "
                "started_at, ended_at, ending, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"program:{PROGRAM}", "conductor", number, "", f"Conductor {number}", sid, "claude",
                  "open", T0 - 1200, None, None, "backfill"))
    else:
        # The pin's producer (W4-B's own fixture takes the same branch until W4-A's widened registry lands).
        with world.store.write("meta") as tx:
            index.put_tenures(tx, PROGRAM, [{"program": PROGRAM, "number": number, "session": sid,
                                             "state": "open", "since": T0 - 1200, "until": None}])


def _bounds(store):
    row = store.read("SELECT MIN(id) AS floor, MAX(id) AS head FROM engine_events")[0]
    return row["floor"], row["head"]


def _world(tmp_path, monkeypatch, sessions, *, conductor=None):
    """The shared W4-E world with zero seeded rows, then this file's own program, sessions and Conductor tenure."""
    world = W4EWorld(tmp_path, monkeypatch, programs=0, members=0)
    _seed(world, sessions, conductor=conductor)
    return world


def _retention_reset(store):
    """Prune the event store the way retention does, and leave the floor far above any live cursor.

    Every event row goes; five fresh events land; the first four of those are pruned too, so the surviving floor is
    the last new id. A follower still holding the pre-prune head sees ``since < floor - 1`` — the one `reset=True`.
    """
    head = _bounds(store)[1] or 0
    with store.write("engine") as tx:
        tx.execute("DELETE FROM engine_events")
    for _ in range(5):
        with store.write("meta") as tx:
            tx.event("leg.changed", at=T0, program=PROGRAM, session=CC_WORKER)
    floor, new_head = _bounds(store)
    with store.write("engine") as tx:
        tx.execute("DELETE FROM engine_events WHERE id <= ?", (new_head - 1,))
    floor, new_head = _bounds(store)
    assert floor == new_head and floor is not None and floor > head, (
        "fixture: the pruned store must leave one event whose id is above the follower's old cursor")
    return new_head


def _wait_for(predicate, *, message, deadline=LAP_DEADLINE, tick=0.02):
    """Wait (real time) until ``predicate`` holds; a follower that never laps must fail loudly, never hang."""
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(tick)
    raise AssertionError(message)


def _offline_request(sessions):
    """The native OpenCode client, answered offline: one session page, an empty busy map, no loaded locations."""
    def request(path, timeout, *, raw=False):
        if path.startswith("/api/session?"):
            return {"data": [dict(row) for row in sessions], "cursor": {"next": None}}
        if path == "/api/session/active":
            return {"data": {}}
        if path.startswith("/api/debug/location"):
            return {"data": []}
        raise AssertionError(f"unexpected OpenCode read in an offline fixture: {path}")
    return request


class _DrainSpy:
    """Record every paged Room drain this App makes, with the thread that made it; never replace an answer."""

    NAMES = ("drain_sessions", "drain_programs", "drain_program_sessions")

    def __init__(self, monkeypatch):
        self.calls = []
        self.actors = set()
        self.lock = threading.Lock()
        for name in self.NAMES:
            original = getattr(pane_room, name)
            monkeypatch.setattr(pane_room, name, self._record(original))

    def _record(self, original):
        name = original.__name__

        def spy(*args, **kwargs):
            with self.lock:
                self.actors.add(threading.current_thread())
                self.calls.append((name, dict(kwargs), threading.current_thread().name))
            return original(*args, **kwargs)
        return spy

    def of(self, name):
        with self.lock:
            return [call for call in self.calls if call[0] == name]

    def threads(self):
        with self.lock:
            return {call[2] for call in self.calls}


class _ChangeSpy:
    """Record every `Room.changes` call's keywords and thread; the real answer is returned unchanged."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.lock = threading.Lock()
        self.condition = threading.Condition()
        self.paused = False
        self.in_pause = False
        real = Room.changes

        def spy(room, **kwargs):
            with self.condition:
                while self.paused:
                    self.in_pause = True
                    self.condition.notify_all()
                    self.condition.wait()
                self.in_pause = False
            with self.lock:
                self.calls.append((dict(kwargs), threading.current_thread().name))
            return real(room, **kwargs)

        monkeypatch.setattr(Room, "changes", spy)

    def after(self, index):
        with self.lock:
            return list(self.calls[index:])

    def count(self):
        with self.lock:
            return len(self.calls)

    def hold(self):
        """Pause the test actor before its next real read, so pruning cannot become two refresh causes."""
        with self.condition:
            self.paused = True
            assert self.condition.wait_for(lambda: self.in_pause, timeout=LAP_DEADLINE), (
                "The follower did not reach the test's retention interleaving")

    def release(self):
        with self.condition:
            self.paused = False
            self.condition.notify_all()


def _drain_threads_ok(spy, *, follower_name="opencode-programs-follower"):
    """Every drain this App made ran on the follower's own daemon thread, never on a request thread."""
    names = spy.threads()
    assert names, "the background follower never drained the Room inventory"
    assert len(spy.actors) == 1, "The inventory must stay on one persistent singleflight follower"
    assert all(thread.daemon for thread in spy.actors), "The persistent follower must be a daemon thread"
    stray = sorted(name for name in names if not name.startswith(follower_name))
    assert not stray, (
        "W4-E: Room drains ran on a request thread (or a thread that is not the follower's): "
        f"{stray} — every drain belongs to the singleflight background follower")
    assert threading.current_thread().name not in names, (
        "W4-E: this test's own thread drained the Room inventory; programs()/activity() must read cached snapshots")


def _canonical_kinds(room_module):
    """The canonical kind tuples exist before any fixture work, so a baseline failure is always a W4-E surface."""
    assert hasattr(room_module, "SESSION_EVENT_KINDS") and hasattr(room_module, "PROGRAM_CARD_EVENT_KINDS"), (
        "W4-E: engine.room owns the canonical PROGRAM_CARD_EVENT_KINDS/SESSION_EVENT_KINDS tuples (UnitSpec §5.4)")
    assert isinstance(room_module.SESSION_EVENT_KINDS, tuple), (
        f"W4-E: SESSION_EVENT_KINDS is a tuple, not {type(room_module.SESSION_EVENT_KINDS).__name__}")
    assert isinstance(room_module.PROGRAM_CARD_EVENT_KINDS, tuple)
    if hasattr(pane_room, "SESSION_EVENT_KINDS"):         # optional one-line re-export, never a tuple copy
        assert pane_room.SESSION_EVENT_KINDS is room_module.SESSION_EVENT_KINDS
    if hasattr(pane_room, "PROGRAM_CARD_EVENT_KINDS"):
        assert pane_room.PROGRAM_CARD_EVENT_KINDS is room_module.PROGRAM_CARD_EVENT_KINDS
    return {kind for kind in room_module.SESSION_EVENT_KINDS if kind in store_module.EVENT_KINDS}


def _assert_session_kind_owner(module, room_module):
    """P4 imports the canonical tuple from Room, rather than defining it or depending on a peer App module."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    bindings, sources = [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "SESSION_EVENT_KINDS":
                    sources.add(node.module)
                    bindings.append(alias.asname or alias.name)
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(target, ast.Name) and target.id in
               ("SESSION_EVENT_KINDS", "PROGRAM_CARD_EVENT_KINDS") for target in targets):
            assert not isinstance(node.value, (ast.Tuple, ast.List, ast.Set)), (
                f"{module.__name__} defines its own canonical event kinds")
    assert sources == {"engine.room"} and bindings, f"{module.__name__} must import session event kinds from Room"
    assert all(getattr(module, name, None) is room_module.SESSION_EVENT_KINDS for name in bindings)


# =============================================================== P4.1 · OpenCodePrograms


def test_opencode_programs_singleflight_background_changes_follower_and_zero_request_drain(tmp_path, monkeypatch):
    """P4.1: one persistent follower over Room.changes(kinds=…); HTTP reads cached snapshots only.

    (a) `programs()` and `activity()` never drain on the calling thread and the follower's laps DO drain;
    (b) 20 real heartbeat/desk/mark commits cause zero drains;
    (c) one real session event coalesces exactly ONE background refresh;
    (d) a retention reset refills exactly once and then holds the new cursor;
    (e) a failing cold start answers every concurrent caller with the honest `unavailable` dict carrying both
        `windowDays` (LG-123) and the exact `observation` (LG-126).
    """
    import engine.room as room_module
    import opencode_programs
    from opencode_programs import OpenCodePrograms

    expected_kinds = _canonical_kinds(room_module)
    _assert_session_kind_owner(opencode_programs, room_module)
    assert expected_kinds, "fixture: no SESSION_EVENT_KINDS member exists in this store"
    settings = _scratch_settings(tmp_path, monkeypatch)
    world = _world(tmp_path, monkeypatch,
                   [_session_row(OC_SESSION, backend="opencode", kind="worker", role="worker")])
    try:
        drains, changes = _DrainSpy(monkeypatch), _ChangeSpy(monkeypatch)
        reader = OpenCodePrograms(request=_offline_request([{"id": OC_SESSION, "title": "follower fixture",
                                                             "time": {"created": int((T0 - 60) * 1000),
                                                                      "updated": int((T0 - 30) * 1000)},
                                                             "metadata": {"program": PROGRAM,
                                                                          "kind": "worker"}}]),
                                  clock=world.clock, universe_state=_universe(settings))

        # ---- (a) a persistent follower does the ONE cold read, never the request thread
        assert hasattr(reader, "start") and hasattr(reader, "close"), (
            "W4-E: OpenCodePrograms must own a persistent start()/close() follower (UnitSpec §5.5)")
        reader.start()
        try:
            cold = reader.programs("all")
            assert cold.get("status") == "complete", f"cold programs() must serve the first snapshot: {cold!r}"
            assert [row["id"] for row in cold.get("sessions") or []] == [OC_SESSION]
            assert len(drains.of("drain_sessions")) == 1, (
                "W4-E: a cold start is ONE coalesced snapshot read: "
                f"{len(drains.of('drain_sessions'))} drains")
            _drain_threads_ok(drains)

            # The follower's own lap reads must carry the canonical kind filter, filtered to kinds the store knows.
            _wait_for(lambda: any("kinds" in kwargs for kwargs, _ in changes.after(0)),
                      message="W4-E: the follower never asked Room.changes with a kinds filter")
            for kwargs, _thread in changes.after(0):
                assert set(kwargs.get("kinds") or ()) == expected_kinds, (
                    "W4-E: every follower read must filter Room.changes to engine.room.SESSION_EVENT_KINDS "
                    f"present in EVENT_KINDS ({sorted(expected_kinds)}), not {kwargs.get('kinds')!r}")

            # (a continued) activity() answers from its own snapshot: no drain on this thread, none at all.
            activity = reader.activity()
            assert isinstance(activity, dict), f"activity() must answer a snapshot: {activity!r}"
            assert activity.get("schemaVersion") == 1 and activity.get("backend") == "opencode"
            assert len(drains.of("drain_sessions")) == 1, (
                "W4-E: activity() reads cached evidence; it never drains the inventory: "
                f"{len(drains.of('drain_sessions'))} drains")
            _drain_threads_ok(drains)

            # ---- (b) 20 real keeper commits: one heartbeat, one desk write (and the mark owner's when it exists)
            baseline = {name: len(drains.of(name)) for name in _DrainSpy.NAMES}
            mark = changes.count()
            for _ in range(20):
                world.beat()
            laps = changes.count()
            _wait_for(lambda: changes.count() >= laps + 2,
                      message="W4-E: the follower did not lap twice after 20 idle commits")
            after_idle = {name: len(drains.of(name)) for name in _DrainSpy.NAMES}
            assert after_idle == baseline, (
                "W4-E: healthy idle heartbeat/desk/mark commits must cause ZERO drains; "
                f"before {baseline}, after {after_idle} (change calls after the commits: {changes.after(mark)})")
            _drain_threads_ok(drains)

            # ---- (c) one real session event coalesces exactly ONE background refresh
            baseline = {name: len(drains.of(name)) for name in _DrainSpy.NAMES}
            with world.store.write("meta") as tx:      # three events, one commit: one page, one coalesced read
                tx.event("leg.changed", at=T0, program=PROGRAM, session=CC_WORKER)
                tx.event("leg.changed", at=T0, program=PROGRAM, session=CC_WORKER)
                tx.event("seat.started", at=T0, program=PROGRAM, session=CC_WORKER)
            _wait_for(lambda: len(drains.of("drain_sessions")) == baseline["drain_sessions"] + 1,
                      message="W4-E: one real session event did not wake exactly one background refresh")
            refreshed_at = changes.count()
            _wait_for(lambda: changes.count() >= refreshed_at + 1,
                      message="W4-E: the follower stopped lapping after its refresh")
            settled = {name: len(drains.of(name)) for name in _DrainSpy.NAMES}
            assert settled["drain_sessions"] == baseline["drain_sessions"] + 1, (
                "W4-E: three events in ONE commit are ONE coalesced refresh, never one per event: "
                f"{settled} vs baseline {baseline}")
            _drain_threads_ok(drains)

            # ---- (d) a retention reset refills exactly once, then holds the new head
            baseline = {name: len(drains.of(name)) for name in _DrainSpy.NAMES}
            try:
                changes.hold()
                new_head = _retention_reset(world.store)
            finally:
                changes.release()
            _wait_for(lambda: len(drains.of("drain_sessions")) == baseline["drain_sessions"] + 1,
                      message="W4-E: a reset=True answer did not refill exactly once")
            refilled_at = changes.count()
            _wait_for(lambda: changes.count() >= refilled_at + 2,
                      message="W4-E: the follower stopped lapping after its reset refill")
            assert len(drains.of("drain_sessions")) == baseline["drain_sessions"] + 1, (
                "W4-E: a retention reset is ONE clean refill; the follower refilled again: "
                f"{len(drains.of('drain_sessions'))} drains vs {baseline['drain_sessions']} + 1")
            anchored = [kwargs for kwargs, _thread in changes.after(refilled_at)]
            assert any(int(kwargs.get("since") or 0) >= new_head for kwargs in anchored), (
                "W4-E: after a reset refill the follower re-anchors its cursor at the new head "
                f"({new_head}); later laps asked since {anchored}")
            _drain_threads_ok(drains)

            assert reader.programs("all").get("status") == "complete"
        finally:
            changes.release()
            reader.close()
        _wait_for(lambda: not [thread for thread in threading.enumerate()
                              if thread is not threading.current_thread()
                              and thread.name.startswith("opencode-programs-follower") and thread.is_alive()],
                  message="W4-E: close() must stop the follower thread", deadline=CLOSE_DEADLINE)

        # ---- (e) a follower whose drain keeps failing: every concurrent cold caller gets the honest dict
        with monkeypatch.context() as failing:
            attempted = []

            def failing_drain(*args, **kwargs):
                attempted.append(threading.current_thread().name)
                raise OSError("fixture store is unreadable")

            failing.setattr(pane_room, "drain_sessions", failing_drain)
            broken = OpenCodePrograms(request=_offline_request([]), clock=world.clock,
                                      universe_state=_universe(settings))
            assert hasattr(broken, "start") and hasattr(broken, "close"), (
                "W4-E: OpenCodePrograms must own a persistent start()/close() follower (UnitSpec §5.5)")
            broken.start()
            answers, errors = [], []
            try:
                def call():
                    try:
                        answers.append(broken.programs("all"))
                    except BaseException as error:  # noqa: BLE001 — reported below, never swallowed
                        errors.append(error)

                callers = [threading.Thread(target=call, name=f"w4e-cold-caller-{n}") for n in range(6)]
                for thread in callers:
                    thread.start()
                for thread in callers:
                    thread.join(timeout=LAP_DEADLINE)
                assert not any(thread.is_alive() for thread in callers), (
                    "W4-E: a failing cold start must release every caller, never deadlock them")
                assert not errors, f"a cold start that cannot read the store must answer, not raise: {errors!r}"
                assert attempted, "the failing follower never attempted its inventory drain"
                assert not [name for name in attempted
                            if name == threading.current_thread().name or name.startswith("w4e-cold-caller-")], (
                    "W4-E: the failing cold read ran on a request thread, never the follower: "
                    f"{sorted(set(attempted))}")
                assert len(answers) == 6
                assert hasattr(broken, "window_days"), (
                    "W4-E (LG-123): the unavailable answer carries self.window_days")
                for answer in answers:
                    assert answer.get("status") == "unavailable", (
                        f"W4-E: a failing cold start answers an honest unavailable dict, got {answer!r}")
                    assert answer.get("sessions") == []
                    assert isinstance(answer.get("error"), str) and answer["error"].strip()
                    assert answer.get("windowDays") == broken.window_days, (
                        "W4-E (LG-123): the unavailable answer must carry the reader's windowDays")
                    observation = answer.get("observation")
                    assert isinstance(observation, dict), (
                        f"W4-E (LG-126): the unavailable answer carries an observation, got {observation!r}")
                    assert observation.get("status") == "unavailable", (
                        f"W4-E (LG-126): observation status is unavailable, got {observation!r}")
                    assert observation.get("reasons") == [WAITING_ERROR], (
                        f"W4-E (LG-126): observation reasons are exactly [{WAITING_ERROR!r}], "
                        f"got {observation.get('reasons')!r}")
                    assert isinstance(observation.get("observedAt"), (int, float)), (
                        f"W4-E (LG-126): observation observedAt is numeric, got {observation.get('observedAt')!r}")
                    assert set(observation) == {"status", "reasons", "observedAt"}, (
                        f"W4-E (LG-126): the unavailable observation carries exactly those three fields, "
                        f"got {sorted(observation)}")
            finally:
                broken.close()
        _drain_threads_ok(drains)
    finally:
        world.close()


# =============================================================== P4.2 · ClaudeList and pane_room


def _claude_follower(settings):
    """The App's real list follower over real read-only Rooms, with no native row and no autostart thread."""
    from claude_live import ClaudeFacade
    from claude_reader import ClaudeReader
    from test_card_map import CardFixtureHost

    host = CardFixtureHost([])
    facade = ClaudeFacade(ClaudeReader([]), host, command_client=host,
                          universe_state=_universe(settings), clock=lambda: T0)
    follower = facade.claude_list
    follower.autostart = False
    return facade, follower


def _identifiers(path):
    """Every identifier a module actually uses: names, attributes, keywords, arguments and definitions."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
        elif isinstance(node, ast.arg):
            found.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.alias):
            found.add(node.name)
            if node.asname:
                found.add(node.asname)
    return found


def test_claude_list_and_pane_room_free_of_listing_revision(tmp_path, monkeypatch):
    """P4.2: `ClaudeList.follow`'s kind filter, ONE clean refill on reset, and the W1-F2b/C6 surfaces intact."""
    import claude_live
    import engine.room as room_module

    expected_kinds = _canonical_kinds(room_module)
    _assert_session_kind_owner(claude_live, room_module)
    assert expected_kinds, "fixture: no SESSION_EVENT_KINDS member exists in this store"
    settings = _scratch_settings(tmp_path, monkeypatch)
    world = _world(tmp_path, monkeypatch,
                   [_session_row(CC_WORKER, backend="claude", kind="worker", role="worker"),
                    _session_row(CC_MANAGER, backend="claude", kind="worker", role="worker",
                                 created=T0 - 20 * 86400)],
                   conductor=CC_MANAGER)
    try:
        recorded = []
        real_changes = Room.changes

        def recording_changes(room, **kwargs):
            recorded.append(dict(kwargs))
            return real_changes(room, **kwargs)

        monkeypatch.setattr(Room, "changes", recording_changes)
        facade, follower = _claude_follower(settings)
        fills = []
        real_fill = claude_live.ClaudeList._fill

        def counting_fill(instance, *args, **kwargs):
            fills.append(bool(kwargs.get("reset", False)))
            return real_fill(instance, *args, **kwargs)

        monkeypatch.setattr(claude_live.ClaudeList, "_fill", counting_fill)
        follower.request_view("week")
        try:
            # ---- a cold lap is the ONE clean fill; every paged changes read carries the canonical kind filter
            follower.follow()
            assert follower.last_error is None, f"the cold lap failed: {follower.last_error!r}"
            assert fills == [False], f"a cold lap is one _fill: {fills}"
            follower.follow()                          # a warm, event-free lap: the paged changed read
            assert fills == [False], f"a warm lap must not refill: {fills}"
            paged = [call for call in recorded if not (call.get("since") == 0 and call.get("limit") == 1)]
            assert paged, "ClaudeList.follow never asked Room.changes for events at all"
            for call in paged:
                assert set(call.get("kinds") or ()) == expected_kinds, (
                    "W4-E: ClaudeList.follow must pass kinds=engine.room.SESSION_EVENT_KINDS filtered to the kinds "
                    f"present in EVENT_KINDS ({sorted(expected_kinds)}), not {call.get('kinds')!r}")

            # ---- a retention reset runs exactly ONE clean _fill and re-anchors the cursor at its new head
            world.event("pause.changed")               # one real event: the cursor must pass the head
            follower.follow()
            assert follower.room_cursor and follower.room_cursor > 0, (
                f"fixture: the follower must hold a real cursor before the reset, got {follower.room_cursor!r}")
            new_head = _retention_reset(world.store)
            fills.clear()
            before = follower.room_cursor
            follower.follow()
            assert follower.last_error is None, f"the reset lap failed: {follower.last_error!r}"
            assert fills == [True], (
                f"W4-E: a reset=True answer is ONE clean _fill(reset=True), got {fills} (cursor was {before})")
            assert follower.room_cursor == new_head, (
                f"W4-E: the reset lap must re-anchor the cursor at the new head {new_head}, "
                f"got {follower.room_cursor}")
            fills.clear()
            follower.follow()
            assert fills == [], f"an unchanged lap must not refill again: {fills}"
            assert follower.last_error is None

            # ---- W1-F2b Conductor slots, view=week and the C6 observation stay intact
            held = follower.rows[CC_MANAGER]
            assert held["role"] == "conductor" and held["_room_is_conductor"] is True
            assert held["_room_tenure"]["number"] == 2 and held["_room_tenure"]["scope"] == f"program:{PROGRAM}", (
                f"W4-E: the Conductor identity comes from its real program-scope tenure, got {held.get('_room_tenure')!r}")
            assert follower.card_for(CC_MANAGER)[0]["labels"]["conductor_n"] == 2
            assert "week" in follower.members and CC_MANAGER in follower.members["week"]
            answer = facade.sessions(storeRef=facade.store_ref, view="week")
            served = {row["executionId"]: row for row in answer["sessions"]}
            assert served[CC_MANAGER]["role"] == "conductor"
            assert served[CC_MANAGER]["displayRole"] == "conductor"
            assert answer["listWindowDays"] == settings.view_window_days
            observation = answer["observation"]
            assert observation["status"] == "current" and observation["reasons"] == []
            assert observation["coverage"].get("claude") == "ok"
            assert observation["coverage"].get("antigravity") == "ok"

            # ---- room_sessions keeps Room's ONE batched sessions_by_id read, never a per-id loop
            one, batched = [], []
            real_one, real_many = Room.session, Room.sessions_by_id
            monkeypatch.setattr(Room, "session",
                                lambda self, sid, **kwargs: (one.append(sid), real_one(self, sid, **kwargs))[1])
            monkeypatch.setattr(Room, "sessions_by_id",
                                lambda self, ids: (batched.append(list(ids)), real_many(self, ids))[1])
            data = claude_live.room_sessions([CC_MANAGER, CC_WORKER])
            assert set(data) == {CC_MANAGER, CC_WORKER}
            assert data[CC_MANAGER]["id"] == CC_MANAGER and data[CC_WORKER]["state"] == "open"
            assert batched and len(batched) == 1, (
                f"W4-E: room_sessions reads the whole batch in ONE batched Room.sessions_by_id, got {batched}")
            assert one == [], f"W4-E: room_sessions must not fall back to a per-id Room.session read: {one}"
        finally:
            follower.close()

        # ---- the retirement itself: no listing_revision / _fill_revision surface anywhere
        assert not hasattr(pane_room, "listing_revision"), (
            "W4-E (LG-132): pane_room.listing_revision must be deleted, not left beside Room.changes")
        assert not hasattr(claude_live, "listing_revision")
        names = _identifiers(ROOT / "transcription-pane" / "claude_live.py")
        assert "listing_revision" not in names, (
            "W4-E (LG-132): claude_live.py still references listing_revision")
        assert "_fill_revision" not in names, "W4-E (LG-132): claude_live.py still carries _fill_revision"
    finally:
        world.close()
