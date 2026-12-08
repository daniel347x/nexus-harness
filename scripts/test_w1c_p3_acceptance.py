"""W1-C P3 acceptance: real caller wiring and the narrow Seats import seam."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import oc_managers
import oc_standing
import test_engine_guards as guards
from engine.door import Door, Native
from engine.keeper import Keeper
from engine.meta import _lifecycle, index, rules
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.seats import Seats, clock, health, watch
from fixtures.w1_fixtures import (
    T0, make_card1, make_holder_live_callback, make_meta_store, plant_heartbeat,
)


HOLDER = "cc-11111111-0000-4000-8000-000000000001"
PRIMARY = "cc-33333333-0000-4000-8000-000000000003"
SUBJECT = "cc-44444444-0000-4000-8000-000000000004"
PREFIX = "⚠️  Engine: the engine's keeper has never run on this store"
SUCCESS_KEYS = {"health", "covering", "owner", "reason", "holder", "revision", "acknowledged_by",
                "last_check_at", "next_wake_at"}
FALLBACK_KEYS = {"health", "covering", "owner", "reason"}
W1C_PRODUCTION = {
    "scripts/engine/seats/duties.py", "scripts/engine/seats/roles.py", "scripts/engine/seats/clock.py",
    "scripts/engine/seats/health.py", "scripts/engine/seats/__init__.py", "scripts/engine/keeper.py",
    "scripts/oc_managers.py", "scripts/oc_standing.py",
}
ACCEPTANCE_FILES = {f"scripts/test_w1c_p{piece}_acceptance.py" for piece in (1, 2, 3)}
SEATS_FILES = sorted(path.name for path in (guards.ENGINE / "seats").glob("*.py"))
META_IMPORTS = [
    "from ..meta import Meta", "import engine.meta", "from engine.meta import Meta",
    "from engine import meta", "from .. import meta",
]
SWITCHBOARD_IMPORTS = [
    "from ..switchboard import rules", "import engine.switchboard", "from engine import switchboard",
    "from .. import switchboard",
]


class _SendAdapter:
    """Only the external send endpoint is fake; Door, receipts, and the store are real."""

    backend = "claude"

    def __init__(self):
        self.sent = []
        self.next_id = 0

    def mint(self):
        self.next_id += 1
        return f"w1c-p3-message-{self.next_id}"

    def send(self, session, message, *, message_id, stamp, when):
        self.sent.append({"session": session, "message": message, "message_id": message_id, "when": when})
        return Native("delivered", "The test adapter accepted the message.", message)

    def look(self, session, message_id):
        hit = next((row for row in self.sent
                    if row["session"] == session and row["message_id"] == message_id), None)
        return Native("delivered", "The test adapter retained the message.", hit["message"]) if hit else None


class _SilentClaude(MemoryClaude):
    """An unavailable external source; real Meta owns the resulting silent evidence."""

    def changes(self, since, limit):
        raise ConnectionError("The fixture source is silent.")


def _card(case, *, at):
    if case == "unindexed":
        return None
    if case == "closed":
        return make_card1(HOLDER, phase="done", owner_gone=True, updated_at=at)
    phase = {"open": "running", "starting": "starting", "gone": "gone",
             "unknown": "unknown", "silent": "running"}[case]
    return make_card1(HOLDER, phase=phase, updated_at=at)


@pytest.fixture
def no_host(monkeypatch):
    """A counting external-host trap also detects an exception swallowed by a caller."""
    import oc_backend
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("An external host read is forbidden in this test.")

    monkeypatch.setattr(oc_standing, "read_session", forbidden)
    monkeypatch.setattr(oc_backend, "connect", forbidden)
    return calls


def _host_read(monkeypatch, result):
    """Supply the external host observation without replacing the health evaluator."""
    calls = []
    why = "The external host supplied this fixture observation."

    def read(session, **kwargs):
        calls.append((session, kwargs))
        return oc_standing.SessionReading(result, why)

    monkeypatch.setattr(oc_standing, "read_session", read)
    return calls, why


@pytest.fixture
def keeper_scene(tmp_path):
    """Keep the real pass and planted index rows; empty external feeds do not rewrite their cards."""
    opened = []

    def make(case="open", *, override_present=False, override=None):
        card = _card(case, at=T0)
        store = make_meta_store(
            sessions=[card] if card is not None else [],
            seats_tenures=[
                {"role": "watch", "session": HOLDER, "title": "The watch", "started_at": T0 - 7200},
                {"role": "primary", "session": PRIMARY, "title": "The primary", "started_at": T0 - 7200},
            ],
            silent_feeds=("claude",) if case == "silent" else (),
            now=T0, heartbeat_at=T0,
        )
        opened.append(store)
        clock.record_done(store, "watch", "check-in", next_at=T0 + 1800, now=T0 - 60)
        adapter = _SendAdapter()
        seats = Seats(store, door=Door(store, {"claude": adapter}))
        external = {
            "claude": _SilentClaude() if case == "silent" else MemoryClaude(),
            "opencode": MemoryOpenCode(), "journal": MemoryJournal(), "records": MemoryRecords(),
        }
        seats_world = {"recover": {"alive": lambda session: (True, "The fixture holder is alive.", None),
                                   "wall": lambda *args: None}}
        if override_present:
            seats_world["holder_live"] = override
        world = {
            "meta": {"feeds": external, "snapshot": lambda: (None, []),
                     "library": tmp_path / "library", "clock": lambda: T0},
            "ready": lambda: "Recovery is outside this fixture.",
            "gone": lambda session: False,
            "seats": seats_world,
        }
        keeper = Keeper(store, seats, boot_at=None, world=world, clock=lambda: T0)
        return keeper, seats, adapter

    yield make
    for store in opened:
        store.close()


def _index_cards(store, cards, *, now, silent=()):
    """Seed the private CLI store through Meta's existing owner seams, using fixture cards verbatim."""
    index.ensure(store)
    rows = []
    for card in cards:
        rows.append(_lifecycle({
            "id": card["id"], "backend": rules.backend_of(card["id"]), "created": now, "recency": now,
            "updated_at": now, "facts": {"card1": card}, "busy": 0, "tracked": 1, "archived": 0,
            "place": "UNPLACED", **card.get("identity", {}),
        }, now=now))
    with store.write("meta") as tx:
        index.put_sessions(tx, rows)
        for backend in ("claude", "opencode", "antigravity", "workflowy"):
            if backend in silent:
                index.set_silent(tx, backend, "The fixture source is silent.", now=now)
            else:
                index.set_cursor(tx, backend, "0", now=now)
        index.set_cursor(tx, "opencode.history", "0", now=now)


