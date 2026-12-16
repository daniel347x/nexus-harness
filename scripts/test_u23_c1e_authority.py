"""Chunk E authority proofs at the RPC boundary and real in-transaction core, never a live engine."""
from __future__ import annotations

import pytest

import oc_backend
import oc_seat
from engine.neon_gate import set_gate
from engine.state import StateRefused, sessions
from test_oc_standing_seat import _attest_unit
from test_u2_k2_start_client_and_births import _make_full_store, _RealStartHost, _seed_primary_and_programs


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize("fork", [False, True], ids=["launch", "fork"])
@pytest.mark.parametrize("refusal", ["not_holder", "stale_generation", "not_a_forking_role"])
def test_native_rpc_authority_rechecked_inside_start(tmp_path, engine, fork, refusal):
    """The real transmitted credentials must reject lost authority before inserting any row."""
    store, _room = _make_full_store()
    try:
        _seed_primary_and_programs(store)
        env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr-parent",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "k2-bind-secret",
            "UNRELATED_API_SECRET": "must not cross the RPC boundary",
        }
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET seat='program:[ap:K2OPEN]', seat_number=1, holds_seat=1, "
                "role='conductor', program='[ap:K2OPEN]', program_kind='program' WHERE id='cc-mgr-parent'"
            )

        class RacingHost(_RealStartHost):
            def call(self, method, **params):
                # This act loses authority after the client chose its caller, before the start transaction.
                with store.write("state") as tx:
                    if refusal == "not_holder":
                        tx.execute("UPDATE sessions SET holds_seat=0 WHERE id='cc-mgr-parent'")
                    elif refusal == "stale_generation":
                        tx.execute("UPDATE sessions SET generation=2 WHERE id='cc-mgr-parent'")
                    else:
                        tx.execute("UPDATE sessions SET role='worker' WHERE id='cc-mgr-parent'")
                return super().call(method, **params)

        host = RacingHost(
            store, config_path=tmp_path / "unused-config.json",
            run_dir=tmp_path / "run", cwd=tmp_path,
        )
        before = len(store.read("SELECT id FROM sessions"))
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat._start_engine_session(
                store=store, engine=engine,
                role="conductor_fork" if refusal == "not_a_forking_role" else "worker",
                program="[ap:K2OPEN]", socket=None, parent="cc-mgr-parent",
                model="anthropic/claude-opus-5-5" if engine == "claude" else "antigravity/gemini-4-neon",
                requested_model=None, requested_ladder=None, requested_rung=None,
                variant="high", title=None, agent=None, row=None, target=None, seat=None,
                excluded_families=None, auto_resume_on_mail=0, close_on_done=0,
                caller_id="cc-mgr-parent", env=env, attested_job_start=False,
                catalog=oc_seat.load_provider_catalog(), host=host,
                fork_base="cc-mgr-parent" if fork else None,
                require_seat="program:[ap:K2OPEN]", cwd=str(tmp_path), record_refusal=False,
            )
        assert exc.value.code == refusal
        assert len(store.read("SELECT id FROM sessions")) == before
        method, params = host.calls[0]
        assert method == ("antigravity" if engine == "antigravity" else ("fork" if fork else "launch"))
        if engine == "antigravity":
            assert params["operation"] == ("fork" if fork else "launch")
        assert params["caller_check"] == {
            "caller": "cc-mgr-parent",
            "env": {key: value for key, value in env.items() if key != "UNRELATED_API_SECRET"},
        }
        assert params["require_seat"] == "program:[ap:K2OPEN]"
    finally:
        store.close()


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
def test_native_job_start_omits_session_credentials(engine):
    """An attested job is not simultaneously a session caller."""
    class CaptureHost:
        def call(self, method, **params):
            self.params = params
            return {"session": "captured-job-start"}

    store, _room = _make_full_store()
    try:
        host = CaptureHost()
        oc_seat._start_engine_session(
            store=store, engine=engine, role="worker", program=None, socket=None, parent=None,
            model="anthropic/claude-opus-5-5" if engine == "claude" else "antigravity/gemini-4-neon",
            requested_model=None, requested_ladder=None, requested_rung=None,
            variant="high", title=None, agent=None, row=None, target=None, seat=None,
            excluded_families=None, auto_resume_on_mail=0, close_on_done=0,
            caller_id="not a session caller", env={}, attested_job_start=True,
            catalog=None, host=host,
        )
        assert host.params["attested_job_start"] is True
        assert "caller_check" not in host.params
        assert "require_seat" not in host.params
    finally:
        store.close()


@pytest.mark.parametrize("caller_kind", ["session", "job", "app"])
def test_tx2_refusal_closes_waits_and_stops_started_native_generation(tmp_path, monkeypatch, caller_kind):
    """All caller branches commit I-8 close and stop the exact generation after waiting."""
    store, room = _make_full_store(tmp_path / "dispatch.sqlite3")
    try:
        primary_env = _seed_primary_and_programs(store)
        set_gate(store, state="open", expected_version=0, caller="ses_primary", env=primary_env)
        env = primary_env
        if caller_kind != "session":
            unit = "oc-engine-daily.service" if caller_kind == "job" else "oc-manager-app.service"
            _attest_unit(monkeypatch, tmp_path, unit)
            env = {}
        host = _RealStartHost(
            store, config_path=tmp_path / "unused-config.json",
            run_dir=tmp_path / "run", cwd=tmp_path,
        )

        def refuse_m1(*args, **kwargs):
            raise StateRefused("test_tx2_refusal", "The first input was refused")

        monkeypatch.setattr(oc_seat.state_messages, "send_message", refuse_m1)
        waited = []
        real_wait = sessions.wait_for_no_passing

        def wait(active_store, *, session):
            assert room.session(session, live=False)["data"]["close_requested_at"] == 250.0
            real_wait(active_store, session=session)
            waited.append(session)

        monkeypatch.setattr(sessions, "wait_for_no_passing", wait)
        stopped = []

        def stop(engine, sid, generation, **kwargs):
            assert waited == [sid]
            stopped.append((engine, sid, generation))

        monkeypatch.setattr(oc_seat, "_stop_session_engine", stop)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.dispatch_two_tx(
                store=store, room=room, engine="antigravity", role="worker",
                program=None, socket=None, body="Do the assigned work", m1_key="test:tx2",
                model="antigravity/gemini-4-neon", variant="xhigh", cwd=str(tmp_path),
                no_wait=True, env=env, host=host, now=250.0,
                attested_job_start=caller_kind == "job", attested_app_start=caller_kind == "app",
                door="paired:test-credential" if caller_kind == "app" else None,
            )
        assert exc.value.code == "test_tx2_refusal"
        assert stopped == [("antigravity", "agy-k2-0001", 1)]
        closed = room.session("agy-k2-0001", live=False)["data"]
        assert closed["close_requested_at"] == 250.0
        assert room.message_by_key("test:tx2")["code"] == "not_found"
    finally:
        store.close()
