"""oc_steer --sid on a seat the scripts started (`oc_seat dispatch`, fork, quick), offline.

Such a seat is a TOP-LEVEL session (no parentID) whose metadata says `kind: seat|helper`; it must be steered as a WORKER:
an idle one refused unless --force, the steers_received reminder added, --record placed under its socket (taken from
its metadata). A Conductor (`kind: conductor`) stays a Conductor steer. OpenCode, Workflowy and the record are faked."""
import asyncio
import io
import time
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

import oc_steer
from fixtures.w1_fixtures import plant_heartbeat
from test_workflowy_invocation import adapter, Peer, serving  # noqa: F401 — parametrized real adapters

REAL_RECORD = oc_steer.record_steer

PROG = "[ap:PROG01]"
TEXT = "Hold the second wave until the audit lands."
UNKNOWN = {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"}


class _NoWorkflowy:
    async def __aenter__(self):
        raise RuntimeError("Workflowy not reachable in this test")

    async def __aexit__(self, *a):
        return False


def dispatched(sid="ses_disp0000000000000001", **md) -> dict:
    meta = {"kind": "seat", "fresh": True, "seat_role": "worker", "program": PROG, "socket": "[ap:SOCK01]",
            "agent": "glm52", "conductor_sid": "ses_cond0000000000000001", "conductor_n": 3}
    meta.update(md)
    return {"id": sid, "title": f"{PROG} ▸ worker · U3", "metadata": meta, "time": {"created": 1, "updated": 1}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = SimpleNamespace(sessions=[], status={}, sent=[], recorded=[], resumed=[], stamps=[])
    monkeypatch.setattr(oc_steer, 'resume_card', lambda root, **kw: e.resumed.append((root, kw)))

    async def verified(nnn, source, **k):
        return "ok", nnn

    async def record(*a, **k):
        e.recorded.append((a, k))
        return '{"success": true, "ap_id": "STEER1"}'

    def prompt(sid, message, delivery="steer", metadata=None):
        e.sent.append((sid, message, delivery))
        e.stamps.append((metadata or {}).get("stamp"))
        return 200, {"id": "msg_1"}

    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: e.sessions)
    monkeypatch.setattr(oc_steer, "oc_status", lambda: (True, dict(e.status)))
    monkeypatch.setattr(oc_steer, "oc_prompt", prompt)
    monkeypatch.setattr(oc_steer, "confirm_prompt", lambda sid, mid: ("delivered", f"{mid} in the history"))
    monkeypatch.setattr(oc_steer, "verify_manager_session", verified)
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(UNKNOWN))   # never this test run's own session
    monkeypatch.setattr(oc_steer, "record_steer", record)
    monkeypatch.setattr(oc_steer, "Workflowy", _NoWorkflowy)
    monkeypatch.setattr(oc_steer, "WorkflowyHTTP", _NoWorkflowy)   # the record home's cache read: never the daemon
    e.file = tmp_path / "steer.md"
    e.file.write_text(TEXT, encoding="utf-8")
    return e


def steer(env, **kw) -> tuple[int, str]:
    base = dict(program=PROG, file=str(env.file), rules=True, asks=False, sid=None, session="183", remember=False,
                record=False, socket=None, force=False, no_reminder=False, queue=False, max=3000.0, dry_run=False)
    base.update(kw)
    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_steer.run(SimpleNamespace(**base)))
    return code, out.getvalue()


def test_who_counts_as_a_worker():
    assert oc_steer.is_worker_session(dispatched())
    assert oc_steer.is_worker_session(dispatched(kind="helper"))
    assert oc_steer.is_worker_session({"id": "ses_x", "parentID": "ses_p"})            # a child session
    assert oc_steer.is_worker_session({"id": "ses_q", "metadata": {"kind": "seat", "quick": True}})
    assert not oc_steer.is_worker_session({"id": "ses_c", "metadata": {"kind": "conductor"}})
    assert not oc_steer.is_worker_session({"id": "ses_n"})
    assert oc_steer.seat_socket(dispatched()) == "[ap:SOCK01]"
    assert oc_steer.seat_socket(dispatched(socket="JOB002")) == "[ap:JOB002]"
    assert oc_steer.seat_socket(dispatched(socket=None)) is None


def test_an_idle_dispatched_seat_is_refused_unless_force(env):
    s = dispatched()
    env.sessions = [s]
    code, out = steer(env, sid=s["id"])
    assert code == 1 and "the worker is idle" in out and env.sent == []
    assert f"STEER → worker [ap:SOCK01] in {PROG} ({s['id']})" in out and "oc.sh seat resume" in out
    assert TEXT not in out and "=" * 10 not in out and "-" * 10 not in out
    code, out = steer(env, sid=s["id"], force=True)
    assert code == 0, out
    assert oc_steer.WORKER_REMINDER in env.sent[0][1]


def test_a_batch_can_wake_the_registered_inbox_by_its_standings_page(env, monkeypatch):
    """U06 [ap:C7MJ6Y] §6.3 (C5/C6): naming the inbox's standing page routes through run_manager -> run_inbox (never
    bypassing policy/admission via Seats.deliver), while non-Manager standing roles (allocator) deliver via Seats."""
    from engine.seats import Seats, health
    from test_engine_seats import wired

    inbox_page = "[ap:INBX01]"
    inbox_seat = dispatched(sid="ses_inbox1", socket=None, program=None)
    alloc_page = "[ap:ALLOC1]"
    alloc_seat = dispatched(sid="ses_alloc1", socket=None, program=None)
    env.sessions = [inbox_seat, alloc_seat]
    s, backend = wired()
    s.hand_over("inbox", to=inbox_seat["id"], page=inbox_page, tell=False)
    s.hand_over("allocator", to=alloc_seat["id"], page=alloc_page, tell=False)
    plant_heartbeat(s.store, at=time.time())   # the keeper ran: the inbox reads its tenure, never W5's unknown
    monkeypatch.setattr(health, "_alive", lambda session: (True, "alive (OpenCode)"))   # its dispatched seat is live
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls, roles=None: s))   # the steer's Seats: this store, this Door

    # Inbox tenure page routes through run_manager -> run_inbox (admits 📥1, never bypasses policy via Seats.deliver)
    code, out = steer(env, program=inbox_page, rules=False, asks=True, record=True)
    assert code == 0 and f"STEER → Inbox-001 📥1 ({inbox_seat['id']})" in out and "delivered" in out, out
    assert backend.sent == [] and env.sent and env.sent[0][0] == inbox_seat["id"]
    assert env.recorded and env.recorded[0][1]["parent"] == inbox_page

    # Non-Manager standing role (allocator) delivers via run_standing -> Seats.deliver with trimmed header + address
    env.sent.clear()
    env.recorded.clear()
    code, out = steer(env, program=alloc_page, rules=False, asks=True, record=True,
                      relay={"number": "316", "via": "Inbox-005"})
    assert code == 0 and f"STEER → the allocator (Allocator-001, {alloc_seat['id']}) · from" in out, out
    assert "address: role:allocator" in out and "=" * 10 not in out and "delivered" in out, out
    message = (f"Manager-Session-316 writes: {TEXT} (from Manager-Session-316 via Inbox-005, not Dan; reply with "
               f"oc.sh steer --manager)")
    [sent] = backend.sent
    assert sent["session"] == alloc_seat["id"] and sent["message"] == message
    assert env.sent == [] and env.recorded == [] and not env.resumed


