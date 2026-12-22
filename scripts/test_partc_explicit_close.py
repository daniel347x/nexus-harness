"""Part C C01-C07 and feature C09: real Core/Room, inert native transports."""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import oc_agy
import oc_backend
import oc_claude
import oc_client
import oc_room
import oc_seat
import oc_session
from engine import identity, room as room_module
from engine.msg.worker import compose_delivered_text
from engine.room import Room
from engine.state import StateRefused, messages, park_write_modules, resume_write_modules, sessions
from engine.store import Store
from test_engine_login_f1 import _ok_preflight, _write_cfg
from test_engine_state_writers import _setup_cgroup
from test_lifecycle_core import _message, _primary, _seed
from test_u23_c2b_stop_and_room import _open_store, _stop_reply

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class Host:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply or _stop_reply()

    def call(self, method, **args):
        self.calls.append((method, args))
        return self.reply


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (200, {"ok": True}))
    monkeypatch.setattr(room_module, "_session_process", lambda row: "gone")
    monkeypatch.setattr(room_module, "_read_opencode_active", lambda: {})
    with _open_store() as store:
        with store.write("state") as tx:
            _primary(tx)
        yield store, Room.over(store), Host()


def _row(store, sid):
    return dict(store.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])


def _env(engine, sid):
    if engine == "opencode":
        return {"OPENCODE_SESSION_ID": sid}
    prefix = "CC_CONTEXT" if engine == "claude" else "AGY_CONTEXT"
    return {f"{prefix}_EXECUTION_ID": sid, f"{prefix}_GENERATION": "1", f"{prefix}_BINDING": "test-binding"}


def _cover(store, sid, kind, seq=1, *, close=False):
    row = _row(store, sid)
    with store.write("state") as tx:
        mid = _message(tx, f"input:{sid}:{seq}", sid, state="passed", passed_to=sid,
                       passed_seq=seq, generation=row["generation"], passed_at=20.0)
    sessions.stop(store, caller=sid, covers=mid, kind=kind, close=close,
                  stance_note=f"Genuine {kind} covering note.", env=_env(row["engine"], sid), now=30.0 + seq)
    return mid


def _close(store, room, host, sid, **kwargs):
    return oc_seat.stop_session(sid, store=store, room=room, host=host, by="ses-primary",
                                env={"OPENCODE_SESSION_ID": "ses-primary"}, explicit_close=True, **kwargs)


@pytest.mark.parametrize("engine", ["claude", "antigravity", "opencode"])
@pytest.mark.parametrize("kind", ["partial", "waiting", "done"])
def test_c01_explicit_close_preserves_genuine_cover_and_independent_effects(world, engine, kind):
    store, room, host = world
    sid = f"subject-{engine}"
    with store.write("state") as tx:
        _seed(tx, sid, engine=engine, role="manager_sub")
    _cover(store, sid, kind)
    before = _row(store, sid)
    programs = [tuple(r) for r in store.read("SELECT * FROM programs")]
    notices = [tuple(r) for r in store.read("SELECT * FROM messages WHERE kind = 'notice'")]
    receipt = _close(store, room, host, sid)
    after = _row(store, sid)
    assert after["explicit_closed"] == receipt["explicit_closed"] == 1
    assert receipt["explicit_close_recorded"] is True and receipt["changed"] is True
    for column in ("covered_seq", "stop_kind", "stopped_at", "stop_note"):
        assert after[column] == before[column]
    assert [tuple(r) for r in store.read("SELECT * FROM programs")] == programs
    assert [tuple(r) for r in store.read("SELECT * FROM messages WHERE kind = 'notice'")] == notices
    assert after["live_state"] == "stopped"
    assert room.session(sid, live=False)["data"]["explicit_closed"] == 1
    assert receipt["generation"] == before["generation"]
    assert receipt["stop_result"] == ((200, {"ok": True}) if engine == "opencode" else host.reply)
    if engine != "opencode":
        assert after["stop_act_generation"] == 1 and len(host.calls) == 1