@pytest.fixture
def private_scene():
    """Real checkout-local Seats.open calls share only the conftest-isolated private store."""
    opened = []

    def make(case="open", *, heartbeat=True, late=False):
        now = time.time()
        seats = Seats.open()
        opened.append(seats.store)
        seats.hand_over("watch", to=HOLDER, title="The watch", tell=False, now=now - 7200)
        seats.hand_over("primary", to=PRIMARY, title="The primary", tell=False, now=now - 7200)
        card = _card(case, at=now)
        cards = [make_card1(PRIMARY, phase="running", updated_at=now)]
        if card is not None:
            cards.append(card)
        _index_cards(seats.store, cards, now=now, silent=("claude",) if case == "silent" else ())
        clock.record_done(seats.store, "watch", "check-in",
                          next_at=now - 660 if late else now + 1800,
                          now=now - 720 if late else now - 60)
        if heartbeat:
            plant_heartbeat(seats.store, at=now)
        return seats, now, make_holder_live_callback(seats.store)

    yield make
    for store in opened:
        store.close()


def _cli_health(capsys, *, no_host=False):
    args = ["health", "watch", "--json"]
    if no_host:
        args.append("--no-host")
    assert oc_standing.main(args) == 0
    return json.loads(capsys.readouterr().out)["watch"]


def _planted_seats(tmp_path, filename, source):
    root = tmp_path / "repo"
    engine = root / "scripts" / "engine"
    target = engine / "seats" / filename
    target.parent.mkdir(parents=True)
    target.write_text(source + "\n", encoding="utf-8")
    return root, engine


@pytest.mark.parametrize("case, live, state", [
    ("gone", False, "overdue"), ("unindexed", None, "unknown"), ("unknown", None, "unknown"),
    ("silent", None, "unknown"),
], ids=["ended", "unindexed", "unknown-card", "silent-source"])
def test_keeper_injects_its_real_meta_holder_reader_without_host_rpc(keeper_scene, no_host, case, live, state):
    """T30a: The real keeper must stop covering on its first ended or unread index observation."""
    keeper, seats, adapter = keeper_scene(case)
    assert keeper.meta.holder_live(HOLDER) is live
    assert make_holder_live_callback(seats.store)(HOLDER) is live
    assert health.coverage(seats.store) is None
    report = keeper.run_pass(T0)
    assert keeper.meta.holder_live(HOLDER) is live
    assert "seats" not in report["errors"]
    row = health.coverage(seats.store)
    assert row["state"] == state and row["covering"] == 0
    assert no_host == []
    if live is False:
        notices = [sent for sent in adapter.sent if "WATCH COVERAGE NOTICE" in sent["message"]]
        assert len(notices) == 1 and notices[0]["session"] == PRIMARY