def test_a_busy_dispatched_seat_gets_the_reminder_and_the_record_lands_under_its_socket(env):
    s = dispatched()
    env.sessions, env.status = [s], {s["id"]: "busy"}
    code, out = steer(env, sid=s["id"], record=True)
    assert code == 0, out
    sid, message, delivery = env.sent[0]
    assert sid == s["id"] and delivery == "steer" and oc_steer.WORKER_REMINDER in message
    assert env.recorded[0][1] == {"worker_socket": "[ap:SOCK01]", "is_worker": True}
    assert f"STEER → worker [ap:SOCK01] in {PROG} ({s['id']})" in out and "📨 recorded under [ap:SOCK01]" in out


def test_dans_and_manager_words_record_under_the_workers_socket_without_the_flag(env, monkeypatch):
    """Dan's words and the Manager's own words leave records under the OpenCode worker's socket, separately labelled."""
    s = dispatched()
    env.sessions, env.status = [s], {s["id"]: "busy"}
    code, out = steer(env, sid=s["id"])                                       # Dan's ruling relayed, no --record
    assert code == 0, out
    assert env.recorded[0][1] == {"worker_socket": "[ap:SOCK01]", "is_worker": True}
    assert "📨 recorded under [ap:SOCK01]" in out and "Dan rules · relayed by Manager-Session-183" in out
    assert oc_steer.dans_words(env.recorded[0][0][4])
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(MANAGER))
    code, out = steer(env, sid=s["id"], rules=False, asks=True)               # the Manager's own words
    assert code == 0 and len(env.recorded) == 2 and "📨 recorded under [ap:SOCK01]" in out, out
    assert env.recorded[1][1] == {"worker_socket": "[ap:SOCK01]", "is_worker": True}
    assert not oc_steer.dans_words(env.recorded[1][0][4])
    caller = {"kind": "conductor", "conversation": "ses_caller", "label": "Conductor -003 of [ap:PROG01]",
              "program": PROG}
    monkeypatch.setattr(oc_steer, "identify", lambda: caller)
    code, out = steer(env, sid=s["id"], rules=False, asks=True, session=None)
    assert code == 0 and len(env.recorded) == 2 and "📨 recorded under" not in out, out


@pytest.mark.parametrize("fork", [False, True])
@pytest.mark.parametrize("session", ["183", "183-a"])
def test_manager_and_fork_words_record_by_default_into_an_opencode_conductor(env, monkeypatch, fork, session):
    c = {"id": "ses_cond1", "metadata": {"kind": "conductor"}}
    env.sessions = [c]
    sender = {"kind": "session" if fork else "manager", "conversation": "ses_caller", "fork": fork,
              "stamp": session, "label": "session ses_caller"}
    monkeypatch.setattr(oc_steer, "identify", lambda: sender)
    code, out = steer(env, sid=c["id"], session=session, rules=False, asks=True)
    assert code == 0 and "📨 recorded under" in out, out
    assert len(env.recorded) == 1 and env.recorded[0][1]["parent"] == PROG
    message = env.recorded[0][0][4]
    assert message.startswith("session ses_caller writes:" if fork else f"Manager-Session-{session} writes:")
    assert not oc_steer.dans_words(message)


def test_socket_flag_beats_the_metadata_and_no_reminder_is_honoured(env):
    s = dispatched()
    env.sessions, env.status = [s], {s["id"]: "busy"}
    code, out = steer(env, sid=s["id"], record=True, socket="[ap:OTHER1]", no_reminder=True)
    assert code == 0, out
    assert oc_steer.WORKER_REMINDER not in env.sent[0][1]
    assert env.recorded[0][1]["worker_socket"] == "[ap:OTHER1]"


def test_a_routed_conductor_steer_carries_the_close_line_once(env):
    env.file.write_text("Routed here by forklift X (ses_x), because overlap.\n", encoding="utf-8")
    c = {"id": "ses_cond0000000000000001", "title": "Conductor -003", "metadata": {"kind": "conductor"},
         "time": {"created": 1, "updated": 1}}
    env.sessions = [c]
    code, out = steer(env, sid=c["id"])
    assert code == 0, out
    sent = env.sent[0][1]
    assert oc_steer.RELAY_CLOSE in sent
    assert sent.count("never name the fork as that launcher") == 1
    again = oc_steer.close_relayed_ask(sent)
    assert again.count("never name the fork as that launcher") == 1
    assert oc_steer.close_relayed_ask("an ordinary correction") == "an ordinary correction"


def test_a_conductor_is_still_steered_as_a_conductor(env, monkeypatch):
    paused_program_meta(monkeypatch, paused=False)         # an unpaused program: its ruling stamps (A2 as amended)
    c = {"id": "ses_cond0000000000000001", "title": "Conductor -003", "metadata": {"kind": "conductor"},
         "time": {"created": 1, "updated": 1}}
    env.sessions = [c]
    code, out = steer(env, sid=c["id"], record=True)
    assert code == 0, out
    assert oc_steer.WORKER_REMINDER not in env.sent[0][1] and "WORKER" not in out
    assert env.recorded[0][1] == {"worker_socket": None, "is_worker": False, "parent": PROG}   # Workflowy down: the root
    assert env.resumed == [(PROG, {'halted_only': True})]


INBOX_CALLER = {"conversation": "ses_inbox00000000000000001", "backend": "opencode", "manager": False, "numbers": [],
                "kind": "inbox", "label": "Inbox-001", "reply": "oc.sh steer --manager", "program": None,
                "socket": "[ap:INBX01]", "inbox": {"session": "ses_inbox00000000000000001", "title": "Inbox-001",
                                                   "page": "[ap:INBX01]", "current": True, "stopped": False}}


def test_the_inbox_agent_rules_a_program_only_under_dans_standing_permission(env, monkeypatch):
    c = {"id": "ses_cond0000000000000001", "title": "Conductor -003", "metadata": {"kind": "conductor"},
         "time": {"created": 1, "updated": 1}}
    env.sessions = [c]
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(INBOX_CALLER))
    code, out = steer(env, sid=c["id"], session=None, under="[ap:9YT8P2]")
    assert code == 0, out
    (sid, message, _), = env.sent
    assert sid == c["id"] and message == (f"Inbox-001 rules, under [ap:9YT8P2]: {TEXT} (from Inbox-001, not Dan; "
                                          "reply with oc.sh steer --manager)")
    assert "Inbox-001 rules, under [ap:9YT8P2] · its own, under Dan's standing permission" in out
    assert env.stamps[-1]["kind"] == "relay"
    for under in (None, "[ap:OTHER1]"):                    # any other ruling from it: refused, nothing sent
        code, out = steer(env, sid=c["id"], session=None, under=under)
        assert code == 1 and "REFUSED: Inbox-001 cannot rule here" in out and len(env.sent) == 1
    monkeypatch.setattr(oc_steer, "identify", lambda: {**INBOX_CALLER, "inbox": {"current": False, "stopped": True}})
    code, out = steer(env, sid=c["id"], session=None, under="[ap:9YT8P2]")   # a stood-down predecessor
    assert code == 1 and "only the current inbox agent rules" in out and len(env.sent) == 1
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(INBOX_CALLER))
    code, out = steer(env, sid=c["id"], session=None, rules=False, asks=True)   # its own words, as ever
    assert code == 0 and env.sent[-1][1] == (f"Inbox-001 writes: {TEXT} (from Inbox-001, not Dan; reply with "
                                             "oc.sh steer --manager)")


def test_the_inbox_agent_never_rules_a_manager(env, monkeypatch):
    manager_world(env, monkeypatch, INBOX_CALLER, inbox=False)
    for under in ("[ap:9YT8P2]", None):
        code, out = steer(env, program=None, manager="primary", session=None, rules=True, under=under)
        assert code == 1 and "REFUSED" in out and env.sent == [] and env.recorded == []


