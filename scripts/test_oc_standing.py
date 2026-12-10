"""Standing recovery through Seats and a fake liveness read, and the standing verbs' shapes; nothing goes to a live
agent. The store says who holds each role, `recover.step` is the one pass `ensure` runs, and Workflowy is untouched."""
import json
import time
from types import SimpleNamespace

import pytest

import oc_standing as standing

INBOX_ID = "ses_inbox0001"
ALLOCATOR_ID = "cc-00000000-0000-0000-0000-000000000005"


def test_the_launch_prompt_is_filled_from_the_role_template():
    """handover.fill: the role's template with {number}, {page} and {predecessor} filled, and the carry below it."""
    from engine.seats.handover import FIRST, PAGE_SLOT, fill
    from engine.seats.tenures import Tenure

    template = ("You are **{number}**, Dan's allocator: your page is {page}. Your predecessor: {predecessor}. "
                "Read your job page.")
    first = fill(template, title="Allocator-001", predecessor=None)
    assert first == ("You are **Allocator-001**, Dan's allocator: your page is " + PAGE_SLOT +
                     ". Your predecessor: " + FIRST + ". Read your job page.")
    predecessor = Tenure("allocator", 1, "Allocator-001", ALLOCATOR_ID, "claude", "[ap:9RVJM0]", 1.0)
    later = fill(template, title="Allocator-002", predecessor=predecessor, carry="Two items wait; 5 runs.")
    assert later.startswith("You are **Allocator-002**, Dan's allocator: your page is {{new session page}}. "
                            "Your predecessor: Allocator-001 (page [ap:9RVJM0]).")
    assert later.endswith("## From your predecessor\n\nTwo items wait; 5 runs.")
    with pytest.raises(ValueError, match="launch template is empty"):
        fill("  ", title="Allocator-003", predecessor=predecessor)