def test_c02_first_close_after_rule_c_retires_x22_once_and_touches_activity_once(world, tmp_path, monkeypatch):
    store, room, host = world
    with store.write("state") as tx:
        _seed(tx, "cc-idle", role="manager_sub")
        _message(tx, "owed:idle", "cc-idle", state="passed", passed_to="cc-idle",
                 passed_seq=1, generation=1, passed_at=20.0)
        deadline = _message(tx, "deadline:cc-idle:1", "role:inbox", kind="ring", wake="at:9999")
    with store.write("supervision") as tx:
        tx.execute("INSERT INTO session_supervision(session, deadline_n, deadline_id) VALUES ('cc-idle', 1, ?)",
                   (deadline,))
    _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")
    with store.write(park_write_modules()) as tx:
        sessions.mark_stopped(tx, session="cc-idle", cause="act", actor="job:oc-lifecycle", env={}, now=40.0)
    assert _row(store, "cc-idle")["explicit_closed"] is None
    assert store.read("SELECT state FROM messages WHERE id = ?", (deadline,))[0][0] == "waiting"
    monkeypatch.setattr(sessions.time, "time", lambda: 50.0)
    receipt = _close(store, room, host, "cc-idle")
    assert receipt["changed"] is False and receipt["explicit_close_recorded"] is True
    assert _row(store, "cc-idle")["last_activity_at"] == 50.0
    assert store.read("SELECT state, returned_why FROM messages WHERE id = ?", (deadline,))[0][:] == ("returned", "retired")
    monkeypatch.setattr(sessions.time, "time", lambda: 70.0)
    receipt = _close(store, room, host, "cc-idle")
    assert receipt["explicit_closed"] == 1 and receipt["explicit_close_recorded"] is False
    assert _row(store, "cc-idle")["last_activity_at"] == 50.0


@pytest.mark.parametrize("kind,expected", [("partial", "covered:partial"), ("waiting", "closed")])
def test_c03_tower_counterexample_retains_ring_outcome_note_and_later_cover(world, kind, expected):
    store, room, host = world
    with store.write("state") as tx:
        _seed(tx, "ses-sub", engine="opencode", role="manager_sub")
    mid = _cover(store, "ses-sub", kind)
    _close(store, room, host, "ses-sub")
    with store.write("state") as tx:
        rid = _message(tx, "ring:subject", "role:inbox", kind="ring", wake=f"covered:{mid}", body="Observe coverage.")
        ring = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (rid,)).fetchone())
        assert messages.evaluate_wake(tx, ring, now=50.0)[:2] == (True, expected)
        text = compose_delivered_text(ring, ring, rang_on=expected, tx=tx)
        assert f"rang_on: {expected}" in text
        assert (f"Genuine {kind} covering note." in text) is expected.startswith("covered:")
        assert "covered:done" not in text and "covered:close" not in text
    # A real later covering act is still legal; the close marker is final for pills only.
    _cover(store, "ses-sub", "done", seq=2)
    assert (_row(store, "ses-sub")["explicit_closed"], _row(store, "ses-sub")["stop_kind"]) == (1, "done")


def test_c02_x22_refusal_rolls_back_first_close_and_preserves_admission(world, monkeypatch):
    store, room, host = world
    with store.write("state") as tx:
        _seed(tx, "cc-sub", role="manager_sub")
    original = identity.load_extension_fillers()

    def refuse(tx, **kwargs):
        raise StateRefused("proof_refusal", "The transactional effect refused.")

    class Extensions:
        def hooks_for(self, name):
            return [("F5", refuse)] if name == "X22" else original.hooks_for(name)

        def __getattr__(self, name):
            return getattr(original, name)

    monkeypatch.setattr(identity, "load_extension_fillers", lambda: Extensions())
    with pytest.raises(oc_backend.SeatError, match="proof_refusal"):
        _close(store, room, host, "cc-sub")
    assert _row(store, "cc-sub")["explicit_closed"] is None
    assert _row(store, "cc-sub")["live_state"] == "running" and host.calls == []