@pytest.mark.parametrize("allocator", [False, True])
def test_an_opencode_manager_is_steered_under_the_rules(env, monkeypatch, allocator):
    import oc_common
    import oc_managers
    mgr = {"id": "ses_mgr0000000000000260", "agent": "manager", "title": "Manager-Session-260",
           "time": {"created": 1, "updated": 2}}
    env.sessions, env.status = [mgr], {mgr["id"]: "busy"}
    conv = {"id": mgr["id"], "backend": "opencode", "numbers": ["260"], "title": mgr["title"], "status": "busy",
            "busy": True, "active_at": 2}
    pages = oc_common.sub_session_pages([{"name": "[ap:PG260A] 🟢 Sub-session 260-a · Residue + Board", "uuid": "u"}])
    state = oc_managers.assemble((260, {"uuid": "dock-260"}), pages, {mgr["id"]: conv},
                                 {"claude": True, "opencode": True},
                                 {"conversation": None, "backend": None, "manager": None, "numbers": []})

    async def fixed(**k):
        return state
    monkeypatch.setattr(oc_managers, "manager_state", fixed)
    code, out = steer(env, program=None, manager="260", session="260-a", rules=False, asks=True, record=True,
                      allocator=allocator)
    assert code == 0, out
    sid, message, delivery = env.sent[0]
    assert sid == mgr["id"] and delivery == "steer"
    assert message == (f"Seat allocator writes: {TEXT} (from Seat allocator, not Dan)" if allocator else
                       f"Manager-Session-260-a writes: {TEXT} (from Manager-Session-260-a, not Dan; reply with oc.sh "
                       "steer --manager 260-a)")
    if allocator:
        assert env.stamps == [{"v": 1, "kind": "steer", "sender": "allocator", "sender_kind": "allocator"}]
    assert "✅ delivered:" in out and "🛎️" not in out and not env.resumed
    assert env.recorded[0][1]["parent"] == "dock-260" and "WORKER" not in out and TEXT not in out
    code, out = steer(env, sid=mgr["id"], session="259")                 # --sid on it: the same rules
    assert code == 0 and len(env.sent) == 2, out
    assert env.sent[-1][0] == mgr["id"]
    assert env.sent[-1][1] == f"Dan rules: {TEXT} (relayed by Manager-Session-259; reply with oc.sh steer --manager 259)"


@pytest.mark.parametrize('state', ['pending', 'missing'])
def test_unconfirmed_conductor_delivery_never_stamps(env, monkeypatch, state):
    env.sessions = [{'id': 'ses_cond1', 'metadata': {'kind': 'conductor'}}]
    monkeypatch.setattr(oc_steer, 'confirm_prompt', lambda *a: (state, 'not delivered'))
    steer(env, sid='ses_cond1')
    assert not env.resumed


def test_worker_and_dry_run_never_stamp_program_resume(env):
    s = dispatched()
    env.sessions, env.status = [s], {s['id']: 'busy'}
    assert steer(env, sid=s['id'])[0] == 0 and not env.resumed
    env.sessions = [{'id': 'ses_cond1', 'metadata': {'kind': 'conductor'}}]
    assert steer(env, sid='ses_cond1', dry_run=True)[0] == 0 and not env.resumed


def test_explicit_legacy_registry_conductor_stamps_without_extra_root_read(env, monkeypatch):
    from test_oc_launch_claude import root_note
    reads = []
    class WF:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def read_note(self, root):
            reads.append(root)
            return PROG, root_note()
    monkeypatch.setattr(oc_steer, 'Workflowy', WF)
    paused_program_meta(monkeypatch, paused=False, sid='ses_old1',
                        title=PROG + '-001 · old unlabelled Conductor', metadata={})
    env.sessions = [{'id': 'ses_old1', 'title': PROG + '-001 · old unlabelled Conductor'}]
    assert steer(env, sid='ses_old1')[0] == 0
    assert reads == [] and env.resumed == [(PROG, {'halted_only': True})]


def test_delivered_steer_recovers_only_the_lost_record(env, adapter, monkeypatch):
    s = dispatched()
    env.sessions, env.status = [s], {s['id']: 'busy'}
    peer = Peer('lost', fault_on=('anchor', 'point.capture'))
    monkeypatch.setattr(oc_steer, 'record_steer', REAL_RECORD)
    with serving(peer) as url:
        monkeypatch.setattr(oc_steer, 'Workflowy', lambda: adapter(url))
        code, out = steer(env, sid=s['id'], record=True)
    assert code == 0, out
    assert len(env.sent) == 1
    captures = [r for r in peer.requests if r['params']['arguments']['verb'] == 'point.capture']
    assert len(captures) == 2
    first, second = [r['params']['arguments']['params'] for r in captures]
    assert "record_kind" not in first and "record_kind" not in second
    assert first["ap_id"] == second["ap_id"] == "auto"
    assert first['_nexus']['invocation_id'] == second['_nexus']['invocation_id']
    assert second['_nexus']['intent'] == 'recover'
    assert len([e for e in peer.effects if e[:2] == ('anchor', 'point.capture')]) == 1


# ------------------------------------------------------------------------------------ the true sender

import oc_common  # noqa: E402
import oc_managers  # noqa: E402

ME = "cc-1234abcd-0000-4000-8000-000000000001"


def identity(record):
    return oc_managers.identity_of({"conversation": ME, "backend": "claude", "manager": False, "numbers": []}, record)


CONDUCTOR = identity({"role": "conductor", "program": PROG, "labels": {"registry_n": 3}})
WORKER = identity({"role": "worker", "program": PROG, "socket": "[ap:SOCK09]"})
MANAGER = {"conversation": "cc-mgr", "backend": "claude", "manager": True, "numbers": ["183"], "kind": "manager"}


@pytest.mark.parametrize("caller", [UNKNOWN, CONDUCTOR, MANAGER])
def test_allocator_send_needs_no_manager_stamp_and_keeps_its_identity(env, monkeypatch, caller):
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(caller))
    monkeypatch.setattr(oc_steer, "manager_session_and_source", lambda *_: pytest.fail("no Manager stamp needed"))
    env.sessions = [{"id": "ses_cond1", "metadata": {"kind": "conductor"}}]
    code, out = steer(env, sid="ses_cond1", allocator=True, rules=False, asks=True, session=None, record=True)
    message = f"Seat allocator writes: {TEXT} (from Seat allocator, not Dan)"
    assert code == 0, out
    assert env.sent == [("ses_cond1", message, "steer")]
    assert env.stamps == [{"v": 1, "kind": "steer", "sender": "allocator", "sender_kind": "allocator"}]
    assert env.recorded[0][0][4] == message


def as_sender(monkeypatch, who):
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(who))


def conductor_session(env):
    c = {"id": "ses_cond0000000000000001", "title": "Conductor -003", "metadata": {"kind": "conductor"},
         "time": {"created": 1, "updated": 1}}
    env.sessions = [c]
    return c


def paused_program_meta(monkeypatch, *, paused=True, sid="ses_cond0000000000000001",
                        title=None, metadata=None):
    """The real Meta on in-memory adapters (never a stubbed answer, [ap:2UPBBM] §5.4) holding this program's root, with
    Dan's pause block while ``paused``: Program Core's index then reads it paused (or running)."""
    import oc_meta
    from test_engine_meta import QUICK_NOTE, T0, meta_indexed, pause_block
    note = QUICK_NOTE + (pause_block() if paused else "")
    md = {"kind": "conductor", "program": PROG} if metadata is None else dict(metadata)
    meta = meta_indexed(roots={PROG: {"name": f"{PROG} Demo #prog", "note": note,
                                      "registry": [{"number": 1,
                                                    "execution": {"backend": "opencode", "id": sid}}]}},
                        opencode=[{"id": sid, "title": title or f"{PROG}-001 · Demo",
                                   "metadata": md,
                                   "time": {"created": T0 * 1000, "updated": T0 * 1000}}])
    if md:
        assert [(c.handle, c.status) for c in meta.overview().programs] == [(PROG, "paused" if paused else "running")]
    else:
        assert meta.program(PROG).status == ("paused" if paused else "running")
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    return meta


