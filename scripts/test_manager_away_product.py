"""Locked revision 8 product seams, using only isolated stores and inert native transports."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess

import pytest

from engine import identity
from engine.app.fillers import x14_record_door_and_provenance
from engine.desk import Desk
from engine.msg.away import ManagerAway
from engine.operations import create_opencode_restart_request, recover_opencode_restart_run
from engine.room import Room
from engine.state import StateRefused, messages
from engine.supervision import UnitNotices
from memory.l1_history import classify_message
import oc_ask
import oc_away
import oc_desk
import oc_engine
import oc_inbox_agent
import oc_runon_alert
import oc_steer
import oc_tripwire

from test_manager_away import OP, _claim, _hold, _insert, _release, _row, _session, store


@pytest.mark.parametrize("command", ["steer", "ask"])
def test_emergency_cli_prechecks_actual_key_before_capture(store, monkeypatch, tmp_path, command):
    _hold(store)
    text = tmp_path / "message.md"
    text.write_text("Explicit emergency for the primary.")
    captures = []
    monkeypatch.setattr(oc_ask, "emit_delivery_and_context_notes", lambda *a, **k: None)
    module = oc_steer if command == "steer" else oc_ask
    argv = ["--manager", "primary", "--file", str(text), "--key", "same", "--emergency"]
    if command == "steer":
            argv += ["--asks", "--record", "--socket", "[ap:SOCKET]"]
    else:
        argv += ["--socket", "[ap:SOCKET]"]
    args = module.build_parser().parse_args(argv)
    kwargs = dict(
        store=store, env={"OPENCODE_SESSION_ID": "ses-sender"},
        capture=lambda *a: (captures.append(a) or "[ap:CAPTURE]"), out=lambda s: None,
    )
    if command == "steer":
        kwargs["freeze"] = lambda *a: None
        kwargs.pop("out")
    invoke = module.run if command == "steer" else module.ask
    assert invoke(args, **kwargs) == 0
    assert invoke(args, **kwargs) == 0
    assert len(captures) == 1
    key = messages.emergency_key("ses-sender", f"{command}:ses-sender:same")
    row = Room.over(store).message_by_key(key)["data"]
    assert row["kind"] == "ask"
    assert row["wake"] == "now"
    assert _claim(store, row["id"])[0]
    assert Room.over(store).manager_away()["data"]["mode"] == "holding"


@pytest.mark.parametrize("door", ["loopback", "paired:test", "cloudflare_access:dan"])
def test_away_app_provenance_is_operational_on_actual_door(store, door):
    row = _insert(store, "provenance")
    with store.write("state") as tx:
        x14_record_door_and_provenance(
            tx, phase="record", sender="app:oc-manager-app", to="role:primary",
            kind="away", key="away:1", wake="now", door=door, message_id=row["id"],
        )
    result = _row(store, row["id"])
    assert result["author_kind"] == "app_notice"
    assert result["door"] == door
    assert result["original_text"] is None and result["reply_segments_json"] is None
    # Even a malformed legacy authorship claim cannot promote operational controls.
    assert not classify_message({
        **result, "kind": "away", "sender": "app:oc-manager-app",
        "author_kind": "dan_app", "original_text": "Not human prose.",
    }).promote


def test_non_app_away_exclusion_preserves_recorded_author_kind(store):
    control = _hold(store)
    actual = Room.over(store).message(control["id"])["data"]
    assert actual["author_kind"] == "agent"
    classified = classify_message(actual)
    assert not classified.promote and classified.status == "away_control"
    assert classified.author_kind == actual["author_kind"]


def test_generic_final_failure_cohort_stays_ordinary_held(store):
    _hold(store)
    for unit in ("oc-one.service", "oc-two.service", "oc-three.service"):
        with store.write(("state", "supervision")) as tx:
            receipt = UnitNotices.final_failure(tx, {
                "manager": "system", "unit": unit, "sender": "job:oc-infra-watch",
                "invocation_id": f"invocation:{unit}", "observed_at": 1200,
                "active_state": "failed", "service_result": "exit-code",
            })
        row = _row(store, receipt["message_id"])
        assert row["key"].startswith("unit-final:")
        assert not _claim(store, row["id"])[0]
    assert Room.over(store).manager_away()["data"]["held_count"] == 3


def test_inbox_emergency_relay_preserves_all_custody_and_retry(store):
    _hold(store)
    env = _session(store, "ses-inbox")
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET seat='role:inbox', holds_seat=1 WHERE id='ses-inbox'")
    roots = []
    for n in range(2):
        row = _insert(store, f"inbox:{n}", to="role:inbox", kind="ask")
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state='passed', passed_to='ses-inbox', passed_seq=? WHERE id=?",
                       (n + 2, row["id"]))
        roots.append(row["id"])
    kwargs = dict(to="primary", items=roots, key="relay", emergency=True, env=env, now=1500)
    first = oc_inbox_agent.relay(store, **kwargs)
    second = oc_inbox_agent.relay(store, **kwargs)
    assert first["created"] and not second["created"]
    assert first["relay_message_id"] == second["relay_message_id"]
    relay = _row(store, first["relay_message_id"])
    assert relay["key"] == messages.emergency_key("ses-inbox", "inbox-relay:role:primary:relay")
    assert relay["wake"] == "now" and _claim(store, relay["id"])[0]
    custody = store.read("SELECT root_message_id, source_message_id FROM desk_relays WHERE relay_message_id=?",
                         (relay["id"],))
    assert sorted(tuple(r) for r in custody) == [(r, r) for r in roots]


@pytest.mark.parametrize("age,mode,allowed", [
    (3600, "holding", False), (3600.01, "holding", True),
    (5000, "catching_up", False), (5000, "not_holding", False),
])
def test_desk_restart_strict_boundary_and_transaction_bound_read(store, monkeypatch, age, mode, allowed):
    _hold(store)
    env = _session(store, "ses-desk-run")
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET role='desk-run', live_state='running' WHERE id='ses-desk-run'")
    with store.write("desk") as tx:
        tx.execute(
            "INSERT INTO desk_runs(run_id, desk_label, desk_session, dispatcher, m1_message_id, started_at, state, legacy_imported) "
            "VALUES ('DK-test', 'Desk-test', 'ses-desk-run', 'ses-sender', "
            "(SELECT seat_input FROM sessions WHERE id='ses-desk-run'), 1000, 'open', 0)"
        )
    real = Room.manager_away
    seen = []
    def read(room, *, tx=None):
        assert tx is store._tx
        assert tx is not None
        seen.append(tx)
        result = real(room, tx=tx)
        result["data"]["mode"] = mode
        return result
    monkeypatch.setattr(Room, "manager_away", read)
    if not allowed:
        with pytest.raises(StateRefused) as caught:
            create_opencode_restart_request(store, request_id="request", env=env, now=1000 + age)
        assert caught.value.code == "no_authority"
        assert not store.read("SELECT * FROM opencode_restart_requests")
    else:
        row, created = create_opencode_restart_request(store, request_id="request", env=env, now=1000 + age)
        assert created and row["requested_by"] == "ses-desk-run"
        with store.write("operations") as tx:
            tx.execute("INSERT INTO opencode_restart_runs(id,boot_id,state,started_at) VALUES ('run','boot','started',1000)")
        result = recover_opencode_restart_run(
            store, run_id="run", current_boot_id="new-boot", env=env, now=1000 + age,
        )
        assert result["state"] == "not known"
    assert seen


def test_away_status_admits_the_inbox_holder_and_no_ordinary_session(store):
    _hold(store)
    inbox = _session(store, "ses-inbox")
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET seat='role:inbox', holds_seat=1 WHERE id='ses-inbox'")
    oc_away._admit_status(store, inbox)
    with pytest.raises(StateRefused) as caught:
        oc_away._admit_status(store, _session(store, "ses-ordinary"))
    assert caught.value.code == "no_authority"


def test_desk_horizon_includes_the_supplied_fresh_snapshot():
    away = {"ok": True, "data": {"mode": "holding", "away_since": 1000, "held_count": 4,
                                "arrived_since_release": 0, "report": None}}
    text = oc_desk.first_message("run", "label", "writer", [], {}, {}, desk_page="Desk instructions.", away=away)
    assert json.dumps(away, ensure_ascii=False, sort_keys=True) in text
    assert "not a presence reading" in text


def test_on_demand_registry_has_one_service_watch_and_no_timer(tmp_path):
    path = tmp_path / "ownership.toml"
    path.write_text('''[[units]]
unit = "oc-catch-up.service"
manager = "system"
class = "on_demand_job"
halt_class = "pause"
''')
    rows = oc_tripwire.load_unit_registry(path)
    assert rows[0]["timer"] is None
    assert oc_engine.load_watched_units(path) == (
        oc_engine.WatchedUnit("oc-catch-up.service", "system", "timer_service"),
    )
    path.write_text(path.read_text().replace('class = "on_demand_job"', 'class = "timer_job"'))
    for load in (oc_engine.load_watched_units, oc_tripwire.load_unit_registry):
        with pytest.raises(ValueError, match="timer"):
            load(path)


def test_public_selected_install_prints_only_selection(capsys):
    assert oc_engine.main(["install", "--unit", "oc-engine-alert.service", "--print"]) == 0
    text = capsys.readouterr().out
    assert "oc-engine-alert.service" in text and "daemon-reload" in text
    assert "$ sudo -n systemctl enable" not in text
    assert "# /etc/systemd/system/oc-engine.service" not in text


def test_required_runon_alert_prechecks_emergency_key_before_second_capture(store, tmp_path):
    _hold(store)
    captures = []
    async def capture(*args):
        captures.append(args)
        return "[ap:RUNON]"
    payload = {"label": "TEST", "repair_status": "repaired", "session": "ses-sender", "hits": []}
    kwargs = dict(root=tmp_path, store=store, env={"OPENCODE_SESSION_ID": "ses-sender"},
                  key="required", capture_fn=capture)
    first = asyncio.run(oc_runon_alert.publish_alert(payload, "[ap:PARENT]", **kwargs))
    second = asyncio.run(oc_runon_alert.publish_alert(payload, "[ap:PARENT]", **kwargs))
    assert len(captures) == 1 and first["message_id"] == second["message_id"]
    row = _row(store, first["message_id"])
    assert row["key"] == messages.emergency_key("ses-sender", "runon:ses-sender:required")
    assert _claim(store, row["id"])[0]


@pytest.mark.parametrize("door", ["loopback", "paired:verified-request", "cloudflare_access:dan@example.invalid"])
def test_published_actual_door_flows_through_owner_and_retry_adapter(store, monkeypatch, door):
    import oc_away
    monkeypatch.setattr(identity, "attested_unit", lambda **k: ("app", "oc-manager-app"))
    monkeypatch.setattr(oc_away, "_unit_read", lambda: {"ok": False, "error": "Unit reading unavailable"})
    owner = ManagerAway(store, clock=lambda: 2000)
    control = owner.set_hold(OP, attested_actor=True, env={}, door=door)
    original = _insert(store, "held-ask", kind="ask")
    release = owner.begin_catch_up(OP, attested_actor=True, env={}, door=door)
    descriptor = Room.over(store).message_by_key(f"away-batch:{OP}")["data"]
    assert release["revision"] == 2
    with pytest.raises(StateRefused) as missing:
        oc_away.retry(store, operation=OP, expected_revision=2, attested_actor=True, env={})
    assert missing.value.code == "invalid_door"
    assert Room.over(store).manager_away()["data"]["revision"] == 2
    retried = oc_away.retry(
        store, operation=OP, expected_revision=2, attested_actor=True, env={}, door=door,
    )
    assert retried["control"]["revision"] == 3
    for row in (control, release, descriptor, retried["control"]):
        actual = Room.over(store).message(row["id"])["data"]
        assert actual["door"] == door and actual["author_kind"] == "app_notice"
        assert actual["original_text"] is None and actual["reply_segments_json"] is None
        assert not classify_message(actual).promote
    assert Room.over(store).manager_away_batch(OP)["data"]["descriptor"]["members"] == [original["id"]]
    assert Room.over(store).message(original["id"])["data"]["kind"] == "ask"


def test_emergency_preserves_published_one_way_notice_kind(store, tmp_path, monkeypatch):
    _hold(store)
    text = tmp_path / "notice.md"
    text.write_text("An explicit one-way emergency notice.")
    monkeypatch.setattr(oc_ask, "emit_delivery_and_context_notes", lambda *a, **k: None)
    args = oc_steer.build_parser().parse_args([
        "--manager", "primary", "--notice", "--emergency", "--key", "one-way", "--file", str(text),
    ])
    assert oc_steer.run(args, store=store, env={"OPENCODE_SESSION_ID": "ses-primary"}) == 0
    row = Room.over(store).message_by_key(
        messages.emergency_key("ses-primary", "steer:ses-primary:one-way"),
    )["data"]
    assert row["kind"] == "notice" and _claim(store, row["id"])[0]