@pytest.mark.parametrize("kind,close_on_done", [("done", 0), ("done", 1), ("partial", 0), ("handoff", 0)])
def test_c05_real_closing_card_is_not_administrative_close(world, kind, close_on_done):
    store, _room, _host = world
    with store.write("state") as tx:
        _seed(tx, "ses-card", engine="opencode", close_on_done=close_on_done)
    _cover(store, "ses-card", kind, close=not close_on_done)
    assert _row(store, "ses-card")["live_state"] == "stopped"
    assert _row(store, "ses-card")["explicit_closed"] is None


def test_c05_gone_failed_start_and_resume_do_not_author_close(world):
    store, _room, _host = world
    with store.write("state") as tx:
        _seed(tx, "ses-gone", engine="opencode")
        _seed(tx, "cc-failed")
        sessions.mark_stopped(tx, session="ses-gone", cause="gone", now=40.0)
    with store.write(park_write_modules()) as tx:
        sessions.close_failed_start(tx, session="cc-failed", now=40.0)
    assert all(_row(store, sid)["explicit_closed"] is None for sid in ("ses-gone", "cc-failed"))
    with store.write(resume_write_modules()) as tx:
        sessions.mark_running(tx, session="ses-gone", reconcile=True, now=50.0)
    assert _row(store, "ses-gone")["explicit_closed"] is None


def test_c05_close_survives_generation_resume_and_reopen(tmp_path, monkeypatch):
    path = tmp_path / "persistent.sqlite3"
    with _open_store(path) as store:
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "cc-resume", role="manager_sub")
        _close(store, Room.over(store), Host(), "cc-resume")
        with store.write(resume_write_modules()) as tx:
            result = sessions.next_generation(
                tx, session="cc-resume", expected_generation=1, boot_id="lifecycle-test-boot",
                binding_sha256="b" * 64, preflight=_ok_preflight(_write_cfg(tmp_path)), now=80.0,
            )
        assert result["generation"] == 2
    with Store.open(path) as store:
        row = Room.over(store).session("cc-resume", live=False)["data"]
        assert row["explicit_closed"] == 1 and row["live_state"] == "running"


def test_c05_birth_null_is_in_core_vocabulary_but_one_is_refused(world):
    store, _room, _host = world
    assert "explicit_closed" in sessions._CORE_SESSION_COLUMNS
    with pytest.raises(StateRefused, match="explicit_closed must be None at start"):
        with store.write("state") as tx:
            sessions.start(tx, core_row={"id": "ses-born", "engine": "opencode", "role": "worker",
                                        "program_kind": "freestanding", "close_on_done": 0,
                                        "explicit_closed": 1}, env={})


def test_c05_gone_cannot_declare_explicit_close(world):
    store, _room, _host = world
    with store.write("state") as tx:
        _seed(tx, "ses-gone", engine="opencode")
    with pytest.raises(StateRefused, match="explicit_close"):
        with store.write("state") as tx:
            sessions.mark_stopped(tx, session="ses-gone", cause="gone", explicit_close=True)
    assert _row(store, "ses-gone")["explicit_closed"] is None


@pytest.mark.parametrize("surface", ["seat", "room", "claude", "neon"])
def test_c06_explicit_cli_adapters_commit_through_real_core(world, surface, capsys):
    store, room, host = world
    engine = "antigravity" if surface == "neon" else "claude"
    sid = ("agy-" if engine == "antigravity" else "cc-") + "12345678-1234-4234-8234-123456789abc"
    with store.write("state") as tx:
        _seed(tx, sid, engine=engine, role="manager_sub")
    env = {"OPENCODE_SESSION_ID": "ses-primary"}
    if surface == "seat":
        assert oc_seat.cmd_close(argparse.Namespace(sid=sid), store=store, room=room, host=host, env=env) == 0
    elif surface == "room":
        assert oc_room._room_close(room, {"target": sid}, env=env, host=host)["ok"]
    elif surface == "claude":
        assert oc_claude.cancel(sid, store=store, host=host, env=env)["explicit_closed"] == 1
    else:
        assert oc_agy.close(sid, store=store, host=host, env=env)["explicit_closed"] == 1
    assert _row(store, sid)["explicit_closed"] == 1 and len(host.calls) == 1


