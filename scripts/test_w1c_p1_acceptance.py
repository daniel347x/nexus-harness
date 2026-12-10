"""W1-C P1 acceptance: declaration gates and the inbox-safe watch nudge filter."""
from __future__ import annotations

import copy
import tomllib

import pytest

from engine.door import Door, Native
from engine.seats import Seats, clock, duties, queue, watch
from engine.seats.roles import DeclarationError, ROLES_PATH, load, parse
from fixtures.w1_fixtures import T0, make_card1, make_meta_store, plant_heartbeat


HOLDER = "cc-11111111-0000-4000-8000-000000000001"
SUBJECT = "cc-22222222-0000-4000-8000-000000000002"


class _SendAdapter:
    """An external send door; the real Door still owns intent and idempotence."""

    backend = "claude"

    def __init__(self):
        self.sent = []
        self.next_id = 0

    def mint(self):
        self.next_id += 1
        return f"w1c-p1-message-{self.next_id}"

    def send(self, session, message, *, message_id, stamp, when):
        self.sent.append({"session": session, "message": message, "message_id": message_id, "when": when})
        return Native("delivered", "The test adapter accepted the message.", message)

    def look(self, session, message_id):
        hit = next((row for row in self.sent
                    if row["session"] == session and row["message_id"] == message_id), None)
        return Native("delivered", "The test adapter retained the message.", hit["message"]) if hit else None


@pytest.fixture
def standing():
    """A real store and inbox tenure, which also supplies the elected watch holder."""
    store = make_meta_store(
        sessions=[make_card1(HOLDER)],
        seats_tenures=[{"role": "inbox", "session": HOLDER, "started_at": T0 - 7200}],
        now=T0,
        heartbeat_at=T0,
    )
    adapter = _SendAdapter()
    seats = Seats(store, door=Door(store, {"claude": adapter}))
    try:
        yield seats, adapter
    finally:
        store.close()


def _parsed_duty(declaration):
    roles = parse({"role": {"primary": {"adopt": "manager-sessions", "duties": [declaration]}}})
    return roles.role("primary").duties[0]


def _duty(seats, role, name):
    return next(duty for duty in seats.roles.role(role).duties if duty.name == name)


def _raise_watch(seats, reason="envelope_unreviewed", *, detail=None, at=T0):
    return watch.raise_item(
        seats.store,
        {"key": [SUBJECT, 1, reason], "reason": reason, "raised_at": at, "disposed": None,
         "detail": {"class": "job", "program": None, **(detail or {})}},
        source="card",
    )


def _nudge(seats, role, name, *, at):
    plant_heartbeat(seats.store, at=at)
    return clock.nudge(seats, role, _duty(seats, role, name), now=at)


def test_shipped_duties_declare_their_coverage_gates():
    """T1: The shipped watch backlog does not gate coverage; inbox backlog still does."""
    roles = load()
    watch_items = next(d for d in roles.role("watch").duties if d.name == "items")
    inbox_items = next(d for d in roles.role("inbox").duties if d.name == "undisposed")
    assert watch_items.gates_coverage is False
    assert inbox_items.gates_coverage is True


@pytest.mark.parametrize("gate", [True, False], ids=["true", "false"])
def test_nudge_accepts_explicit_boolean_coverage_gates(gate):
    """T2: The new optional nudge key accepts either real bool, without new mandatory keys."""
    duty = _parsed_duty({"name": "items", "kind": "nudge", "after": "30m", "gates_coverage": gate})
    assert duty.gates_coverage is gate
    assert getattr(duties, "OPTIONAL", None) == {"nudge": ("gates_coverage",)}


@pytest.mark.parametrize("declaration", [
    {"name": "items", "kind": "nudge", "after": "30m"},
    {"name": "wake", "kind": "wake", "every": "50m", "text": "Run one wake."},
    {"name": "batch", "kind": "batch"},
], ids=["nudge", "wake", "batch"])
def test_omitted_coverage_gate_defaults_to_true(declaration):
    """T3: Existing duty declarations receive the new default-True field."""
    assert _parsed_duty(declaration).gates_coverage is True


@pytest.mark.parametrize("gate", ["false", 0, 1], ids=["string-false", "integer-zero", "integer-one"])
def test_nudge_rejects_non_boolean_coverage_gate(gate):
    """T4: Preserve rejection of non-bool declarations; T2 separately proves valid bool admission."""
    with pytest.raises(DeclarationError):
        _parsed_duty({"name": "items", "kind": "nudge", "after": "30m", "gates_coverage": gate})


@pytest.mark.parametrize("declaration", [
    {"name": "wake", "kind": "wake", "every": "50m", "text": "Run one wake.", "gates_coverage": False},
    {"name": "batch", "kind": "batch", "gates_coverage": False},
], ids=["wake", "batch"])
def test_coverage_gate_is_not_an_option_for_wake_or_batch(declaration):
    """T5: Preserve the closed per-kind key boundary."""
    with pytest.raises(DeclarationError):
        _parsed_duty(declaration)