@pytest.fixture
def steer_events(env, monkeypatch):
    """Every steer_event the delivery raises: (program, resumed), its one resume fact. resume_card is doubled to
    record into env.resumed and return True (a card it actually stamped), so a stamped resume reads as one."""
    import oc_allocator_queue
    import oc_steer
    seen = []

    async def steer_event(program, args=None, text=None, *, resumed=False, fact=None):
        seen.append((program, resumed))
    monkeypatch.setattr(oc_allocator_queue, "steer_event", steer_event)

    def resume_card(root, **kw):
        env.resumed.append((root, kw))
        return True
    monkeypatch.setattr(oc_steer, "resume_card", resume_card)
    return seen


def test_u03_a_paused_opencode_conductor_takes_no_resume_from_a_question_or_allocator_line(
        env, monkeypatch, steer_events):
    """U03 [ap:2UPBBM] §6.4 A2, on an OpenCode Conductor (`sid=` a `kind: conductor` session): while Program Core's
    index reads the program paused, a delivered --asks question and an --allocator write reach it but stamp nothing
    (no resume_card, the queue event's resume false), so its pause stands."""
    paused_program_meta(monkeypatch)
    c = conductor_session(env)
    code, out = steer(env, sid=c["id"], rules=False, asks=True)
    assert code == 0, out
    assert env.sent[0][0] == c["id"] and env.sent[0][1].startswith("Dan writes: ")
    assert not env.resumed and steer_events == [(PROG, False)]
    assert "⏸ [ap:PROG01] is paused (Program Core)" in out
    code, out = steer(env, sid=c["id"], allocator=True, rules=False, asks=True, session=None)
    assert code == 0, out
    assert env.sent[-1][1].startswith("Seat allocator writes: ")
    assert not env.resumed and steer_events == [(PROG, False), (PROG, False)]


def test_u03_a2_only_an_explicit_resume_stamps_a_paused_opencode_conductor_and_any_steer_an_unpaused_one(
        env, monkeypatch, steer_events):
    """U03 A2 as amended ([ap:9JMZ9A]), on the OpenCode path the two observed cases took ([ap:JAH8L8], [ap:CFTJBQ]):
    while paused, a plain ruling (--rules) stamps nothing and raises no resume event, so the pause and the allocator's
    resume hold stand, and its one line names the explicit forms; the explicit follow-up line stamps an accepted resume.
    An unpaused program's plain ruling and --asks question stamp exactly as before the pause (halted_only)."""
    paused_program_meta(monkeypatch)
    c = conductor_session(env)
    env.file.write_text("Stay idle: start nothing until Dan says resume.", encoding="utf-8")
    code, out = steer(env, sid=c["id"])
    assert code == 0, out
    assert env.sent[-1][1].startswith("Dan rules: Stay idle")
    assert not env.resumed and steer_events == [(PROG, False)]
    assert "⏸ [ap:PROG01] is paused (Program Core)" in out and "follow-up [ap:" in out and "--undo --by Dan" in out
    env.file.write_text("follow-up [ap:FOLLOW]: Resume it now.", encoding="utf-8")
    code, out = steer(env, sid=c["id"])
    assert code == 0, out
    assert env.resumed == [(PROG, {"halted_only": False})] and steer_events[-1] == (PROG, True)
    env.resumed, env.sent, env.stamps = [], [], []
    paused_program_meta(monkeypatch, paused=False)
    env.file.write_text(TEXT, encoding="utf-8")
    code, out = steer(env, sid=c["id"])
    assert code == 0, out
    code, out = steer(env, sid=c["id"], rules=False, asks=True)
    assert code == 0, out
    assert env.resumed == [(PROG, {"halted_only": True})] * 2 and steer_events[-2:] == [(PROG, True)] * 2


def test_u03_program_core_unreadable_holds_back_every_steer_but_the_explicit_resume(env, monkeypatch, steer_events):
    """U03 A2's fail-closed half, as amended: Program Core cannot answer (the conftest fence: open_meta raises), so the
    pause counts as in force → a question's and a plain ruling's resume are held (no resume_card, resume false); the
    explicit follow-up line is still stamped."""
    c = conductor_session(env)
    code, out = steer(env, sid=c["id"], rules=False, asks=True)
    assert code == 0, out
    assert not env.resumed and steer_events == [(PROG, False)]
    assert "⏸ [ap:PROG01] is paused (Program Core)" in out
    code, out = steer(env, sid=c["id"])
    assert code == 0, out
    assert not env.resumed and steer_events == [(PROG, False)] * 2
    env.file.write_text("follow-up [ap:FOLLOW]: Resume it now.", encoding="utf-8")
    code, out = steer(env, sid=c["id"])
    assert code == 0, out
    assert env.resumed == [(PROG, {"halted_only": False})] and steer_events[-1] == (PROG, True)


@pytest.mark.parametrize("text, how", [("follow-up [ap:FOLLOW]: Resume it now.", "accepted"), (TEXT, "delivery")])
def test_u04_an_opencode_follow_up_line_stamps_accepted_and_any_other_ruling_a_delivery(env, monkeypatch, steer_events,
                                                                                       tmp_path, text, how):
    """[ap:U0JGAN] on the OpenCode path (its code unchanged: it has no transport verdict): a delivered ruling carrying the
    explicit `follow-up [ap:F]: …` line stamps the card through the real resume_card as an accepted resume; any other
    delivered ruling stamps the halted card as a delivery, which ends no wait."""
    import json
    import oc_card
    from test_oc_launch_claude import u04_card
    config = tmp_path / "history-settings.json"
    config.write_text(json.dumps({"library_dir": str(tmp_path / "library"), "lock_dir": str(tmp_path / "locks")}))
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(config))     # this test's own Library, never the live one
    monkeypatch.setattr(oc_steer, "resume_card", oc_card.resume_card)
    cards = u04_card("halted")
    paused_program_meta(monkeypatch, paused=False)                   # an unpaused program (A2 as amended)
    env.file.write_text(text, encoding="utf-8")
    c = conductor_session(env)
    code, out = steer(env, sid=c["id"])
    assert code == 0, out
    card = cards.load(PROG, strict=True)
    assert card["resumed_how"] == how and card["resumed_at"] > card["result"]["at"]
    assert steer_events == [(PROG, True)]


def test_a_conductor_steers_its_worker_as_itself_and_its_session_flag_is_ignored(env, monkeypatch):
    as_sender(monkeypatch, CONDUCTOR)
    s = dispatched()
    env.sessions, env.status = [s], {s["id"]: "busy"}
    code, out = steer(env, sid=s["id"], session="261")
    assert code == 0, out
    message = env.sent[0][1]
    assert message == (f"Conductor -003 of {PROG} rules: {TEXT}\n\n{oc_steer.OWNER_REMINDER}\n(from Conductor -003 of "
                       f'{PROG}, not Dan; reply with oc.sh steer "program:{PROG}")')
    assert "--session 261 ignored" in out and "Dan rules" not in out