@pytest.mark.parametrize("case", ["starting", "open", "closed"])
def test_keeper_keeps_real_resumable_holders_covering_without_host_rpc(keeper_scene, no_host, case):
    """T30b: Preserve the real keeper's healthy starting/open/closed coverage path."""
    keeper, seats, _ = keeper_scene(case)
    assert keeper.meta.holder_live(HOLDER) is True
    report = keeper.run_pass(T0)
    assert keeper.meta.holder_live(HOLDER) is True
    assert "seats" not in report["errors"]
    assert health.coverage(seats.store)["covering"] == 1
    assert no_host == []


@pytest.mark.parametrize("override_value, index_case, state", [
    (True, "gone", "covering"), (False, "open", "overdue"), (None, "open", "unknown"),
], ids=["true-over-ended-index", "false-over-live-index", "unread-over-live-index"])
def test_keeper_honors_explicit_holder_callback_overrides(
        keeper_scene, no_host, override_value, index_case, state):
    """T31: The declared callable override must actually run and win over the keeper's default."""
    called = []

    def override(session):
        called.append(session)
        return override_value

    keeper, seats, _ = keeper_scene(index_case, override_present=True, override=override)
    keeper.run_pass(T0)
    assert HOLDER in called
    row = health.coverage(seats.store)
    assert row["state"] == state and bool(row["covering"]) is (state == "covering")
    assert no_host == []


def test_explicit_none_override_retains_the_compatible_no_callback_path(keeper_scene, no_host):
    """T32: A literal None override intentionally retains the compatible omitted-reader path."""
    keeper, seats, _ = keeper_scene("gone", override_present=True, override=None)
    assert keeper.meta.holder_live(HOLDER) is False
    keeper.run_pass(T0)
    assert keeper.meta.holder_live(HOLDER) is False
    assert health.coverage(seats.store)["covering"] == 1
    assert no_host == []


def test_keeper_contains_a_raising_holder_override_on_pass_one(keeper_scene, no_host):
    """T33: The real pass must contain a reader exception and store first-pass unknown."""
    def unread(session):
        raise RuntimeError("The fixture reader cannot read its evidence.")

    keeper, seats, _ = keeper_scene(override_present=True, override=unread)
    report = keeper.run_pass(T0)
    assert "seats" not in report["errors"]
    row = health.coverage(seats.store)
    assert row["state"] == "unknown" and row["covering"] == 0
    assert no_host == []


@pytest.mark.parametrize("case, state", [("gone", "overdue"), ("unindexed", "unknown"), ("silent", "unknown")])
def test_manager_reading_uses_real_indexed_holder_liveness(private_scene, no_host, case, state):
    """T34: The real manager caller must use Meta's index instead of assuming a holder covers."""
    _, now, live = private_scene(case)
    assert live(HOLDER) is (False if case == "gone" else None)
    standing = oc_managers.read_standing(now=now)
    assert "error" not in standing
    assert standing["roles"]["watch"]["state"] == state
    projected = oc_managers.watch_coverage(standing)
    assert projected["health"] == state and projected["covering"] is False
    assert projected["owner"] == "primary"
    assert no_host == []


def test_watch_projection_preserves_the_real_success_keys_and_values(private_scene):
    """T35: Preserve the actual nine-key success projection, including health and holder."""
    seats, now, live = private_scene()
    assert live(HOLDER) is True
    health.coverage_step(seats, now=now)
    standing = oc_managers.read_standing(now=now)
    assert "error" not in standing
    projected = oc_managers.watch_coverage(standing)
    assert set(projected) == SUCCESS_KEYS
    assert projected["health"] == "covering" and projected["covering"] is True
    assert projected["owner"] == "watch" and projected["holder"] == "The watch"
    assert projected["revision"] == health.coverage(seats.store)["revision"]
    assert projected["last_check_at"] == now - 60
    assert projected["next_wake_at"] == now + 1800


@pytest.mark.parametrize("standing", [None, {"error": "The fixture store is unreadable."}, {"roles": {}}],
                         ids=["none", "error", "missing-watch"])
def test_unread_watch_projection_keeps_its_existing_fallback_shape(standing):
    """T36: Preserve the four-key unread fallback without inventing five extra fields."""
    projected = oc_managers.watch_coverage(standing)
    assert set(projected) == FALLBACK_KEYS
    assert projected["health"] == "unknown" and projected["covering"] is False
    assert projected["owner"] == "primary"