@pytest.mark.parametrize("declaration", [
    {"name": "items", "kind": "nudge"},
    {"name": "wake", "kind": "wake", "text": "Run one wake."},
    {"name": "wake", "kind": "wake", "every": "50m"},
    {"name": "items", "kind": "nudge", "after": "30m", "unexpected": True},
], ids=["missing-after", "missing-every", "missing-text", "unrelated-key"])
def test_optional_gate_does_not_relax_required_or_unknown_duty_keys(declaration):
    """T6: Preserve required duty fields and rejection of unrelated keys."""
    with pytest.raises(DeclarationError):
        _parsed_duty(declaration)


def test_shipped_roles_and_one_additional_role_still_load():
    """T7: Preserve the four shipped roles and the one-declaration extension mechanism."""
    data = tomllib.loads(ROLES_PATH.read_text(encoding="utf-8"))
    assert set(load().roles) == {"inbox", "allocator", "primary", "watch"}
    data["role"]["archivist"] = {
        "title": "Archivist", "dock": "[ap:ARCHIV]", "template": "", "ladder": "archivist",
        "row": "MGR_TOOL", "target": 0.3, "grace": "30m",
        "duties": [{"name": "wake", "kind": "wake", "every": "30m", "text": "Run one archive pass."}],
    }
    roles = parse(data)
    assert set(roles.roles) == {"inbox", "allocator", "primary", "watch", "archivist"}
    added = roles.role("archivist")
    assert added.how == "held" and added.duties[0].every == 1800


@pytest.mark.parametrize("default", [{"how": None}, {}, None], ids=["null-how", "empty-default", "null-default"])
def test_nudge_skips_rule_ended_watch_items_without_removing_them(standing, default):
    """T8: Rule-ended watch items stay visible but do not generate futile stale-item nudges."""
    seats, adapter = standing
    number = _raise_watch(seats, "defunct_child")
    with queue.edit(seats.store, "watch") as doc:
        doc["items"][str(number)]["default"] = copy.deepcopy(default)
    _nudge(seats, "watch", "items", at=T0 + 1801)
    retained = queue.read(seats.store, "watch")["items"][str(number)]
    assert adapter.sent == []
    assert retained["state"] == "new"
    assert retained["default"] == default


def test_watch_nudging_resumes_after_judge_assigns_close(standing):
    """T9: A real judgment can make a formerly rule-ended row nudge-eligible on the next pass."""
    seats, adapter = standing
    number = _raise_watch(seats, "owner_uncertain", detail={"frontend": "absent", "lock_holders": []})
    assert queue.read(seats.store, "watch")["items"][str(number)]["default"]["how"] is None
    _nudge(seats, "watch", "items", at=T0 + 1801)
    assert adapter.sent == []
    watch.judge(seats.store, {number: {"class": "job", "program": None, "frontend": "alive",
                                    "lock_holders": []}}, at=T0 + 1802)
    assert queue.read(seats.store, "watch")["items"][str(number)]["default"]["how"] == "close"
    _nudge(seats, "watch", "items", at=T0 + 1803)
    assert len(adapter.sent) == 1
    assert adapter.sent[0]["session"] == HOLDER
    assert f"📥{number}" in adapter.sent[0]["message"]
    assert queue.read(seats.store, "watch")["items"][str(number)]["state"] == "new"


@pytest.mark.parametrize("reason, detail, how", [
    ("envelope_unreviewed", {}, "todo"),
    ("work_unknown", {}, "close"),
    ("work_unknown", {"class": "manager"}, "owner"),
    ("close_stuck", {}, "dan"),
    ("hold_orphaned", {}, "release"),
    ("work_cut_by_close", {}, "steer"),
], ids=["todo", "close", "owner", "dan", "release", "steer"])
def test_actionable_watch_items_keep_the_existing_nudge_cadence(standing, reason, detail, how):
    """T10: Preserve the existing actionable-default nudge cadence and destination."""
    seats, adapter = standing
    number = _raise_watch(seats, reason, detail=detail)
    assert queue.read(seats.store, "watch")["items"][str(number)]["default"]["how"] == how
    for at, count in [(T0 + 1801, 1), (T0 + 1802, 1), (T0 + 3601, 2)]:
        _nudge(seats, "watch", "items", at=at)
        assert len(adapter.sent) == count
    assert all(row["session"] == HOLDER and f"📥{number}" in row["message"] for row in adapter.sent)


def test_inbox_nudge_does_not_require_a_default_key(standing):
    """T11: An inbox row without watch-specific metadata must still be nudged."""
    seats, adapter = standing
    number = queue.admit(seats.store, "inbox", {"state": "new", "sender": "A program",
                                             "text": "The result is ready."}, now=T0)
    assert "default" not in queue.read(seats.store, "inbox")["items"][str(number)]
    _nudge(seats, "inbox", "undisposed", at=T0 + 1201)
    assert len(adapter.sent) == 1
    assert adapter.sent[0]["session"] == HOLDER
    assert f"📥{number}" in adapter.sent[0]["message"]