def test_read_both_backends_without_guessing_missing_or_legacy_agents(monkeypatch):
    import oc_agy
    import oc_backend
    import oc_client
    import oc_meta
    import oc_seat
    import seat_turn
    from engine.meta import Meta, index
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryOpenCode
    from engine.seats import Seats
    from engine.store import Store
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store

    # Claude: gone/resumable, archived, draining (alive=True!), unknown
    record = {"execution_id": ALLOCATOR_ID, "actual_model": "claude-fable-5-2", "requested_model": "claude-opus-5-5",
              "owner": "gone", "state": "exited", "last_input_uuid": "test", "native_session_state": "idle"}

    def _claude_card():
        owner = record.get("owner")
        archived = bool(record.get("archived"))
        if owner == "unknown" or record.get("state") == "ownership_unknown":
            return make_card1(ALLOCATOR_ID, phase="unknown", lifetime_class="standing", updated_at=T0)
        if owner == "draining":
            return make_card1(ALLOCATOR_ID, phase="done", process_state="draining", lifetime_class="standing", updated_at=T0)
        return make_card1(ALLOCATOR_ID, phase="done", owner_gone=(owner == "gone"), archived=archived,
                          lifetime_class="standing", updated_at=T0)

    def _fake_claude_call(method, **kw):
        if method == "antigravity":
            return oc_agy.connect(wait=False).call(method, **kw)
        if method == "session":
            return {"row": dict(record), "last_receipt": {"completed": True, "status": "completed", "results": []},
                    "recovery": None}
        if method == "state":
            return dict(record)
        if method == "receipt":
            return {"completed": True, "status": "completed", "results": []}
        return []

    fake_host = SimpleNamespace(call=_fake_claude_call)
    monkeypatch.setattr(oc_backend, "connect", lambda **_k: fake_host)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: fake_host)

    # OpenCode: single read through Room + seat_turn.read_state (zero second GET)
    oc_calls = []
    oc_session = {"id": INBOX_ID, "metadata": {"agent": "quick-grok47sub-high", "model": "xai/grok-4.7"},
                  "time": {"created": int(time.time() * 1000)}}
    active_map = {INBOX_ID: {}}

    def fake_get(path, timeout=20):
        oc_calls.append(path)
        if path == f"/api/session/{INBOX_ID}":
            return dict(oc_session)
        if path == "/api/session/active":
            return dict(active_map)
        if path == "/api/debug/location":
            return []
        raise AssertionError(path)

    monkeypatch.setattr(oc_seat, "oc_get", fake_get)
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: [])
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [{"type": "idle"}])
    with Store.open() as store:
        index.ensure(store)
        with store.write("meta") as tx:
            index.put_sessions(tx, [{"id": INBOX_ID, "backend": "opencode", "facts": dict(oc_session)}])

    # Antigravity: owned live, owner=gone, absent, unreachable (never falls into OpenCode 404!)
    agy_id = "agy-11111111-1111-4111-8111-111111111111"
    agy_rec = {"execution_id": agy_id, "owner": "owned", "phase": "waiting", "agent": "quick-neon-xhigh",
               "model": "gemini-4-neon", "reasons": ["1 background task"]}

    def _agy_card():
        try:
            conn = oc_agy.connect(wait=False)
            rec = conn.call("antigravity", operation="state", execution_id=agy_id)
        except Exception:
            return make_card1(agy_id, phase="unknown", updated_at=T0)
        if rec is None:
            return make_card1(agy_id, phase="gone", owner_gone=True, updated_at=T0)
        return make_card1(agy_id, phase=rec.get("phase") or "done", owner_gone=(rec.get("owner") == "gone"),
                          lifetime_class="job", updated_at=T0)

    def _card_for(sid, **_kw):
        if sid == ALLOCATOR_ID:
            return _claude_card()
        if sid == INBOX_ID:
            return make_card1(INBOX_ID, phase="running" if INBOX_ID in active_map else "done", updated_at=T0)
        if sid == agy_id:
            return _agy_card()
        raise AssertionError(sid)

    monkeypatch.setattr(seat_turn, "card", _card_for)

    def _open_standing_meta(**_kw):
        cc_card = _claude_card()
        cc_feed = MemoryClaude()
        cc_feed.put({**record, "id": ALLOCATOR_ID, "card1": cc_card})

        oc_feed = MemoryOpenCode()

        def _oc_session(sid):
            try:
                return oc_seat.oc_get(f"/api/session/{sid}")
            except oc_client.OpenCodeError as exc:
                if getattr(exc, "status", None) == 404:
                    return None
                raise

        oc_feed.session = _oc_session
        oc_feed.card = lambda sid, **_k: make_card1(
            sid, phase="running" if sid in active_map else "done", updated_at=T0
        )

        agy_mem = MemoryAntigravity()
        agy_feed = HostAntigravity(agy_mem)

        def _agy_session(sid):
            conn = oc_agy.connect(wait=False)
            rec = conn.call("antigravity", operation="state", execution_id=sid)
            if rec is None:
                return None
            c = make_card1(sid, phase=rec.get("phase") or "done", owner_gone=(rec.get("owner") == "gone"),
                           lifetime_class="job", updated_at=T0)
            agy_mem.put(sid, **{k: v for k, v in rec.items() if k not in ("id", "execution_id")}, card1=c)
            return HostAntigravity(agy_mem).session(sid)

        agy_feed.session = _agy_session
        s = make_meta_store(sessions=[
            {"id": ALLOCATOR_ID, "backend": "claude", "facts": {**record, "card1": cc_card}},
            {"id": INBOX_ID, "backend": "opencode", "facts": {**oc_session, "card1": make_card1(
                INBOX_ID, phase="running" if INBOX_ID in active_map else "done", updated_at=T0)}},
        ], now=T0)
        return Meta(s, Seats(s), feeds={"claude": cc_feed, "opencode": oc_feed, "antigravity": agy_feed}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", _open_standing_meta)

    claude = standing.read_session(ALLOCATOR_ID)
    assert claude.alive is False and claude.can_resume and claude.model == "anthropic/claude-fable-5-2"
    assert standing.read_session(ALLOCATOR_ID, resumable=True).alive
    record["archived"] = {"at": 10}
    assert not standing.read_session(ALLOCATOR_ID, resumable=True).can_resume
    record["archived"] = None
    record["owner"] = "draining"
    record["state"] = "exited_draining"
    assert standing.read_session(ALLOCATOR_ID).alive is True
    record["owner"] = "unknown"
    record["state"] = "ownership_unknown"
    assert standing.read_session(ALLOCATOR_ID).alive is None

    got_running = standing.read_session(INBOX_ID)
    assert got_running == standing.SessionReading(True, "alive (running)", "quick-grok47sub-high", "xai/grok-4.7")
    assert oc_calls.count(f"/api/session/{INBOX_ID}") == 1

    active_map.clear()
    got_done = standing.read_session(INBOX_ID)
    assert got_done == standing.SessionReading(True, "alive (done)", "quick-grok47sub-high", "xai/grok-4.7")

    monkeypatch.setattr(oc_seat, "oc_get", lambda *_a, **_k: (_ for _ in ()).throw(
        oc_client.OpenCodeError(404, "SessionNotFoundError", "gone")))
    assert standing.read_session(INBOX_ID).alive is False
    monkeypatch.setattr(oc_seat, "oc_get", lambda *_a, **_k: (_ for _ in ()).throw(ConnectionError("503")))
    assert standing.read_session(INBOX_ID).alive is None

    monkeypatch.setattr(oc_agy, "connect", lambda **_k: SimpleNamespace(
        call=lambda _m, operation=None, **_p: {"rows": [agy_rec]} if operation == "select" else (
            None if operation == "receipt" else agy_rec)))
    got_agy = standing.read_session(agy_id)
    assert got_agy == standing.SessionReading(True, "alive (waiting)", "quick-neon-xhigh", "antigravity/gemini-4-neon")
    agy_rec["owner"], agy_rec["phase"] = "gone", "done"
    gone_agy = standing.read_session(agy_id)
    assert gone_agy.alive is False and gone_agy.can_resume is False
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: SimpleNamespace(
        call=lambda _m, operation=None, **_p: {"rows": []} if operation == "select" else None))
    assert standing.read_session(agy_id).alive is False
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: (_ for _ in ()).throw(
        oc_backend.SeatError("❌ no host", oc_backend.EXIT_NO_HOST)))
    assert standing.read_session(agy_id).alive is None


