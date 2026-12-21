"""Real-owner tests for POST /api/send HTTP-to-Mail adapter ([ap:OL185V] rev 3 §5.2).

Exercises the real transcription-pane/server.py Handler over real loopback HTTP against a
private tmp_path Store, real Room.over(store), real Mail(store), real vocab.parse_recipient,
real MailWorker.resolve_target_session, and real engine.state.sessions.seat.
Only external host/engine process transport is stubbed.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

WT_PANE = Path(__file__).resolve().parents[1]
WT_ROOT = WT_PANE.parent
for _p in (str(WT_PANE), str(WT_ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import oc_backend  # noqa: E402
from engine import room as room_mod  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.msg import store as mail_store, vocab, worker as mail_worker  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema, sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402
import server  # noqa: E402
from test_app_send_and_operations import (  # noqa: E402
    AppServer,
    EMAIL,
    dan_door,
    setup_attested_app,
    setup_fake_proc,
    verifier,
    write_proc_stat,
)

PRIMARY_M444 = "cc-800e5e88-ddad-46e2-8e38-b448f0693b40"
FORMER_M443 = "cc-44300000-1111-4222-8333-444444444443"
SUB_444A = "cc-444a0000-1111-4222-8333-44444444444a"
OC_MGR = "ses_ocmgr00001234567890"
AGY_MGR = "agy-444b0000-1111-4222-8333-44444444444b"
SUCCESSOR_M445 = "cc-44500000-1111-4222-8333-444444444445"


def _open_full_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Store, Path]:
    setup_attested_app(tmp_path, monkeypatch, attest=True)
    proc = setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-adapter")
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(
        room_mod,
        "_read_opencode_live_state",
        lambda _sid, **_kw: {"idle_since": None, "tokens": None, "live_context": None, "last_turn_outcome": None},
    )
    owner = Store.open(create=True)
    state_schema.ensure(owner)
    app_schema.ensure(owner)
    purge_schema.ensure(owner)
    refusals_schema.ensure(owner)
    return owner, proc


def _insert_session(
    store: Store,
    proc: Path,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "manager",
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    generation: int = 1,
    pid: int | None = None,
    alive: bool = True,
    live_state: str = "running",
    stop_act_generation: int | None = None,
    last_activity_at: float = 1700000000.0,
) -> None:
    if pid is not None and alive:
        write_proc_stat(proc, pid, 500 + pid)
    pid_start = (500 + pid) if pid is not None else None
    boot_id = "boot-adapter" if pid is not None else None
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, generation, "
            "covered_seq, close_on_done, pid, pid_start, boot_id, started_at, "
            "live_state, last_activity_at, stop_act_generation) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, 1700000000.0, ?, ?, ?)",
            (
                sid,
                engine,
                role,
                seat,
                seat_number,
                holds_seat,
                generation,
                pid,
                pid_start,
                boot_id,
                live_state,
                last_activity_at,
                stop_act_generation,
            ),
        )


@pytest.fixture
def app():
    started: list[AppServer] = []

    def start(**owners: Any) -> AppServer:
        instance = AppServer(**owners)
        started.append(instance)
        return instance

    yield start
    for instance in started:
        instance.close()


def test_imports_resolve_to_this_worktree():
    """Verify tested production modules resolve from this worktree, never another checkout."""
    for mod in (server, vocab, mail_store, mail_worker, state_sessions):
        resolved = Path(mod.__file__).resolve()
        assert WT_ROOT in resolved.parents, f"{mod.__name__} imported from {resolved}, expected under {WT_ROOT}"


def test_control_standing_role_send_real_mail_and_class_b_provenance(app, tmp_path, monkeypatch):
    """Control test (green on both pre-fix and post-fix): standing roles commit through real Mail(store)."""
    store, proc = _open_full_store(tmp_path, monkeypatch)
    try:
        _insert_session(store, proc, PRIMARY_M444, seat="role:primary", seat_number=444, holds_seat=1, pid=4101)
        srv = app(store=store, access_verifier=verifier())

        # Loopback standing-role Send records loopback + author_not_recorded and strips original/reply_segments.
        st, reply = srv.call(
            "POST",
            "/api/send",
            {
                "target": "role:primary",
                "messageUuid": "ctrl-loopback-1",
                "submitted": "check status",
                "original": "raw loopback",
                "reply_segments": [{"kind": "dan", "text": "raw loopback"}],
            },
        )
        assert st == 200 and reply["created"] is True and reply["door"] == "loopback"
        msg_lb = Room.over(store).message(reply["message"]["id"])["data"]
        assert msg_lb["to"] == "role:primary"
        assert msg_lb["delivery"] == "steer"
        assert msg_lb["author_kind"] == "author_not_recorded"
        assert msg_lb["original_text"] is None and msg_lb["reply_segments_json"] is None

        # Verified Dan door standing-role Send preserves Class B provenance and idempotency.
        segments = [{"kind": "quote", "text": "Summary"}, {"kind": "dan", "text": "Dan's words"}]
        body = {
            "target": "role:inbox",
            "messageUuid": "ctrl-dan-1",
            "submitted": "queued inbox note",
            "original": "Dan's words",
            "reply_segments": segments,
            "delivery": "queue",
        }
        st1, r1 = srv.call("POST", "/api/send", body, headers=dan_door())
        st2, r2 = srv.call("POST", "/api/send", body, headers=dan_door())
        assert st1 == st2 == 200
        assert r1["created"] is True and r2["created"] is False
        assert r1["message"]["id"] == r2["message"]["id"]
        msg_dan = Room.over(store).message(r1["message"]["id"])["data"]
        assert msg_dan["to"] == "role:inbox"
        assert msg_dan["delivery"] == "queue"
        assert msg_dan["door"] == "cloudflare_access:" + EMAIL
        assert msg_dan["author_kind"] == "dan_app"
        assert msg_dan["original_text"] == "Dan's words"
        assert json.loads(msg_dan["reply_segments_json"]) == segments

        # Standing role:desk also commits cleanly; worker resolves role:primary to seated holder.
        st3, r3 = srv.call(
            "POST",
            "/api/send",
            {"target": "role:desk", "messageUuid": "ctrl-desk-1", "submitted": "desk ping"},
            headers=dan_door(),
        )
        assert st3 == 200 and r3["message"]["to"] == "role:desk"
        with store.write("state") as tx:
            resolved = mail_worker.resolve_target_session(tx, "role:primary")
        assert resolved is not None and resolved["id"] == PRIMARY_M444
    finally:
        store.close()


def test_exact_session_reply_and_send_translate_to_bare_mail_recipient(app, tmp_path, monkeypatch):
    """Exact reported Reply/Send route: wire session:<sid> translates to bare <sid> in real Mail(store)."""
    store, proc = _open_full_store(tmp_path, monkeypatch)
    try:
        _insert_session(store, proc, PRIMARY_M444, seat="role:primary", seat_number=444, holds_seat=1, pid=4201)
        _insert_session(store, proc, FORMER_M443, seat="role:primary", seat_number=443, holds_seat=0, pid=4202)
        _insert_session(store, proc, SUB_444A, role="manager_sub", seat=None, holds_seat=0, pid=4203)
        _insert_session(store, proc, OC_MGR, engine="opencode", role="manager", seat=None, holds_seat=0, pid=None)
        _insert_session(store, proc, AGY_MGR, engine="antigravity", role="manager", seat=None, holds_seat=0, pid=4204)

        resumed: list[str] = []

        def spy_resume(sid: str, **_kw: Any) -> dict[str, Any]:
            resumed.append(sid)
            return {"session": sid, "generation": 2}

        srv = app(store=store, access_verifier=verifier(), resume_session=spy_resume)

        # 1. Dan's exact reported Reply payload to Manager-Session-444 (cc-800e5e88-...) with explicit delivery=None.
        reply_segments = [
            {"kind": "quote", "text": "Summary of earlier turn"},
            {"kind": "dan", "text": "Please inspect this exact reply block."},
        ]
        reply_body = {
            "target": f"session:{PRIMARY_M444}",
            "messageUuid": "reply-m444-uuid-1",
            "original": "Please inspect this exact reply block.",
            "submitted": "**↩ REPLY TO AN EARLIER MESSAGE.**\n\nPlease inspect this exact reply block.",
            "reply_segments": reply_segments,
            "delivery": None,
        }
        st, ans = srv.call("POST", "/api/send", reply_body, headers=dan_door())
        assert st == 200, (st, ans)
        assert ans["created"] is True and ans["door"] == "cloudflare_access:" + EMAIL
        row = Room.over(store).message(ans["message"]["id"])["data"]
        assert row["to"] == PRIMARY_M444, "Mail must store canonical bare session id without session: prefix"
        assert row["delivery"] == "steer", "explicit null delivery must normalize to steer"
        assert row["author_kind"] == "dan_app"
        assert row["door"] == "cloudflare_access:" + EMAIL
        assert row["original_text"] == "Please inspect this exact reply block."
        assert json.loads(row["reply_segments_json"]) == reply_segments

        # Idempotent retry with the same messageUuid returns the exact existing row without duplicating.
        st_dup, ans_dup = srv.call("POST", "/api/send", reply_body, headers=dan_door())
        assert st_dup == 200 and ans_dup["created"] is False
        assert ans_dup["message"]["id"] == ans["message"]["id"]

        # 2. Former primary, sub-session, OpenCode Manager, and Antigravity Manager all commit bare <sid>.
        for idx, (sid, delivery) in enumerate(
            [
                (FORMER_M443, "steer"),
                (SUB_444A, "queue"),
                (OC_MGR, None),
                (AGY_MGR, "steer"),
            ],
            start=1,
        ):
            payload: dict[str, Any] = {
                "target": f"session:{sid}",
                "messageUuid": f"exact-target-{idx}",
                "original": f"words for {sid}",
                "submitted": f"words for {sid}",
                "reply_segments": None,
            }
            if delivery is not None:
                payload["delivery"] = delivery
            st_i, ans_i = srv.call("POST", "/api/send", payload, headers=dan_door())
            assert st_i == 200, (sid, st_i, ans_i)
            stored = Room.over(store).message(ans_i["message"]["id"])["data"]
            assert stored["to"] == sid
            assert stored["delivery"] == ("queue" if delivery == "queue" else "steer")
            assert stored["author_kind"] == "dan_app"
            assert stored["original_text"] == f"words for {sid}"
            with store.write("state") as tx:
                resolved = mail_worker.resolve_target_session(tx, stored["to"])
            assert resolved is not None and resolved["id"] == sid

        assert resumed == [], "alive Claude/Neon and OpenCode sessions must never invoke resume_session"
    finally:
        store.close()


def test_purged_exact_target_refuses_409_target_deleted_without_resume_or_mail(app, tmp_path, monkeypatch):
    """§5.1 / §6.2: Purged exact targets refuse 409 target_deleted before resume and before Mail insertion; stopped unpurged targets resume."""
    store, proc = _open_full_store(tmp_path, monkeypatch)
    try:
        purged_claude = "cc-purged01-1111-4222-8333-444444444441"
        purged_neon = "agy-purged02-1111-4222-8333-444444444442"
        stopped_gone = "cc-stopped3-1111-4222-8333-444444444443"
        _insert_session(
            store, proc, purged_claude, engine="claude", pid=4301, alive=False,
            live_state="stopped", stop_act_generation=1,
        )
        _insert_session(
            store, proc, purged_neon, engine="antigravity", pid=4302, alive=False,
            live_state="stopped", stop_act_generation=1,
        )
        _insert_session(
            store, proc, stopped_gone, engine="claude", pid=4303, alive=False,
            live_state="stopped", stop_act_generation=1,
        )
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, plan_count, members_json) "
                "VALUES (?, 'claude', 'purged', 0, '[]')",
                (purged_claude,),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, state, plan_count, members_json) "
                "VALUES (?, 'antigravity', 'purged', 0, '[]')",
                (purged_neon,),
            )
        resumed: list[str] = []

        def spy_resume(sid: str, **_kw: Any) -> dict[str, Any]:
            resumed.append(sid)
            return {"session": sid, "generation": 2}

        srv = app(store=store, access_verifier=verifier(), resume_session=spy_resume)
        for idx, sid in enumerate((purged_claude, purged_neon), start=1):
            st, reply = srv.call(
                "POST",
                "/api/send",
                {"target": f"session:{sid}", "messageUuid": f"purged-{idx}", "submitted": "still open?"},
                headers=dan_door(),
            )
            assert st == 409, (sid, st, reply)
            assert reply["ok"] is False and reply["status"] == "target_deleted", (sid, reply)
            assert sid in reply["error"]
        assert resumed == [], "purged sessions must never be resumed (§6.2)"
        assert store.read("SELECT id FROM messages") == [], "purged refusal writes zero Mail rows"

        # Stopped unpurged session resumes before Mail insert (§4.3, §5.1).
        st_s, reply_s = srv.call(
            "POST",
            "/api/send",
            {"target": f"session:{stopped_gone}", "messageUuid": "stopped-wake-1", "submitted": "wake"},
            headers=dan_door(),
        )
        assert st_s == 200 and reply_s["created"] is True
        assert resumed == [stopped_gone]
    finally:
        store.close()


def test_genuine_absence_returns_404_not_found_without_mail(app, tmp_path, monkeypatch):
    """A syntactically valid bare session absent from Room refuses 404 not_found with zero Mail writes."""
    store, _proc = _open_full_store(tmp_path, monkeypatch)
    try:
        srv = app(store=store, access_verifier=verifier())
        st, reply = srv.call(
            "POST",
            "/api/send",
            {
                "target": "session:cc-00000000-0000-4000-8000-000000000000",
                "messageUuid": "absent-1",
                "submitted": "anyone there?",
            },
            headers=dan_door(),
        )
        assert st == 404, (st, reply)
        assert reply["ok"] is False and reply["status"] == "not_found"
        assert store.read("SELECT id FROM messages") == []
    finally:
        store.close()


def test_invalid_session_recipient_and_envelope_map_to_http_400_never_503(app, tmp_path, monkeypatch):
    """Invalid stripped session ids refuse 400 invalid_target before Room lookup; invalid envelope refuses 400."""
    store, proc = _open_full_store(tmp_path, monkeypatch)
    try:
        _insert_session(store, proc, PRIMARY_M444, seat="role:primary", seat_number=444, holds_seat=1, pid=4401)
        real_room = Room.over(store)
        room_lookups: list[str] = []

        class SpyRoom:
            def session(self, sid: str, **kw: Any) -> dict[str, Any]:
                room_lookups.append(sid)
                return real_room.session(sid, **kw)

            def __getattr__(self, name: str) -> Any:
                return getattr(real_room, name)

        srv = app(store=store, room=SpyRoom(), access_verifier=verifier())

        bad_targets = (
            "session:",
            "session:bad:colon",
            "session:role:primary",
            "session:role:inbox",
            "session:role:desk",
            "session:role:allocator",
            "session:program:[ap:ABC123]",
            "session:with space",
            "session:with\ttab",
            "session:manager",
            "session:MANAGER",
            "program:[ap:ABC123]",
            "role:allocator",
            "cc-bare-without-prefix",
        )
        for idx, bad in enumerate(bad_targets, start=1):
            st, reply = srv.call(
                "POST",
                "/api/send",
                {"target": bad, "messageUuid": f"bad-target-{idx}", "submitted": "hello"},
                headers=dan_door(),
            )
            assert st == 400, (bad, st, reply)
            assert reply["ok"] is False and reply["status"] == "invalid_target", (bad, reply)

        assert room_lookups == [], f"bare recipient validation must precede Room.session lookup, got {room_lookups}"

        # Invalid delivery values hit real Mail.send -> InvalidEnvelope -> Handler._route HTTP 400 invalid_argument.
        for idx, (target, bad_delivery) in enumerate(
            [
                ("role:primary", "bogus"),
                (f"session:{PRIMARY_M444}", "bogus"),
                ("role:primary", ""),
                ("role:primary", 123),
            ],
            start=1,
        ):
            st, reply = srv.call(
                "POST",
                "/api/send",
                {
                    "target": target,
                    "messageUuid": f"bad-delivery-{idx}",
                    "submitted": "hello",
                    "delivery": bad_delivery,
                },
                headers=dan_door(),
            )
            assert st == 400, (target, bad_delivery, st, reply)
            assert reply["ok"] is False and reply["status"] == "invalid_argument", (target, bad_delivery, reply)

        assert store.read("SELECT id FROM messages") == []

        # Direct Handler._route exception-mapping proof for InvalidRecipient (never 503).
        class RaisingRecipientMail:
            def send(self, **_kw: Any) -> tuple[dict[str, Any], bool]:
                raise vocab.InvalidRecipient("synthetic invalid recipient")

        srv_raise = app(store=store, mail=RaisingRecipientMail(), access_verifier=verifier())
        st_r, reply_r = srv_raise.call(
            "POST",
            "/api/send",
            {"target": "role:primary", "messageUuid": "raise-recip-1", "submitted": "hello"},
            headers=dan_door(),
        )
        assert st_r == 400, (st_r, reply_r)
        assert reply_r["ok"] is False and reply_r["status"] == "invalid_target"
        assert "synthetic invalid recipient" in reply_r["error"]
    finally:
        store.close()


def test_gone_claude_and_neon_sessions_resume_before_bare_mail_commit(app, tmp_path, monkeypatch):
    """Gone unclosed Claude and Antigravity sessions resume strictly before Mail insertion and commit bare <sid>."""
    store, proc = _open_full_store(tmp_path, monkeypatch)
    try:
        gone_claude = "cc-gone0001-1111-4222-8333-444444444401"
        gone_neon = "agy-gone0002-1111-4222-8333-444444444402"
        _insert_session(store, proc, gone_claude, engine="claude", generation=3, pid=4501, alive=False)
        _insert_session(store, proc, gone_neon, engine="antigravity", generation=2, pid=4502, alive=False)

        # Confirm real Room classifies both as process == "gone".
        assert Room.over(store).session(gone_claude)["data"]["process"] == "gone"
        assert Room.over(store).session(gone_neon)["data"]["process"] == "gone"

        events: list[tuple[Any, ...]] = []

        def refuse_resume(sid: str, **kw: Any) -> dict[str, Any]:
            events.append(("refused", sid, kw["expect_generation"], len(store.read("SELECT id FROM messages"))))
            raise oc_backend.SeatError("resume refused", oc_backend.EXIT_ERROR, code="door_required")

        srv_refuse = app(store=store, access_verifier=verifier(), resume_session=refuse_resume)
        st, reply = srv_refuse.call(
            "POST",
            "/api/send",
            {"target": f"session:{gone_claude}", "messageUuid": "gone-refused-1", "submitted": "wake"},
        )
        assert (st, reply["status"]) == (403, "door_required")
        assert store.read("SELECT id FROM messages") == [], "resume refusal must abort before Mail insertion"

        def allow_resume(sid: str, **kw: Any) -> dict[str, Any]:
            # Verify Mail row does not exist yet while resume runs.
            msg_count = len(store.read("SELECT id FROM messages"))
            events.append(("resumed", sid, kw["expect_generation"], kw["attested_actor"], kw["door"], msg_count))
            return {"session": sid, "generation": kw["expect_generation"] + 1}

        srv_ok = app(store=store, access_verifier=verifier(), resume_session=allow_resume)
        for idx, (sid, gen) in enumerate(((gone_claude, 3), (gone_neon, 2)), start=1):
            st_ok, ans_ok = srv_ok.call(
                "POST",
                "/api/send",
                {"target": f"session:{sid}", "messageUuid": f"gone-ok-{idx}", "submitted": f"hello {sid}"},
                headers=dan_door(),
            )
            assert st_ok == 200 and ans_ok["created"] is True, (sid, st_ok, ans_ok)
            row = Room.over(store).message(ans_ok["message"]["id"])["data"]
            assert row["to"] == sid, "resumed exact session Send must commit bare session id"
            assert events[-1] == ("resumed", sid, gen, True, "cloudflare_access:" + EMAIL, idx - 1)
    finally:
        store.close()


def test_role_primary_carries_across_real_seat_handover_while_exact_session_does_not(app, tmp_path, monkeypatch):
    """Real sessions.seat §5.6 carry proof: role:primary carries to successor; exact session:<sid> does not."""
    store, proc = _open_full_store(tmp_path, monkeypatch)
    try:
        _insert_session(store, proc, PRIMARY_M444, seat="role:primary", seat_number=444, holds_seat=1, pid=4601)
        _insert_session(store, proc, SUCCESSOR_M445, seat=None, seat_number=None, holds_seat=0, pid=4602)
        srv = app(store=store, access_verifier=verifier())

        st_seat, r_seat = srv.call(
            "POST",
            "/api/send",
            {
                "target": "role:primary",
                "messageUuid": "carry-seat-1",
                "original": "for whoever holds primary",
                "submitted": "for whoever holds primary",
            },
            headers=dan_door(),
        )
        assert st_seat == 200 and r_seat["created"] is True
        seat_msg_id = r_seat["message"]["id"]

        st_exact, r_exact = srv.call(
            "POST",
            "/api/send",
            {
                "target": f"session:{PRIMARY_M444}",
                "messageUuid": "carry-exact-1",
                "original": "only for Manager-Session-444",
                "submitted": "only for Manager-Session-444",
            },
            headers=dan_door(),
        )
        assert st_exact == 200 and r_exact["created"] is True, (st_exact, r_exact)
        exact_msg_id = r_exact["message"]["id"]

        # Verify committed Mail recipients before handover.
        assert Room.over(store).message(seat_msg_id)["data"]["to"] == "role:primary"
        assert Room.over(store).message(exact_msg_id)["data"]["to"] == PRIMARY_M444

        # Mark both passed to outgoing primary M444 with covered_seq == 0 (uncovered).
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = ?, passed_seq = 1, passed_at = 1700000010.0 "
                "WHERE id = ?",
                (PRIMARY_M444, seat_msg_id),
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = ?, passed_seq = 2, passed_at = 1700000011.0 "
                "WHERE id = ?",
                (PRIMARY_M444, exact_msg_id),
            )
            seat_result = state_sessions.seat(
                tx,
                seat="role:primary",
                session=SUCCESSOR_M445,
                expect_holder=PRIMARY_M444,
                first_input={
                    "key": "app:new-manager:op-445",
                    "kind": "steer",
                    "sender": "app:oc-manager-app",
                    "body": "Welcome Manager-Session-445",
                    "delivery": "steer",
                    "door": "cloudflare_access:" + EMAIL,
                    "author_kind": "app_notice",
                },
                attested_actor=True,
                now=1700000020.0,
            )

        assert seat_result["previous"] == PRIMARY_M444
        assert seat_result["seat_number"] == 445
        assert len(seat_result["carries"]) == 1, f"only seat-addressed mail may carry, got {seat_result['carries']}"
        carried = seat_result["carries"][0]
        assert carried["carry_of"] == seat_msg_id
        assert carried["to"] == "role:primary"
        assert carried["kind"] == "carry"

        exact_carries = store.read("SELECT id FROM messages WHERE carry_of = ?", (exact_msg_id,))
        assert exact_carries == [], "exact bare-session message must never carry across primary handover"

        with store.write("state") as tx:
            assert mail_worker.resolve_target_session(tx, "role:primary")["id"] == SUCCESSOR_M445
            assert mail_worker.resolve_target_session(tx, PRIMARY_M444)["id"] == PRIMARY_M444
    finally:
        store.close()