def test_c06_unsettled_native_receipt_does_not_erase_committed_fact(world):
    store, room, _host = world
    with store.write("state") as tx:
        _seed(tx, "cc-unsettled", role="manager_sub")
    receipt = _close(store, room, Host(_stop_reply(status="not_known", code="process_not_known")), "cc-unsettled")
    assert receipt["explicit_closed"] == 1 and receipt["stop_result"]["status"] == "not_known"
    assert receipt["desk_item"] and _row(store, "cc-unsettled")["explicit_closed"] == 1


@pytest.mark.parametrize("managed,badge_ok,refused", [(True, True, False), (True, False, False),
                                                    (False, True, False), (True, True, True)])
def test_c06_page_close_reports_page_before_engine_and_keeps_effects_separate(
    world, monkeypatch, capsys, managed, badge_ok, refused,
):
    store, room, host = world
    if managed:
        with store.write("state") as tx:
            _seed(tx, "cc-page", role="manager_sub", label="408-a")
    order = []

    class Workflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def call(self, family, verb, params):
            order.append(verb)
            return '{"success": false, "error": "Badge removal failed."}' if verb == "remove" and not badge_ok else '{"success": true}'

    async def page(wf, sid):
        return {"id": "408-a", "state": oc_session.LIVE, "uuid": "page-id",
                "sub_dock": "sub-dock", "name": "Sub-session 408-a #mgr-watch"}

    async def tail(*args):
        return "(empty)"

    async def watch(*args):
        return "Watch tenure is unchanged."

    real_stop = oc_seat.stop_session

    def stop(sid, **kwargs):
        assert "408-a closed" in capsys.readouterr().out
        order.append("engine")
        return real_stop(sid, store=store, room=room, host=host,
                         by=None if refused else "ses-primary", env={}, **kwargs)

    monkeypatch.setattr(oc_session, "_open_wf", Workflowy)
    monkeypatch.setattr(oc_session, "_tail_text", tail)
    monkeypatch.setattr(oc_session, "watch_tenure", watch)
    borrowed = SimpleNamespace(session_by_label=room.session_by_label, store=SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: borrowed))
    monkeypatch.setattr(oc_seat, "stop_session", stop)
    rc = asyncio.run(oc_session.cmd_close(SimpleNamespace(page=page), SimpleNamespace(id="408-a", force=False)))
    assert rc == (1 if not managed or refused else 0)
    output = capsys.readouterr()
    assert order[:2] == ["update_emoji", "remove"]
    if managed:
        assert order[-1] == "engine"
        assert _row(store, "cc-page")["explicit_closed"] == (None if refused else 1)
    else:
        assert "not recorded" in output.out + output.err and "engine" not in order
    if refused:
        assert "no_identity" in output.out + output.err