# --------------------------------------------------------------------- the native Antigravity identity

AGY_ID = "agy-11111111-2222-4333-8444-555555555555"


class FakeAgyHost:
    """The small native record read_session reads: antigravity state by exact execution id (no ACP process)."""

    def __init__(self, record: dict):
        self.record = record
        self.health = {"antigravity_interface": True}

    def call(self, method, operation=None, **params):
        assert (method, operation) == ("antigravity", "state")
        return dict(self.record) if params.get("execution_id") == self.record["execution_id"] else None


def agy_record(**fields) -> dict:
    record = {"execution_id": AGY_ID, "owner": "owned", "state": "ready", "role": "Manager", "generation": 3,
              "durability": "verified", "native_session_id": "native-0001", "last_input_uuid": "u0", **fields}
    # The real Runtime supplies its typed phase. This fixture now includes that
    # existing wire field instead of asking standing's reader to reclassify state.
    record.setdefault("phase", "unknown" if record["owner"] == "unknown" else
                      "attention" if record["owner"] == "gone" else
                      "done" if record["state"] == "ready" else "starting")
    return record


def agy_host(monkeypatch, record: dict | None = None, *, error: Exception | None = None) -> list:
    """Patch the native host + real Room/Meta boundary and record every OpenCode read: an agy- session never falls through."""
    import oc_agy
    import oc_client
    import oc_meta
    import seat_turn
    from engine.meta import Meta
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store

    rec = record or agy_record()
    if error is not None:
        def connect(*_a, **_k):
            raise error
    else:
        host = FakeAgyHost(rec)

        def connect(*_a, **_k):
            return host

    def _card_for():
        if error is not None or rec.get("owner") == "unknown":
            return make_card1(AGY_ID, phase="unknown", lifetime_class="manager", updated_at=T0)
        lclass = "manager" if rec.get("role") == "Manager" else "job"
        ph = "done" if rec.get("owner") == "gone" else (rec.get("phase") or "done")
        return make_card1(AGY_ID, phase=ph, owner_gone=(rec.get("owner") == "gone"),
                          lifetime_class=lclass, updated_at=T0)

    def _open_agy_meta(**_kw):
        agy_mem = MemoryAntigravity()
        agy_feed = HostAntigravity(agy_mem)
        if error is not None:
            def _boom(*_a, **_k):
                raise error
            agy_feed.session = _boom
        else:
            c = _card_for()
            agy_mem.put(AGY_ID, **{k: v for k, v in rec.items() if k not in ("id", "execution_id")},
                        occupied=(rec.get("owner") != "gone"), card1=c)
        s = make_meta_store(
            sessions=[] if error is not None else [{"id": AGY_ID, "backend": "antigravity",
                                                    "facts": {**rec, "card1": _card_for()}}],
            silent_feeds=("antigravity",) if error is not None else (),
            now=T0,
        )
        return Meta(s, Seats(s), feeds={"antigravity": agy_feed}, clock=lambda: T0)

    monkeypatch.setattr(oc_agy, "connect", connect)
    monkeypatch.setattr(oc_meta, "open_meta", _open_agy_meta)
    monkeypatch.setattr(seat_turn, "card", lambda sid, **_k: _card_for())
    looked = []
    monkeypatch.setattr(oc_client, "oc_request", lambda *a, **k: (looked.append((a, k)), (404, {}))[1])
    return looked