def test_a_conductor_rules_only_its_own_program(env, monkeypatch):
    as_sender(monkeypatch, CONDUCTOR)
    s = dispatched(program="[ap:OTHER1]")
    env.sessions, env.status = [s], {s["id"]: "busy"}
    code, out = steer(env, sid=s["id"])
    assert code == 1 and "rules only its own program's sessions" in out and env.sent == []
    code, out = steer(env, program="[ap:OTHER1]", sid=s["id"])
    assert code == 1 and env.sent == []
    code, out = steer(env, sid=s["id"], rules=False, asks=True)                 # asking is never refused
    assert code == 0 and env.sent[0][1].startswith(f"Conductor -003 of {PROG} writes: ")


def test_a_worker_asks_its_conductor_as_itself_and_never_rules_it(env, monkeypatch):
    as_sender(monkeypatch, WORKER)
    conductor_session(env)
    code, out = steer(env, sid="ses_cond0000000000000001", rules=False, asks=True, record=True)
    assert code == 0, out
    assert env.sent[0][1] == (f"worker on [ap:SOCK09] writes: {TEXT} (from worker on [ap:SOCK09], not Dan; reply with "
                              'oc.sh steer "socket:[ap:SOCK09]")')
    code, out = steer(env, sid="ses_cond0000000000000001")
    assert code == 1 and "rules no one but its own helper" in out and len(env.sent) == 1


def test_a_manager_s_own_words_and_its_ruling_under_a_delegation(env, monkeypatch):
    as_sender(monkeypatch, MANAGER)
    conductor_session(env)
    code, out = steer(env, sid="ses_cond0000000000000001", rules=False, asks=True)
    assert env.sent[-1][1] == (f"Manager-Session-183 writes: {TEXT} (from Manager-Session-183, not Dan; reply with oc.sh "
                               "steer --manager 183)")
    code, out = steer(env, sid="ses_cond0000000000000001", under="[ap:9YT8P2]")
    assert code == 0 and env.sent[-1][1].startswith(f"Manager-Session-183 rules, under [ap:9YT8P2]: {TEXT} (from ")
    code, out = steer(env, sid="ses_cond0000000000000001")
    assert env.sent[-1][1] == f"Dan rules: {TEXT} (relayed by Manager-Session-183)"     # Dan's own ruling, unchanged
    as_sender(monkeypatch, CONDUCTOR)
    code, out = steer(env, sid="ses_cond0000000000000001", under="[ap:9YT8P2]")
    assert code == 1 and "--under is a Manager's own ruling" in out and len(env.sent) == 3


def test_a_conductor_steer_is_recorded_in_working_notes(env, monkeypatch):
    conductor_session(env)

    class WF:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def read_note(self, h): return PROG, ""

    async def kids(wf, handle):
        assert handle == PROG
        return PROG, [{"name": "[ap:C0NSTA] ⚙️ ConductorState", "uuid": "u-cs"},
                      {"name": "📁 Working notes · the program", "uuid": "wn000001-0000-4000-8000-000000000000"}]
    monkeypatch.setattr(oc_steer, "WorkflowyHTTP", WF)
    monkeypatch.setattr(oc_steer, "cached_children", kids)
    code, out = steer(env, sid="ses_cond0000000000000001", dry_run=True)
    assert code == 0 and f"record: in 📁 Working notes wn000001 of {PROG}" in out and env.recorded == []
    code, out = steer(env, sid="ses_cond0000000000000001", record=True)
    assert code == 0 and env.recorded[0][1]["parent"] == "wn000001-0000-4000-8000-000000000000"
    assert f"📨 recorded under 📁 Working notes wn000001 of {PROG}" in out


# ------------------------------------------------------------------------------------ a program asking the Manager

def manager_world(env, monkeypatch, who, inbox=True, second=False, agent=None):
    """OpenCode Manager conversations for 260 (the current primary) and 260-a (open; its page still carries the retired
    #mgr-inbox when `inbox`, which routes nothing); `second` adds 260-b, open and also tagged. `agent`: the inbox agent's
    status (None: not read)."""
    mgrs = {n: {"id": f"ses_mgr0000000000000{n.replace('-', '')}", "agent": "manager", "title": f"Manager-Session-{n}",
                "time": {"created": 1, "updated": 2}} for n in ("260", "260-a") + (("260-b",) if second else ())}
    env.sessions = list(mgrs.values())
    convs = {m["id"]: {"id": m["id"], "backend": "opencode", "numbers": [n], "title": m["title"], "status": "idle",
                       "busy": False, "active_at": 2} for n, m in mgrs.items()}
    pages = [{"name": "[ap:PG260A] 🟢 Sub-session 260-a · Residue + Board — halt watch" + (" #mgr-inbox" if inbox else ""),
              "uuid": "u-a"}] + ([{"name": "[ap:PG260B] 🟢 Sub-session 260-b · Residue + Board — halt watch #mgr-inbox",
                                   "uuid": "u-b"}] if second else [])
    state = oc_managers.assemble((260, {"uuid": "dock-260"}), oc_managers.pages_of(pages),
                                 convs, {"claude": True, "opencode": True}, who, inbox=agent)

    async def fixed(**k):
        return state
    monkeypatch.setattr(oc_managers, "manager_state", fixed)

    async def home(program):
        return "wn-uuid", f"📁 Working notes of {program}"
    monkeypatch.setattr(oc_steer, "program_record_home", home)
    return mgrs


def ask_manager(env, **kw):
    return steer(env, **{"program": None, "manager": "current", "rules": False, "asks": True, "session": None, **kw})


@pytest.mark.parametrize("inbox", [False, True])
@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("caller", ["session-less", "Manager", "Conductor", "worker"])
def test_allocator_manager_route_uses_automation_not_caller_stamp(env, monkeypatch, inbox, dry_run, caller):
    who = (oc_managers.caller_identity(env={}, runtime=None) if caller == "session-less" else
           {"Manager": MANAGER, "Conductor": CONDUCTOR, "worker": WORKER}[caller])
    managers = manager_world(env, monkeypatch, who, inbox=inbox)
    monkeypatch.setattr(oc_steer, "manager_session_and_source",
                        lambda *args: pytest.fail("Seat allocator must not borrow a Manager sender stamp"))
    code, out = ask_manager(env, allocator=True, dry_run=dry_run)
    target = "260"                                   # an old page tagged #mgr-inbox or not: the primary
    assert code == 0, out
    message = f"Seat allocator writes: {TEXT} (from Seat allocator, not Dan)"
    assert "Seat allocator writes" in out and "is you" not in out
    if dry_run:
        assert env.sent == [] and env.recorded == []
        assert message in out and "DRY RUN" in out
    else:
        assert env.sent == [(managers[target]["id"], message, "steer")]
        assert env.stamps == [{"v": 1, "kind": "steer", "sender": "allocator", "sender_kind": "allocator"}]
        home = "[ap:SOCK09]" if caller == "worker" else "wn-uuid" if caller == "Conductor" else "dock-260"
        assert env.recorded[0][1]["parent"] == home


def test_current_allocators_inbox_notice_carries_its_role_route_without_a_pinned_sid(env, monkeypatch):
    import oc_inbox_agent

    page, sid = "[ap:ALLOC2]", "ses_allocator2"
    inbox_id = "ses_inbox1"
    who = {**WORKER, "conversation": sid, "program": None, "socket": page}
    manager_world(env, monkeypatch, who, agent={"status": "covering", "session": inbox_id, "title": "Inbox-001",
                                              "page": "[ap:INBX01]"})
    state = asyncio.run(oc_managers.manager_state())
    state["allocator"] = {"status": "covering", "session": sid, "page": page}
    env.sessions.append(dispatched(sid=inbox_id, program=None))
    code, out = ask_manager(env, allocator=True)
    assert code == 0, out
    [(target, body, _)] = env.sent
    assert target == inbox_id and body == (
        f'Seat allocator writes: 📥1 · {TEXT} (from Seat allocator, not Dan; reply with '
        f'oc.sh steer --manager allocator)')
    item = oc_inbox_agent.load()["items"]["1"]
    assert item["program"] is None and item["reply"] == "role:allocator"   # answered to the role, resolved at delivery