def test_c07_pills_exclude_closed_subs_before_projection_but_keep_labels_and_exact_access(world, monkeypatch):
    store, room, host = world
    with store.write("state") as tx:
        for n in range(5000):
            _seed(tx, f"history-{n}", engine="opencode", live_state="stopped")
        for n in range(6):
            _seed(tx, f"primary-{n}", engine="opencode", role="manager", live_state="stopped",
                  last_activity_at=float(n), started_at=float(20 - n))
        for sid, activity in (("ses-old", -100.0), ("ses-null", None), ("ses-tie-a", 1.0),
                              ("ses-tie-b", 1.0), ("ses-closed", 100.0), ("ses-resumed", 200.0),
                              ("ses-purged", 300.0)):
            _seed(tx, sid, engine="opencode", role="manager_sub", parent="ses-primary",
                  label=f"408-{sid}", last_activity_at=activity, live_state="stopped")
    for sid in ("ses-closed", "ses-resumed"):
        _close(store, room, host, sid)
    with store.write("state") as tx:
        sessions.mark_running(tx, session="ses-resumed", reconcile=True, now=300.0)
    with store.write("purge") as tx:
        tx.execute("INSERT INTO purges(target, engine, state, members_json) VALUES "
                   "('ses-purged', 'opencode', 'purged', '[]')")
    projected, observations = [], []
    original = room._project_session_view

    def project(row, **kwargs):
        projected.append(row["id"])
        return original(row, **kwargs)

    monkeypatch.setattr(room, "_project_session_view", project)
    monkeypatch.setattr(room_module, "_read_opencode_active", lambda: observations.append("active") or {})
    expected = {"ses-primary", "primary-1", "primary-2", "primary-3", "primary-4", "primary-5",
                "ses-old", "ses-null", "ses-tie-a", "ses-tie-b"}
    result = room.manager_pills(roles=("manager", "manager_sub"))
    assert result["ok"], result
    assert set(projected) == {row["id"] for row in result["items"]} == expected
    assert len(projected) == len(expected) and observations == ["active"]
    assert result["items"][0]["id"] == "ses-primary"
    assert "408-ses-closed" in result["data"]["sub_session_labels"]
    assert "408-ses-resumed" in result["data"]["sub_session_labels"]
    assert room.session("ses-closed", live=False)["data"]["explicit_closed"] == 1
    assert room.session("ses-resumed", live=False)["data"]["live_state"] == "running"
    projected.clear()
    observations.clear()
    reader = importlib.import_module("manager-v2.reader")
    payload = reader.managers_payload(room)
    assert set(projected) == expected and observations == ["active"]
    assert {row["id"] for row in payload["managers"]} == expected


@pytest.mark.parametrize("kind", ["done", "partial"])
def test_c04_real_summary_retention_boom_and_display_keep_covering_meanings(world, monkeypatch, capsys, kind):
    import history_trim
    import oc_view_research

    store, room, host = world
    monkeypatch.setattr(room_module, "read_process", lambda *_: "gone")
    with store.write("state") as tx:
        tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:PC004]', 'full', 'open')")
        _seed(tx, "cc-reader", program="[ap:PC004]", program_kind="program")
    _cover(store, "cc-reader", kind)
    _close(store, room, host, "cc-reader")
    row = room.session("cc-reader")["data"]
    assert row["explicit_closed"] == 1
    assert row["shows"] == ("done" if kind == "done" else "gone")
    assert row["last_stop"] == {"stop_kind": kind, "stopped_at": 31.0,
                                "stop_note": f"Genuine {kind} covering note.", "covered_seq": 1}
    facts = room.trim_facts("cc-reader")["data"]
    assert facts["stop_kind"] == kind and facts["owes_work"] is False
    assert history_trim._eval_facts_1_to_5(
        facts, automatic=True, retention_days=7, now=_row(store, "cc-reader")["last_activity_at"] + 8 * 86400,
    ) == (None if kind == "done" else "program_open_not_done")
    assert oc_view_research._seat_terminal_end(row) == {
        "phase": "done" if kind == "done" else "attention", "category": kind,
    }
    assert oc_seat.cmd_info(argparse.Namespace(sid="cc-reader", json=True), store=store, room=room, live=False) == 0
    displayed = json.loads(capsys.readouterr().out)
    assert displayed["stop_kind"] == kind and displayed["stopped_at"] == 31.0
    assert displayed["explicit_closed"] == 1
    reader = importlib.import_module("manager-v2.reader")
    meta = reader.session_meta(row)
    assert meta["explicit_closed"] == 1 and meta["stop_kind"] == kind and meta["stopped_at"] == 31.0