@pytest.mark.parametrize("runtime, variable, expected", [
    ("claude", "CC_CONTEXT_EXECUTION_ID", ALLOCATOR_ID),
    ("opencode", "OPENCODE_SESSION_ID", INBOX_ID),
    ("antigravity", "AGY_CONTEXT_EXECUTION_ID", AGY_ID),
])
def test_caller_session_follows_the_nearest_runtime(monkeypatch, runtime, variable, expected):
    import oc_doorbell

    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: runtime)
    for name, value in (("CC_CONTEXT_EXECUTION_ID", "cc-99999999-0000-0000-0000-000000000009"),
                        ("OPENCODE_SESSION_ID", "ses_other0001"),
                        ("AGY_CONTEXT_EXECUTION_ID", "agy-99999999-2222-4333-8444-555555555555"),
                        (variable, expected)):
        monkeypatch.setenv(name, value)
    assert standing.caller_session() == expected


@pytest.mark.parametrize("state", ["ready", "starting", "initializing"])
def test_an_antigravity_session_reads_alive_from_its_own_host_never_opencode(monkeypatch, state):
    looked = agy_host(monkeypatch, agy_record(state=state))
    assert standing.read_session(AGY_ID).alive is True
    assert looked == []


@pytest.mark.parametrize("case", ["ownership-unknown", "unread-host"])
def test_antigravity_liveness_is_unknown_not_an_opencode_404(monkeypatch, case):
    import oc_backend

    if case == "ownership-unknown":
        looked = agy_host(monkeypatch, agy_record(owner="unknown"))
    else:
        looked = agy_host(monkeypatch, error=oc_backend.SeatError("no Antigravity host", oc_backend.EXIT_NO_HOST))
    assert standing.read_session(AGY_ID).alive is None
    assert looked == []


def test_a_proved_gone_antigravity_manager_reads_as_resumable(monkeypatch):
    agy_host(monkeypatch, agy_record(owner="gone", state="closed"))
    gone = standing.read_session(AGY_ID)
    assert (gone.alive, gone.can_resume) == (False, True)
    assert standing.read_session(AGY_ID, resumable=True).alive is True


@pytest.fixture
def recovery(monkeypatch):
    """Seats' tenures for both held roles (the store is who holds them), the inbox alive, the allocator proved gone,
    and a starter that records the handover's page and seat start (never a live seat)."""
    from engine.seats import handover, Seats

    now = time.time()
    s = Seats.open()
    s.hand_over("inbox", to=INBOX_ID, page="[ap:P4IUX5]", now=now - 7200)
    s.hand_over("allocator", to=ALLOCATOR_ID, page="[ap:9RVJM0]", now=now - 7200)
    calls = []

    def read_session(sid, **_k):
        if sid == ALLOCATOR_ID:
            return standing.SessionReading(False, "its Claude session is gone")
        return standing.SessionReading(True, "alive")
    monkeypatch.setattr(standing, "read_session", read_session)

    class Starter:
        """A prepared handover's world: the template, its page and the seat start, recorded (never a live seat)."""

        def pick(self, role):
            return "quick-sol62-high", "fable52-max (claude wall)"

        def template(self, role):
            return ("You are **{number}**, Dan's allocator: your page is {page}. Your predecessor: {predecessor}. "
                    "Read your job page, then `oc.sh standing holder allocator`.")

        def page(self, role, title, text):
            calls.append(("page", title, text))
            return "[ap:NEW77]"

        def start(self, role, page, title, agent, *, explicit):
            calls.append(("start", role.name, page, title, agent, explicit))
            return "ses_successor0002"

    monkeypatch.setattr(handover, "RealStarter", Starter)
    return calls