@pytest.mark.parametrize("caller", ["Conductor", "allocator"])
def test_a_message_to_the_manager_on_duty_reaches_the_covering_inbox_through_the_real_manager_state(env, monkeypatch,
                                                                                                    caller):
    """KAGHVA's post-release outage: `oc.sh steer --manager …` crashed whenever the inbox covered, before anything was
    sent (sqlite3.ProgrammingError). manager_state reads the inbox through asyncio.to_thread(read_inbox_agent), so a
    steer's first oc_inbox_agent.seats() opened and cached the engine's store on an executor thread, and run_inbox's
    admit then wrote it on the event loop's thread. Only the world outside is faked here (the Workflowy pages, the
    conversations, the holder's liveness, the send): manager_state, the inbox's status, admit and arrived are real."""
    import threading
    import oc_inbox_agent
    from engine.seats import Seats, health
    inbox_id = "ses_inbox00000000000000001"
    mgr = {"id": "ses_mgr0000000000000260", "agent": "manager", "title": "Manager-Session-260",
           "time": {"created": 1, "updated": 2}}
    env.sessions = [mgr, dispatched(sid=inbox_id, program=None)]
    convs = {mgr["id"]: {"id": mgr["id"], "backend": "opencode", "numbers": ["260"], "title": mgr["title"],
                         "status": "idle", "busy": False, "active_at": 2}}

    async def pages():
        return oc_common.newest_session_row([{"name": "Manager-Session-260 #wfy-ns--local", "uuid": "dock-260"}]), []
    monkeypatch.setattr(oc_managers, "read_pages", pages)
    monkeypatch.setattr(oc_managers, "read_conversations", lambda: (convs, {"claude": True, "opencode": True}, []))
    monkeypatch.setattr(health, "_alive", lambda session: (True, "alive (OpenCode)"))
    if caller == "Conductor":
        monkeypatch.setattr(oc_managers, "caller_identity", lambda *a, **k: dict(CONDUCTOR))

    async def home(program):
        return "wn-uuid", f"📁 Working notes of {program}"
    monkeypatch.setattr(oc_steer, "program_record_home", home)
    read_on: list = []
    real_read = oc_managers.read_inbox_agent

    def read_inbox_agent():   # where the steer's inbox read runs, and what the process had cached by then
        read_on.append((threading.current_thread() is threading.main_thread(), dict(oc_inbox_agent._SEATS)))
        return real_read()
    monkeypatch.setattr(oc_managers, "read_inbox_agent", read_inbox_agent)
    seed = Seats.open()
    seed.hand_over("inbox", to=inbox_id, page="[ap:INBX01]", tell=False)   # through a store of its own
    plant_heartbeat(seed.store, at=time.time())                           # the keeper ran at this test's clock
    seed.store.close()                                                     # its own handle closes: never a leaked descriptor

    code, out = ask_manager(env, allocator=caller == "allocator")
    assert code == 0, out
    assert read_on == [(False, {})]   # an executor thread opened the inbox's store; the loop's thread admitted on it
    label = "Seat allocator" if caller == "allocator" else f"Conductor -003 of {PROG}"
    [(target, body, _)] = env.sent
    assert target == inbox_id and body.startswith(f"{label} writes: 📥1 · {TEXT} (from {label}, not Dan"), body
    item = oc_inbox_agent.load()["items"]["1"]
    assert (item["state"], item["sender"], item["text"]) == ("new", label, TEXT)   # admitted, then marked delivered


def test_an_open_page_still_tagged_mgr_inbox_receives_nothing_bare_manager_reaches_the_primary(env, monkeypatch):
    mgrs = manager_world(env, monkeypatch, CONDUCTOR, second=True)    # two open pages still carry the retired tag
    code, out = ask_manager(env)
    assert code == 0, out
    (sid, message, _), = env.sent
    assert sid == mgrs["260"]["id"]
    assert message == (f"Conductor -003 of {PROG} writes: {TEXT} (from Conductor -003 of {PROG}, not Dan; reply with "
                       f'oc.sh steer "program:{PROG}")')
    assert f"STEER → Manager-Session-260 ({mgrs['260']['id']})" in out
    assert "#mgr-inbox" not in out and "several inboxes" not in out and "program inbox" not in out
    assert f"📨 recorded under 📁 Working notes of {PROG}" in out
    (args, kwargs), = env.recorded
    assert kwargs["parent"] == "wn-uuid"
    assert kwargs["name"].startswith(f"📨 Steer · for the Manager (Manager-Session-260) · from Conductor -003 of {PROG}")
    code, out = steer(env, program=None, manager="260-a", rules=False, asks=True, session=None)   # by number, as ever
    assert code == 0 and env.sent[-1][0] == mgrs["260-a"]["id"]


@pytest.mark.parametrize("manager", ["current", "260"])
@pytest.mark.parametrize("status", ["overdue", "stopped"])
def test_an_overdue_or_stopped_inbox_agent_falls_back_to_the_primary_directly(env, monkeypatch, status, manager):
    agent = {"status": status, "session": "ses_inbox1", "title": "Inbox-001", "page": "[ap:INBX01]",
             "reason": "item 3 from worker waits for its disposition since 07:00 UTC", "last_wake_at": 1.0}
    mgrs = manager_world(env, monkeypatch, CONDUCTOR, agent=agent)    # 260-a's page still carries #mgr-inbox
    code, out = ask_manager(env, manager=manager)
    assert code == 0, out
    assert [s for s, _, _ in env.sent] == [mgrs["260"]["id"]]          # no #mgr-inbox sub-session step
    if manager == "current":
        assert (f"⚠️  the current primary, as the inbox agent does not cover ({status}: "
                "item 3 from worker waits for its disposition since 07:00 UTC)") in out


@pytest.mark.parametrize("status", ["covering", "starting"])
def test_a_conductor_naming_the_current_primary_uses_the_inbox_without_dropping_its_message(env, monkeypatch, status):
    import oc_inbox_agent as inbox

    inbox_id = "ses_inbox1"
    manager_world(env, monkeypatch, CONDUCTOR,
                  agent={"status": status, "session": inbox_id, "title": "Inbox-001", "page": "[ap:INBX01]"})
    env.sessions.append(dispatched(sid=inbox_id, program=None))
    question = "Dan, may I proceed? The new result is [ap:RES001] at commit a012bc3."
    env.file.write_text(question, encoding="utf-8")
    code, out = ask_manager(env, manager="260", dry_run=True)
    assert code == 0 and "Inbox-001" in out and "DRY RUN" in out
    assert not inbox.load()["items"] and not env.sent and not env.recorded
    for n, manager in enumerate(("260", "current"), 1):
        code, out = ask_manager(env, manager=manager)
        assert code == 0, out
        sid, body, delivery = env.sent[-1]
        assert (sid, delivery) == (inbox_id, "steer")
        assert body == (f'Conductor -003 of {PROG} writes: 📥{n} · {question}'
                        f' (from Conductor -003 of {PROG}, not Dan; reply with oc.sh steer "program:{PROG}")')
        item = inbox.load()["items"][str(n)]
        assert (item["state"], item["text"], item["program"]) == ("new", question, PROG)
        assert env.recorded[-1][1]["parent"] == "wn-uuid"