def test_never_run_keeper_line_keeps_its_opening_prefix():
    """T37: Only the contract-pinned opening prefix is an exact prose interface."""
    assert oc_managers.keeper_line({"keeper": None}).startswith(PREFIX)


def test_beatless_manager_reading_reports_every_role_unknown(private_scene, no_host):
    """T38: A missing heartbeat makes every structured role reading unknown."""
    private_scene(heartbeat=False)
    standing = oc_managers.read_standing()
    assert "error" not in standing
    assert all(reading["state"] == "unknown" for reading in standing["roles"].values())
    projected = oc_managers.watch_coverage(standing)
    assert projected["health"] == "unknown" and projected["covering"] is False
    assert projected["owner"] == "primary"
    line = oc_managers.keeper_line(standing)
    assert line is not None and line.startswith(PREFIX)
    assert no_host == []


@pytest.mark.parametrize("case, state", [
    ("gone", "overdue"), ("unindexed", "unknown"), ("silent", "unknown"), ("unknown", "unknown"),
])
def test_standing_health_no_host_uses_real_ended_and_unread_index_states(
        private_scene, capsys, no_host, case, state):
    """T39: The checkout-local CLI must inject real liveness even when host probing is disabled."""
    _, _, live = private_scene(case)
    assert live(HOLDER) is (False if case == "gone" else None)
    reading = _cli_health(capsys, no_host=True)
    assert reading["status"] == state and reading["state"] == state
    assert no_host == []


@pytest.mark.parametrize("case", ["open", "closed"])
def test_standing_health_no_host_keeps_live_holders_covering(private_scene, capsys, no_host, case):
    """T40: Preserve healthy no-host CLI readings and the existing structured shape."""
    _, _, live = private_scene(case)
    assert live(HOLDER) is True
    reading = _cli_health(capsys, no_host=True)
    assert reading["status"] == "covering" and reading["state"] == "covering"
    assert {"status", "state", "reason", "session", "facts", "holder", "alive", "host"} <= set(reading)
    assert reading["session"] == HOLDER and reading["holder"]["session"] == HOLDER
    assert no_host == []


@pytest.mark.parametrize("host_live, state", [(True, "covering"), (False, "overdue")], ids=["live", "ended"])
def test_standing_health_keeps_the_fresh_host_probe(private_scene, capsys, monkeypatch, host_live, state):
    """T41: Preserve B7's fresh external observation for an indexed live holder."""
    _, _, live = private_scene()
    assert live(HOLDER) is True
    calls, _ = _host_read(monkeypatch, host_live)
    reading = _cli_health(capsys)
    assert reading["status"] == state and reading["facts"]["alive"] is host_live
    assert any(session == HOLDER and kwargs.get("resumable") is True for session, kwargs in calls)


def test_standing_health_indexed_true_and_host_none_is_unknown(private_scene, capsys, monkeypatch):
    """T42a: Unread fresh host evidence tightens otherwise healthy indexed coverage to unknown."""
    _, _, live = private_scene()
    assert live(HOLDER) is True
    calls, _ = _host_read(monkeypatch, None)
    reading = _cli_health(capsys)
    assert reading["status"] == "unknown" and reading["facts"]["alive"] is None
    assert any(session == HOLDER for session, _ in calls)


@pytest.mark.parametrize("case, state", [
    ("gone", "overdue"), ("unindexed", "unknown"), ("unknown", "unknown"), ("silent", "unknown"),
])
def test_standing_health_bad_index_returns_before_a_fresh_host_probe(
        private_scene, capsys, monkeypatch, case, state):
    """T42b: A host True must never repair ended or unread index evidence into covering."""
    _, _, live = private_scene(case)
    assert live(HOLDER) is (False if case == "gone" else None)
    calls, _ = _host_read(monkeypatch, True)
    reading = _cli_health(capsys)
    assert reading["status"] == state
    assert calls == []


@pytest.mark.parametrize("entry", ["seats", "cli"])
def test_overdue_duty_is_not_hidden_by_an_unread_host(private_scene, capsys, monkeypatch, entry):
    """T42c: Preserve a proven durable overdue alarm while recording unread host facts."""
    seats, now, live = private_scene(late=True)
    assert live(HOLDER) is True
    calls, why = _host_read(monkeypatch, None)
    if entry == "seats":
        reading = seats.health("watch", now=now, check_host=True)
        state, facts = reading.state, reading.facts
    else:
        reading = _cli_health(capsys)
        state, facts = reading["state"], reading["facts"]
    assert state == "overdue" and facts["alive"] is None and facts["host"] == why
    assert any(session == HOLDER for session, _ in calls)