def test_dry_run_is_read_only_and_says_what_recovery_would_do(recovery, capsys):
    from engine.seats import Seats

    assert standing.main(["ensure", "--dry-run"]) == 0
    text = capsys.readouterr().out
    assert "inbox: Inbox-001 left alone: alive" in text
    assert "allocator: Allocator-001 its Claude session is gone; would hand it over (recovered)" in text
    assert recovery == []                     # nothing written or started
    assert Seats.open().holder("allocator").session == ALLOCATOR_ID


def test_ensure_json_reports_the_one_recovery_pass_as_strings(recovery, capsys):
    assert standing.main(["ensure", "--dry-run", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["dry_run"] is True and isinstance(output["recovery"], list)
    assert any(isinstance(line, str) and "allocator" in line and "would hand it over" in line
               for line in output["recovery"])


def test_ensure_keeps_the_keepers_deadline_so_an_unreachable_workflowy_before_any_write_waits(
        recovery, monkeypatch, capsys):
    """[ap:RKOXZ0]: the keeper runs its recovery look as this command in its own child, so the look keeps the pass's
    reading: a Workflowy call with no answer before anything was written is "waits" (no attempt recorded, nobody
    told), never "failed, told the primary". The template read stands in for a real client's: under a pass it trips the
    PassDeadline (WorkflowyUnreachable), outside one the client's own timeout is all there is."""
    from engine.seats import Seats, handover, recover
    from workflowy_invocation import current_pass_deadline

    class Unanswered(handover.RealStarter):           # the fixture's starter, its template read unanswered
        def template(self, role):
            deadline = current_pass_deadline()
            if deadline is None:
                raise TimeoutError("the daemon did not answer the node read")
            raise deadline.expire("node read")
    monkeypatch.setattr(handover, "RealStarter", Unanswered)
    assert standing.main(["ensure"]) == 0
    text = capsys.readouterr().out
    assert "allocator: Allocator-001 its Claude session is gone; recovery waits: " in text and "node read" in text
    store = Seats.open().store
    assert recover.attempts(store, "allocator") == [] and recovery == []   # no attempt, no page, no start
    assert Seats.open().holder("allocator").session == ALLOCATOR_ID


def test_apply_hands_a_proved_dead_allocator_over_and_leaves_the_living_inbox(recovery, capsys):
    from engine.seats import Seats

    assert standing.main(["ensure"]) == 0
    text = capsys.readouterr().out
    assert "allocator: Allocator-001 its Claude session is gone; recovered: Allocator-002 on quick-sol62-high" in text
    assert not any(entry[0] == "wake" for entry in recovery)   # no timer-style wake: the keeper wakes holders
    page_call = next(entry for entry in recovery if entry[0] == "page")
    assert page_call[1] == "Allocator-002" and "You are **Allocator-002**" in page_call[2]
    assert ("start", "allocator", "[ap:NEW77]", "Allocator-002", "quick-sol62-high", False) in recovery
    holder = Seats.open().holder("allocator")
    assert (holder.title, holder.session) == ("Allocator-002", "ses_successor0002")
    assert Seats.open().holder("inbox").session == INBOX_ID


def test_a_failed_start_leaves_the_old_holder_in_place_and_fails_the_pass(recovery, monkeypatch, capsys):
    from engine.seats import handover, Seats

    def start(self, role, page, title, agent, *, explicit):
        raise RuntimeError("send failed")
    monkeypatch.setattr(handover.RealStarter, "start", start)
    assert standing.main(["ensure"]) == 2     # a failed successor start is reported as a failed pass
    text = capsys.readouterr().out
    assert "allocator: Allocator-001 its Claude session is gone; the successor's start failed, told the primary" in text
    assert Seats.open().holder("allocator").session == ALLOCATOR_ID   # nothing was stood down or replaced


STATUS_KEYS = ("status", "state", "reason", "session", "page", "title", "agent", "started_at", "last_wake_at",
               "next_wake_at", "due_at", "open", "unhandled", "out", "host", "alive", "facts", "holder")


def test_health_json_is_the_status_shape_every_role_reading_shares(recovery, capsys):
    from engine.meta import _lifecycle, index
    from engine.seats import Seats
    from fixtures.w1_fixtures import make_card1, plant_heartbeat
    now = time.time()
    s = Seats.open()
    plant_heartbeat(s.store, at=now)                  # the keeper ran: readings are the roles', not W5's unknown
    index.ensure(s.store)                             # the inbox holder is an open OpenCode session in the index
    card = make_card1(INBOX_ID, phase="done", updated_at=now)
    with s.store.write("meta") as tx:
        index.put_sessions(tx, [_lifecycle(
            {"id": INBOX_ID, "backend": "opencode", "created": now, "recency": now, "updated_at": now,
             "facts": {"card1": card}, "busy": 0, "tracked": 1, "archived": 0, "place": "UNPLACED",
             **card.get("identity", {})}, now=now)])
        index.set_cursor(tx, "opencode", "0", now=now)
        index.set_cursor(tx, "opencode.history", "0", now=now)
    assert standing.main(["health", "--json", "--no-host"]) == 0
    readings = json.loads(capsys.readouterr().out)
    assert set(readings) == {"inbox", "allocator", "primary", "watch"}
    for name, reading in readings.items():
        assert set(STATUS_KEYS) <= set(reading), name
        assert reading["status"] == reading["state"], name
    inbox = readings["inbox"]
    assert (inbox["status"], inbox["session"], inbox["title"]) == ("covering", INBOX_ID, "Inbox-001")
    assert inbox["holder"]["session"] == INBOX_ID and isinstance(inbox["facts"], dict)
    assert readings["primary"]["status"] == "unknown"     # adopted, never read yet


def test_done_names_its_duty_and_next_due_from_the_holders_own_session(recovery, monkeypatch, capsys):
    monkeypatch.setattr(standing, "caller_session", lambda: ALLOCATOR_ID)
    assert standing.main(["done", "allocator", "wake", "--next", "15m"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("allocator: wake done; next due ")
    from engine.seats import Seats, clock
    assert clock.duty(Seats.open().store, "allocator", "wake")["due_at"]


def test_a_batch_duty_is_never_reported_done_by_a_holder(recovery, monkeypatch, capsys):
    monkeypatch.setattr(standing, "caller_session", lambda: INBOX_ID)
    assert standing.main(["done", "inbox", "batch"]) == 2
    assert "nobody reports it done" in capsys.readouterr().err


def test_ack_from_any_but_the_primary_is_refused(recovery, monkeypatch, capsys):
    monkeypatch.setattr(standing, "caller_session", lambda: INBOX_ID)
    assert standing.main(["ack", "1"]) == 6
    assert "only the primary acknowledges coverage (nobody holds it); nothing changed" in capsys.readouterr().out


def test_boot_wait_retries_until_the_tab_answers_or_the_short_budget_expires():
    clock = [0]
    probes = iter(["OpenCode is not answering", "the Claude host is not answering", "no Workflowy tab is connected", None])

    def sleep(seconds):
        clock[0] += seconds

    assert standing.wait_ready(lambda: next(probes), seconds=20, clock=lambda: clock[0], sleep=sleep) is None
    assert clock == [15]
    assert standing.wait_ready(lambda: "no Workflowy tab is connected", seconds=2,
                               clock=lambda: clock[0], sleep=sleep) == "no Workflowy tab is connected"
    assert clock == [17]


def test_ensure_exit_code_uses_typed_step_result_not_line_wording(monkeypatch, capsys):
    from engine.seats.recover import StepResult
    monkeypatch.setattr(standing, "ensure_result",
                        lambda dry_run: StepResult(lines=("allocator: custom non-matching failure message",), failed=True))
    assert standing.main(["ensure"]) == 2
    assert "custom non-matching failure message" in capsys.readouterr().out
    monkeypatch.setattr(standing, "ensure_result",
                        lambda dry_run: StepResult(lines=("allocator: start failed text but typed ok",), failed=False))
    assert standing.main(["ensure"]) == 0