@pytest.mark.parametrize("caller,manager,dest,allocator", [
    ("conductor", "primary", "260", False),
    ("conductor", "sid", "260", False),
    ("conductor", "260-a", "260-a", False),
    ("inbox", "primary", "260", False),
    ("manager", "260", "260", False),
    ("manager", "current", "260", False),
    ("conductor", "primary", "inbox", True),
])
def test_a_covering_inbox_preserves_intentional_manager_and_allocator_routes(env, monkeypatch, caller, manager, dest,
                                                                            allocator):
    inbox_id = "ses_inbox1"
    who = {"conductor": CONDUCTOR, "manager": manager_caller("260-a"),
           "inbox": {"kind": "inbox", "label": "Inbox-001", "conversation": inbox_id}}[caller]
    managers = manager_world(env, monkeypatch, who,
                             agent={"status": "covering", "session": inbox_id, "title": "Inbox-001",
                                    "page": "[ap:INBX01]"})
    env.sessions.append(dispatched(sid=inbox_id, program=None))
    code, out = ask_manager(env, manager=managers["260"]["id"] if manager == "sid" else manager,
                            session="260-a" if caller == "manager" else None, allocator=allocator)
    assert code == 0, out
    assert [s for s, _, _ in env.sent] == [inbox_id if dest == "inbox" else managers[dest]["id"]]


def test_with_no_inbox_a_conductor_reaches_the_primary_and_a_dry_run_sends_nothing(env, monkeypatch):
    mgrs = manager_world(env, monkeypatch, CONDUCTOR, inbox=False)
    code, out = ask_manager(env, dry_run=True)
    assert code == 0 and "DRY RUN" in out
    assert "conversation: the Manager on duty: the current primary, as no inbox agent covers" in out
    assert env.sent == [] and env.recorded == []
    code, out = steer(env, program=None, manager="260", rules=False, asks=True, session=None)
    assert code == 0 and env.sent[0][0] == mgrs["260"]["id"]


def test_what_a_program_may_not_send_a_manager(env, monkeypatch):
    manager_world(env, monkeypatch, CONDUCTOR)
    code, out = steer(env, program=None, manager="current", session=None)          # --rules
    assert code == 1 and "never rules a Manager, so send it as a message (--asks)" in out
    code, out = ask_manager(env, session="260")                                    # a borrowed stamp (probes E, F)
    assert code == 1 and "cannot borrow Manager-Session-260's stamp" in out
    env.file.write_text("x" * (oc_steer.MANAGER_CAP + 1), encoding="utf-8")
    code, out = ask_manager(env)
    assert code == 1 and "put the detail in a node and pass its handle" in out
    assert env.sent == [] and env.recorded == []


def test_a_desk_message_to_the_primary_has_its_own_whole_ruling_allowance(env, monkeypatch):
    """The Desk's message to the primary (oc_desk.manager_argv: --manager primary --desk NNN --asks) carries its
    whole rulings inline under DESK_CAP; the inbox still has INBOX_CAP and ordinary programs MANAGER_CAP."""
    mgrs = manager_world(env, monkeypatch, oc_managers.caller_identity(env={}, runtime=None))
    notice = ("🃏 From Desk-045, batch B0311 (2 settled or decided without Dan): " + "A complete ruling, whole. " * 400)[:9952]
    assert oc_steer.DESK_CAP == 64_000 and oc_steer.INBOX_CAP == 8000
    assert oc_steer.INBOX_CAP < len(notice) < oc_steer.DESK_CAP
    env.file.write_text(notice, encoding="utf-8")
    code, out = ask_manager(env, manager="primary", desk="029")
    assert code == 0, out
    assert env.sent == [(mgrs["260"]["id"], f"Desk-029 writes: {notice.strip()} (from Desk-029, not Dan)", "steer")]
    env.file.write_text("x" * (oc_steer.DESK_CAP + 1), encoding="utf-8")
    code, out = ask_manager(env, manager="primary", desk="029")
    assert code == 1 and f"is at most {oc_steer.DESK_CAP:,}" in out and len(env.sent) == 1


def test_the_inbox_keeps_its_existing_allowance_when_the_desk_allowance_rises(env, monkeypatch):
    manager_world(env, monkeypatch, INBOX_CALLER)
    assert oc_steer.INBOX_CAP == 8000 and oc_steer.DESK_CAP == 64_000
    env.file.write_text("x" * (oc_steer.INBOX_CAP + 1), encoding="utf-8")
    code, out = ask_manager(env, manager="primary")
    assert code == 1 and "is at most 8,000" in out and env.sent == []


def special_world(env, monkeypatch, who, primary=True):
    """260 (the current primary, unless `primary` is False: no conversation carries it), 260-a (an old page still
    tagged #mgr-inbox, which routes nothing) and 259-b (the watch, of an earlier primary), all OpenCode Manager
    conversations."""
    names = (("260",) if primary else ()) + ("260-a", "259-b")
    mgrs = {n: {"id": f"ses_mgr0000000000000{n.replace('-', '')}", "agent": "manager", "title": f"Manager-Session-{n}",
                "time": {"created": 1, "updated": 2}} for n in names}
    env.sessions = list(mgrs.values())
    convs = {m["id"]: {"id": m["id"], "backend": "opencode", "numbers": [n], "title": m["title"], "status": "idle",
                       "busy": False, "active_at": 2} for n, m in mgrs.items()}
    pages = [{"name": "[ap:PG260A] 🟢 Sub-session 260-a · Residue + Board — halt watch #mgr-inbox", "uuid": "u-a"},
             {"name": "[ap:PG259B] 🟢 Sub-session 259-b · Residue + Board — watch #mgr-watch", "uuid": "u-b"}]
    state = oc_managers.assemble((260, {"uuid": "dock-260"}), oc_managers.pages_of(pages), convs,
                                 {"claude": True, "opencode": True}, who)

    async def fixed(**k):
        return state
    monkeypatch.setattr(oc_managers, "manager_state", fixed)

    async def home(program):
        return "wn-uuid", f"📁 Working notes of {program}"
    monkeypatch.setattr(oc_steer, "program_record_home", home)
    return mgrs


def manager_caller(n):
    return {"conversation": f"ses_mgr0000000000000{n.replace('-', '')}", "backend": "opencode", "manager": True,
            "numbers": [n], "kind": "manager"}


@pytest.mark.parametrize("sender", ["260-a", "259-b"])    # a sub-session of 260; the watch of 259
def test_manager_primary_reaches_the_current_primary_from_either_special_kind(env, monkeypatch, sender):
    mgrs = special_world(env, monkeypatch, manager_caller(sender))
    code, out = steer(env, program=None, manager="primary", session=sender, rules=False, asks=True)
    assert code == 0, out
    sid, message, _ = env.sent[0]
    assert sid == mgrs["260"]["id"]                       # never the inbox, whichever primary the sender belongs to
    assert message == (f"Manager-Session-{sender} writes: {TEXT} (from Manager-Session-{sender}, not Dan; reply with "
                       f"oc.sh steer --manager {sender})")
    assert f"STEER → Manager-Session-260 ({mgrs['260']['id']})" in out and "several" not in out


def test_manager_primary_and_bare_manager_from_a_conductor_both_reach_the_primary(env, monkeypatch):
    mgrs = special_world(env, monkeypatch, CONDUCTOR)
    code, out = ask_manager(env, manager="primary")
    assert code == 0 and env.sent[0][0] == mgrs["260"]["id"] and "the program inbox" not in out
    code, out = ask_manager(env)                          # bare: the primary too, never the tagged page
    assert code == 0 and env.sent[-1][0] == mgrs["260"]["id"]