def test_standing_items_keeps_the_old_watch_todo_visible(private_scene, capsys):
    """T43: Coverage separation must not dispose or hide the existing watch backlog."""
    seats, now, _ = private_scene()
    number = watch.raise_item(seats.store, {
        "key": [SUBJECT, 1, "envelope_unreviewed"], "reason": "envelope_unreviewed",
        "raised_at": now - 7200, "disposed": None, "detail": {"class": "job", "program": None},
    }, source="card")
    assert oc_standing.main(["items", "watch", "--json"]) == 0
    opened = json.loads(capsys.readouterr().out)
    retained = next(row for row in opened if row["n"] == number)
    assert retained["state"] == "new" and retained["default"]["how"] == "todo"
    assert retained["item"]["raised_at"] == now - 7200


def test_guard_two_declares_only_the_address_meta_seam():
    """T44: The genuinely new guard constant permits exactly the contracted address seam."""
    seam = getattr(guards, "SEATS_META_SEAMS", None)
    assert isinstance(seam, frozenset) and seam == frozenset({"address.py"})


def test_guard_two_accepts_the_actual_seats_tree():
    """T45: Reconcile the actual pre-existing address imports without loosening other Seats files."""
    assert guards.seats_imports_meta_or_switchboard(guards.ENGINE) == []


@pytest.mark.parametrize("source", META_IMPORTS, ids=["relative-module", "absolute-module", "absolute-from",
                                                     "absolute-package", "relative-package"])
def test_guard_two_allows_meta_only_in_the_exact_address_file(tmp_path, source):
    """T46: The real scanner must allow Meta imports in the exact address file."""
    _, engine = _planted_seats(tmp_path, "address.py", source)
    assert guards.seats_imports_meta_or_switchboard(engine) == []


@pytest.mark.parametrize("filename", [name for name in SEATS_FILES if name != "address.py"])
@pytest.mark.parametrize("source", META_IMPORTS, ids=["relative-module", "absolute-module", "absolute-from",
                                                     "absolute-package", "relative-package"])
def test_guard_two_still_rejects_meta_in_other_seats_files(tmp_path, filename, source):
    """T47: Preserve the existing ban everywhere outside the one exact Meta seam."""
    _, engine = _planted_seats(tmp_path, filename, source)
    found = guards.seats_imports_meta_or_switchboard(engine)
    assert found and all(row.startswith(f"seats/{filename}:") for row in found)


@pytest.mark.parametrize("filename", SEATS_FILES)
@pytest.mark.parametrize("source", SWITCHBOARD_IMPORTS, ids=["relative-module", "absolute-module",
                                                            "absolute-package", "relative-package"])
def test_guard_two_never_allows_switchboard_in_seats(tmp_path, filename, source):
    """T48: Preserve the Switchboard ban, including inside address.py."""
    _, engine = _planted_seats(tmp_path, filename, source)
    found = guards.seats_imports_meta_or_switchboard(engine)
    assert found and all(row.startswith(f"seats/{filename}:") for row in found)


def test_guard_seven_reports_no_w1c_production_file(record_property):
    """T49: Attribute Guard 7 to this unit without demanding unrelated baseline repairs."""
    found = guards.meta_tables_outside(guards.REPO, guards.ENGINE)
    record_property("guard_seven_all_violations", json.dumps(found))
    assert [row for row in found if row.split(" names ", 1)[0] in W1C_PRODUCTION] == []


@pytest.mark.parametrize("relative", sorted(W1C_PRODUCTION))
def test_guard_seven_still_bites_on_planted_outside_table_names(tmp_path, relative):
    """T50: The unchanged real table-name scanner must still reject every W1-C production location."""
    root = tmp_path / "repo"
    engine = root / "scripts" / "engine"
    target = root / Path(relative)
    target.parent.mkdir(parents=True)
    table = guards.META_TABLES[1]
    target.write_text(f"TABLE = {table!r}\n", encoding="utf-8")
    assert guards.meta_tables_outside(root, engine) == [f"{relative} names {table}"]


def test_acceptance_files_add_no_guard_three_or_seven_violation(record_property):
    """T51: The acceptance files themselves must not add store-opening or outside-table violations."""
    three = guards.store_file_openers(guards.REPO, guards.ENGINE)
    seven = guards.meta_tables_outside(guards.REPO, guards.ENGINE)
    record_property("guard_three_all_violations", json.dumps(three))
    record_property("guard_seven_all_violations", json.dumps(seven))
    assert [row for row in three if any(row.startswith(path + " ") for path in ACCEPTANCE_FILES)] == []
    assert [row for row in seven if any(row.startswith(path + " ") for path in ACCEPTANCE_FILES)] == []