@pytest.mark.parametrize("kind", ["waiting", "halted", "done"])
def test_c04_quota_watch_uses_real_blocked_cover_not_close(world, tmp_path, monkeypatch, kind):
    import oc_login_watch
    import test_oc_login_watch as old

    _unused, _room, host = world
    store, registry, cfg, folder_b = old._setup_env(tmp_path)
    try:
        old._select(store, label="work", config_dir=folder_b, ident=old.ID_B, scope=old.SCOPE_B, version=1)
        old._seed_session(store, cfg, "cc-quota", role="worker", login_id=old.ID_A,
                          login_dir="default", login_scope=old.SCOPE_A)
        with store.write("state") as tx:
            _primary(tx)
            tx.execute("UPDATE sessions SET stop_kind = ? WHERE id = 'cc-quota'", (kind,))
        _close(store, Room.over(store), host, "cc-quota")
        with store.write("state") as tx:
            sessions.mark_running(tx, session="cc-quota", reconcile=True, now=old.NOW)
        monkeypatch.setattr(room_module, "_session_process", lambda row: "alive")
        moved = []
        oc_login_watch.run_once(
            store=store, now=old.NOW, registry_file=registry, config_path=cfg,
            auth_reader=lambda d: old._auth(old.EMAIL_A if d is None else old.EMAIL_B),
            bound_reader=lambda d, *, login_expires_at:
                old._bound_401() if d is None else old._bound_ok(old.SCOPE_B, seven_day=20.0),
            resume_caller=lambda **kw: moved.append(kw) or {"generation": 2},
            mail_sender=lambda **kw: {"ok": True},
        )
        assert _row(store, "cc-quota")["explicit_closed"] == 1
        assert [r["session"] for r in moved] == ([] if kind == "done" else ["cc-quota"])
    finally:
        store.close()


@pytest.mark.parametrize("kind", ["partial", "waiting", "done"])
def test_c01_real_program_lead_stance_and_notices_survive_close(world, kind):
    store, room, host = world
    with store.write("state") as tx:
        tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:PCLEAD]', 'full', 'open')")
        _seed(tx, "ses-lead", engine="opencode", program="[ap:PCLEAD]", program_kind="program",
              seat="program:[ap:PCLEAD]", seat_number=1, holds_seat=1)
    _cover(store, "ses-lead", kind)
    stance = tuple(store.read("SELECT stance, stance_note, stance_at FROM programs")[0])
    notices = [tuple(r) for r in store.read("SELECT * FROM messages WHERE kind = 'notice'")]
    _close(store, room, host, "ses-lead")
    assert _row(store, "ses-lead")["explicit_closed"] == 1
    assert tuple(store.read("SELECT stance, stance_note, stance_at FROM programs")[0]) == stance
    assert [tuple(r) for r in store.read("SELECT * FROM messages WHERE kind = 'notice'")] == notices
    assert bool(notices) is (kind == "done")


def test_c05_real_seal_leaves_administrative_close_null(world):
    from engine.state import programs, seal_write_modules

    store, room, _host = world
    with store.write("state") as tx:
        tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:PCSEAL]', 'full', 'open')")
        _seed(tx, "ses-sealed", engine="opencode", program="[ap:PCSEAL]", program_kind="program")
    with store.write(seal_write_modules()) as tx:
        programs.seal(tx, id="[ap:PCSEAL]", caller="ses-primary", env={}, now=40.0)
    assert room.session("ses-sealed", live=False)["data"]["live_state"] == "stopped"
    assert _row(store, "ses-sealed")["explicit_closed"] is None


def test_c09_feature_uses_migrated_store_without_a_missing_column_fallback(tmp_path):
    from engine.state import schema
    from test_partc_close_schema import _v16

    path = tmp_path / "ordered.sqlite3"
    with Store.open(path, create=True) as store:
        _v16(store)
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "cc-feature", role="manager_sub")
    with Store.open(path, exclusive=True) as store:
        assert schema.ensure(store) == 20
        assert tuple(store.read("SELECT version, min_writer_version, min_reader_version "
                                "FROM engine_schema WHERE name = 'state'")[0]) == (20, 20, 19)
    with _open_store(path) as store:
        receipt = _close(store, Room.over(store), Host(), "cc-feature")
        assert receipt["explicit_closed"] == 1 and receipt["explicit_close_recorded"] is True
    with Store.reader(path) as store:
        assert store.read("SELECT explicit_closed FROM sessions WHERE id = 'cc-feature'")[0][0] == 1