def test_with_no_live_primary_nothing_falls_back_to_a_sub_session(env, monkeypatch):
    special_world(env, monkeypatch, manager_caller("259-b"), primary=False)
    code, out = steer(env, program=None, manager="primary", session="259-b", rules=False, asks=True)
    assert code == 1 and env.sent == [] and env.recorded == []
    assert "STEER → the current primary · from Manager-Session-259-b" in out
    assert "no conversation carries Manager-Session-260" in out
    assert "keep the message, say it in your own chat, and send it again at your next wake. Nothing sent." in out
    special_world(env, monkeypatch, CONDUCTOR, primary=False)
    code, out = ask_manager(env)                          # bare, from a program: refused, never 260-a's tagged page
    assert code == 1 and env.sent == [] and "no conversation carries Manager-Session-260" in out
    assert "decide by your HALT table, or HALT as before; nothing was sent" in out


HELPER = identity({"role": "helper", "socket": "[ap:HELP09]", "parent": "cc-lead0001-0000"})
UNREAD = identity(None)   # a session id whose own record could not be read


@pytest.mark.parametrize("who, label, home", [
    (WORKER, "worker on [ap:SOCK09]", "[ap:SOCK09]"),
    (HELPER, "helper on [ap:HELP09]", "[ap:HELP09]"),
])
def test_a_worker_or_helper_messages_the_manager_as_itself_recorded_under_its_socket(env, monkeypatch, who, label,
                                                                                       home):
    mgrs = manager_world(env, monkeypatch, who)
    code, out = ask_manager(env)
    assert code == 0, out
    sid, message, _ = env.sent[0]
    assert sid == mgrs["260"]["id"] and message.startswith(f"{label} writes: {TEXT} (from {label}, not Dan; reply with ")
    assert f"📨 recorded under its socket {home}" in out
    (args, kwargs), = env.recorded
    assert kwargs["parent"] == home and f"from {label}" in kwargs["name"]
    code, out = ask_manager(env, manager="primary")
    assert code == 0 and env.sent[-1][0] == mgrs["260"]["id"]
    code, out = steer(env, program=None, manager="current", session=None)         # --rules: never toward a Manager
    assert code == 1 and "never rules a Manager" in out and len(env.sent) == 2


def test_a_session_whose_record_is_unread_is_labelled_by_its_id_never_as_a_manager_or_dan(env, monkeypatch):
    assert (UNREAD["kind"], UNREAD["label"], UNREAD["unread"], UNREAD["manager"]) == (
        "session", "session cc-1234abcd", True, False)
    mgrs = manager_world(env, monkeypatch, UNREAD)
    code, out = ask_manager(env)
    assert code == 0 and env.sent[0][1] == f"session cc-1234abcd writes: {TEXT} (from session cc-1234abcd, not Dan)"
    as_sender(monkeypatch, UNREAD)
    conductor_session(env)
    code, out = steer(env, sid="ses_cond0000000000000001", rules=False, asks=True, session="261")
    assert code == 0 and env.sent[-1][1].startswith("session cc-1234abcd writes: ") and "--session 261 ignored" in out
    code, out = steer(env, sid="ses_cond0000000000000001", session="261")          # --rules: no Dan relay, refused
    assert code == 1 and "known only by its id" in out and len(env.sent) == 2
    assert all("Manager-Session" not in m and not m.startswith("Dan ") for _, m, _ in env.sent)


ADHOC = oc_managers.identity_of({"conversation": "ses_adhoc00000000000001", "backend": "opencode", "manager": False,
                                 "numbers": []}, {"id": "ses_adhoc00000000000001", "agent": "build"})
FORK = identity({"role": "worker", "labels": {"kind": "fork", "fork_source": "manager", "manager_session": "261"}})


def test_only_a_manager_relays_dans_ruling_its_fork_as_it_and_dans_own_terminal(env, monkeypatch):
    conductor_session(env)
    as_sender(monkeypatch, ADHOC)                                                  # a readable non-fork session
    code, out = steer(env, sid="ses_cond0000000000000001", session="261")
    assert code == 1 and env.sent == []
    assert ("REFUSED: only a Manager may relay a ruling of Dan's, and session ses_adhoc00000000000001 is not a "
            "Manager: send it as a message instead (--asks). Nothing sent.") in out
    code, out = steer(env, sid="ses_cond0000000000000001", rules=False, asks=True)  # its message goes, as its own
    assert code == 0 and env.sent[-1][1].startswith("session ses_adhoc00000000000001 writes: ")
    as_sender(monkeypatch, FORK)                                                   # a Manager's fork: as its Manager
    code, out = steer(env, sid="ses_cond0000000000000001", session=None)
    assert code == 0 and env.sent[-1][1] == f"Dan rules: {TEXT} (relayed by Manager-Session-261)", out
    for sender in (UNKNOWN, MANAGER):                                              # Dan's own terminal; a Manager
        as_sender(monkeypatch, sender)
        code, out = steer(env, sid="ses_cond0000000000000001", session="183")
        assert code == 0 and env.sent[-1][1] == f"Dan rules: {TEXT} (relayed by Manager-Session-183)", out
    assert len(env.sent) == 4


def test_compact_receipt_warns_on_opencode_status_unavailable(env, monkeypatch):
    """C2 Leg 4 regression: when OpenCode's status endpoint fails, live steer prints a warning line."""
    conductor_session(env)
    monkeypatch.setattr(oc_steer, "oc_status", lambda: (False, {}))
    code, out = steer(env, sid="ses_cond0000000000000001", session="183")
    assert code == 0, out
    assert "⚠️ OpenCode status endpoint unavailable" in out and "✅ delivered:" in out


def test_compact_receipt_warns_on_ambiguous_manager_conversations_and_unreadable_inbox(env, monkeypatch):
    """C2 Leg 4 regression: steering a Manager number shared by multiple conversations, or falling back to primary
    when inbox status is unreadable (unknown with reason), prints a warning line in the compact receipt."""
    # Case 1: two conversations carry Manager-Session-260.
    s_old = {"id": "ses_mgr0000000000000260old", "agent": "manager", "title": "Manager-Session-260",
             "time": {"created": 1, "updated": 2}}
    s_new = {"id": "ses_mgr0000000000000260new", "agent": "manager", "title": "Manager-Session-260",
             "time": {"created": 1, "updated": 5}}
    env.sessions = [s_old, s_new]
    convs = {
        s_old["id"]: {"id": s_old["id"], "backend": "opencode", "numbers": ["260"], "title": s_old["title"],
                      "status": "idle", "busy": False, "active_at": 2},
        s_new["id"]: {"id": s_new["id"], "backend": "opencode", "numbers": ["260"], "title": s_new["title"],
                      "status": "idle", "busy": False, "active_at": 5},
    }
    state = oc_managers.assemble((260, {"uuid": "dock-260"}), [], convs, {"claude": True, "opencode": True}, MANAGER)

    async def fixed_ambiguous(**k):
        return state
    monkeypatch.setattr(oc_managers, "manager_state", fixed_ambiguous)
    code, out = steer(env, program=None, manager="260", rules=False, asks=True, session="259")
    assert code == 0, out
    assert "⚠️  2 conversations carry Manager-Session-260: the most recently active" in out
    assert env.sent[-1][0] == s_new["id"]

    # Case 2: inbox agent status is unknown with an unreadable reason.
    mgrs = manager_world(env, monkeypatch, CONDUCTOR,
                         agent={"status": "unknown", "session": None, "reason": "unreadable (store locked)"})
    code, out = ask_manager(env)
    assert code == 0, out
    assert "⚠️  the current primary, as no inbox agent covers (unreadable (store locked))" in out
    assert env.sent[-1][0] == mgrs["260"]["id"]
