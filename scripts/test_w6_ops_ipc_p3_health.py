"""Immutable W6O-P3 acceptance tests: additive health JSON and shared PID identity.

All probes and sends terminate at fixture edges. The status path reads a real
private SQLite heartbeat; the check path still takes its real lock and writes
its real private memory file. W2-C installation tests render but install nothing.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil

import pytest

import oc_engine as engine
import oc_managers as managers
import proc_witness as witness
from engine.keeper import Keeper
from engine.store import Store
from test_w6_ops_ipc_p1_prelude import SCRIPTS, manifest_at


NOW = 1_800_000_000.0
STATUS_KEYS = {"heartbeat", "source", "fresh", "store_error", "unit", "check", "daily"}
CHECK_KEYS = {"state", "reason", "told", "sent", "owed", "memory", "jobs", "jobs_told", "jobs_sent"}
MANAGER_KEYS = (
    "current", "sessions", "programs_ask", "watch", "allocator", "inbox_agent", "standing",
    "claude_logins", "caller", "may_steer", "notes", "archive", "workflowy_size", "stores", "reaping",
)
LOCKED_UNITS = (
    "oc-engine.service", "oc-engine-check.service", "oc-engine-check.timer",
    "oc-engine-daily.service", "oc-engine-daily.timer",
    "oc-mail-claude.service", "oc-mail-opencode.service", "oc-mail-antigravity.service",
    "oc-desk-sweep.service", "oc-desk-sweep.timer",
)


def unit(name="oc-engine.service") -> dict:
    return {"installed": True, "enabled": "enabled", "active": "active", "sub": "running",
            "frozen": False, "restarts": 0, "since": NOW - 3600, "result": "success",
            "main_pid": 4242 if name == "oc-engine.service" else None}


def status_world(monkeypatch, *, age=5, mode="published"):
    identity = None if mode is None else {
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": "a" * 40, "tree": "b" * 40, "mode": mode,
        "root": f"/fixture/runtime/opencode-companion/{'a' * 40}", "checkout": "/fixture/checkout",
    }
    steps = {"fixture step": ["all old heartbeat values survive"]}
    if identity is not None:
        steps["source"] = identity
    with Store.open(create=True) as store:
        with store.write("engine") as tx:
            tx.execute(
                "INSERT INTO engine_heartbeat(id,pass,started_at,ended_at,pid,steps,errors) "
                "VALUES (1,?,?,?,?,?,?)",
                (7, NOW - age - 1, NOW - age, 4242, json.dumps(steps),
                 json.dumps({"fixture warning": ["preserve this old value"]})),
            )
        before = copy.deepcopy(Keeper(store, boot_at=None).heartbeat())
    before["source"] = before["steps"].pop("source", None)
    memory = {"last_look_at": NOW - 10, "state": "passing", "jobs": {"fixture": {"state": "ok"}}}
    daily = {"run": "DP-fixture", "state": "running", "session": "ses_fixture", "started_at": NOW - 100}
    monkeypatch.setattr(engine.time, "time", lambda: NOW)
    monkeypatch.setattr(engine, "unit_state", lambda name="oc-engine.service", **kw: unit(name))
    monkeypatch.setattr(engine, "recall", lambda: copy.deepcopy(memory))
    monkeypatch.setattr(engine, "last_daily", lambda: copy.deepcopy(daily))
    monkeypatch.setattr(engine, "_cmdline", lambda pid: (
        [f"/fixture/runtime/opencode-companion/{'a' * 40}/scripts/oc_engine.py"]
        if mode == "published" else []))
    return before, identity, memory, daily


@pytest.mark.parametrize("mode", ["published", "checkout_local", None],
                         ids=["published keeper", "checkout-local keeper", "unknown keeper source"])
@pytest.mark.parametrize("age,expected_code", [(5, 0), (3600, 2)], ids=["fresh", "stale"])
def test_engine_status_schema_is_additive_and_keeps_every_old_value_and_exit(
    monkeypatch, capsys, mode, age, expected_code,
):
    before, identity, memory, daily = status_world(monkeypatch, age=age, mode=mode)
    code = engine.main(["status", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == expected_code
    assert STATUS_KEYS <= payload.keys()
    assert payload["heartbeat"] == before
    assert payload["source"]["heartbeat"] == identity
    assert payload["source"]["commit"] == (identity["commit"] if identity else None)
    assert payload["unit"] == unit()
    assert payload["check"] == {"timer": unit("oc-engine-check.timer"), "memory": memory}
    assert payload["daily"] == {"timer": unit("oc-engine-daily.timer"), "last": daily}
    assert payload["store_error"] is None and payload["fresh"] is (expected_code == 0)
    assert payload.get("schema") == "engine-status/1"
    assert payload.get("source_mode") == (mode or "unknown")


def test_engine_status_unreadable_store_keeps_its_json_keys_and_exit_two(monkeypatch, capsys):
    def unavailable(*args, **kwargs):
        raise OSError("fixture store is unreadable")

    monkeypatch.setattr(Store, "open", unavailable)
    monkeypatch.setattr(engine, "unit_state", lambda name="oc-engine.service", **kw: unit(name))
    monkeypatch.setattr(engine, "recall", lambda: {})
    monkeypatch.setattr(engine, "last_daily", lambda: None)
    monkeypatch.setattr(engine, "_cmdline", lambda pid: [])
    assert engine.main(["status", "--json"]) == 2
    data = json.loads(capsys.readouterr().out)
    assert STATUS_KEYS <= data.keys()
    assert data["heartbeat"] is None and data["fresh"] is False
    assert "fixture store is unreadable" in data["store_error"]
    assert data.get("schema") == "engine-status/1" and data.get("source_mode") == "unknown"


@pytest.mark.parametrize("refused", [False, True], ids=["passing exit zero", "owed alarm exit one"])
def test_engine_check_schema_preserves_all_nine_fields_and_existing_exit_codes(monkeypatch, capsys, refused):
    monkeypatch.setattr(engine.time, "time", lambda: NOW)
    monkeypatch.setattr(engine, "_halt", lambda: None)
    monkeypatch.setattr(engine, "unit_state", lambda name="oc-engine.service", **kw: unit(name))
    monkeypatch.setattr(engine, "keeper_reading", lambda **kw: {
        "at": NOW - (3600 if refused else 5), "pass": 7, "errors": {},
    })
    monkeypatch.setattr(engine, "JOBS", ())
    monkeypatch.setattr(engine, "job_readings", lambda memory=None: {})
    sends = []

    def send(text, **kwargs):
        sends.append(text)
        return {"outcome": "refused", "to": "fixture primary", "code": 1, "detail": "fixture refusal"}

    monkeypatch.setattr(engine, "send", send)
    assert engine.main(["check", "--json"]) == (1 if refused else 0)
    payload = json.loads(capsys.readouterr().out)
    assert CHECK_KEYS <= payload.keys()
    assert payload["state"] == ("hung" if refused else "passing")
    assert isinstance(payload["reason"], str) and payload["reason"]
    assert payload["owed"] is refused
    assert payload["told"] == ("alarm" if refused else None)
    assert payload["sent"] == (
        {"outcome": "refused", "to": "fixture primary", "code": 1, "detail": "fixture refusal"} if refused else None)
    assert payload["jobs"] == {} and payload["jobs_told"] == [] and payload["jobs_sent"] is None
    assert isinstance(payload["memory"], dict)
    assert bool(sends) is refused
    assert payload.get("schema") == "engine-check/1"


def test_engine_check_busy_path_retains_all_existing_fields(monkeypatch, capsys):
    from contextlib import nullcontext
    old = {"last_look_at": NOW - 5, "fixture memory": {"unrelated": "preserved"}}
    monkeypatch.setattr(engine, "_alone", lambda *args: nullcontext(False))
    monkeypatch.setattr(engine, "recall", lambda: copy.deepcopy(old))
    assert engine.main(["check", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert CHECK_KEYS <= payload.keys()
    assert payload["state"] == "busy" and payload["memory"] == old
    assert payload["told"] is None and payload["sent"] is None and payload["owed"] is False
    assert payload["jobs"] is None and payload["jobs_told"] == [] and payload["jobs_sent"] is None
    assert payload.get("schema") == "engine-check/1"


def test_native_surface_v2b_v3_memory_mirror_is_preserved(monkeypatch):
    """A preservation test, deliberately green before the additive schema work."""
    started = {"fixture-runtime-sha": NOW - 100}
    monkeypatch.setattr(engine, "_halt", lambda: None)
    monkeypatch.setattr(engine, "keeper_reading", lambda **kw: {"at": NOW - 5, "pass": 7, "errors": {}})
    monkeypatch.setattr(engine, "judge_jobs", lambda *args: {})
    monkeypatch.setattr(engine, "_tell_jobs", lambda *args, **kw: (
        {"native-surface": {"state": "ok", "check_started": started}}, [], None))
    result = engine.check(NOW, world={"unit": unit(), "jobs": {}})
    assert result["memory"]["native-surface"] == {"check_started": started}
    assert engine.recall()["native-surface"] == {"check_started": started}


def manager_state(current="999") -> dict:
    return {
        "current": current, "sessions": [{"id": "999", "kind": "primary", "fixture": [1, 2]}],
        "programs_ask": {"id": "999", "how": "fixture route"}, "watch": {"id": None},
        "allocator": {"state": "idle"}, "inbox_agent": {"state": "working"},
        "standing": {"roles": {"fixture": {"state": "idle"}}},
        "claude_logins": [{"label": "fixture login", "warning": None}],
        "caller": {"conversation": "ses_fixture"}, "may_steer": {"999": {"allowed": True}},
        "notes": ["all original keys and values must survive"],
        "archive": {"line": "fixture archive"}, "workflowy_size": {"line": "fixture size"},
        "stores": {"line": "fixture stores"}, "reaping": {"line": "fixture reaping"},
        "conversations": {"private full inventory": ["not part of public JSON"]},
    }


@pytest.mark.parametrize("current,expected_code", [("999", 0), (None, 1)],
                         ids=["known primary", "unknown primary"])
def test_managers_schema_is_additive_for_all_fifteen_public_keys(monkeypatch, capsys, current, expected_code):
    from claude_headless import accounts
    state = manager_state(current)

    async def read(**kwargs):
        return copy.deepcopy(state)

    monkeypatch.setattr(managers, "manager_state", read)
    monkeypatch.setattr(accounts, "login_statuses", lambda: copy.deepcopy(state["claude_logins"]))
    for function, key in (
        ("archive_health", "archive"), ("workflowy_size_health", "workflowy_size"),
        ("stores_health", "stores"), ("reaping_health", "reaping"),
    ):
        monkeypatch.setattr(managers, function, lambda *args, key=key: copy.deepcopy(state[key]))
    assert managers.main(["--json"]) == expected_code
    payload = json.loads(capsys.readouterr().out)
    assert set(MANAGER_KEYS) <= payload.keys()
    assert {key: payload[key] for key in MANAGER_KEYS} == {key: state[key] for key in MANAGER_KEYS}
    assert "conversations" not in payload
    assert payload.get("schema") == "managers-status/1"


def patch_witness(monkeypatch, name, replacement):
    """Support either a module import or an existing direct Python import, not a new API."""
    monkeypatch.setattr(witness, name, replacement)
    if callable(getattr(engine, name, None)):
        monkeypatch.setattr(engine, name, replacement)


def test_process_cpu_reads_identity_through_existing_python_proc_witness(monkeypatch):
    real = witness.proc_witness
    calls = []

    def read(pid, *, include_boot_id=True):
        calls.append((pid, include_boot_id))
        return real(pid, include_boot_id=include_boot_id)

    patch_witness(monkeypatch, "proc_witness", read)
    result = engine.process_cpu(os.getpid())
    assert calls and calls[0][0] == os.getpid(), "process_cpu duplicated process identity parsing"
    current = real(os.getpid())
    assert "error" not in result
    assert {"pid", "start_ticks", "ticks", "boot", "at", "hz"} <= result.keys()
    assert result["pid"] == current["pid"] and result["start_ticks"] == current["start_ticks"]
    assert result["boot"] == current["boot_id"]


def test_process_cpu_uses_witness_matches_for_a_saved_identity(monkeypatch):
    current = witness.proc_witness(os.getpid())
    expected = {"pid": current["pid"], "start_ticks": current["start_ticks"], "boot": current["boot_id"],
                "ticks": 1, "at": 1.0, "hz": os.sysconf("SC_CLK_TCK")}
    calls = []

    def reject(recorded, *, current_boot_id=None):
        calls.append(recorded)
        return False

    patch_witness(monkeypatch, "witness_matches", reject)
    result = engine.process_cpu(os.getpid(), expected)
    assert calls, "a saved CPU identity was not checked by proc_witness.witness_matches"
    assert calls[0]["pid"] == expected["pid"] and calls[0]["start_ticks"] == expected["start_ticks"]
    assert calls[0].get("boot_id") == expected["boot"]
    assert "error" in result


def test_process_cpu_does_not_accept_a_zombie_or_missing_shared_witness(monkeypatch):
    patch_witness(monkeypatch, "proc_witness", lambda pid, *, include_boot_id=True: None)
    assert "error" in engine.process_cpu(os.getpid())


def test_w2c_unit_membership_and_install_argv_remain_untouched():
    assert engine.UNITS == LOCKED_UNITS
    commands = engine.install_commands()
    expected = []
    for name in LOCKED_UNITS:
        expected.extend([
            ["sudo", "-n", "tee", f"/etc/systemd/system/{name}"],
            ["sudo", "-n", "chmod", "0644", f"/etc/systemd/system/{name}"],
        ])
    expected.extend([
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "oc-engine.service"],
        ["sudo", "-n", "systemctl", "enable", "--now", "oc-engine-check.timer"],
        ["sudo", "-n", "systemctl", "enable", "--now", "oc-engine-daily.timer"],
        ["sudo", "-n", "systemctl", "enable", "--now", "oc-desk-sweep.timer"],
    ])
    assert commands == expected


def test_unit_templates_still_resolve_stable_entries_from_a_bound_snapshot(tmp_path, monkeypatch):
    root = tmp_path / "runtime/opencode-companion" / ("a" * 40)
    manifest = manifest_at(root, "published")
    checkout = tmp_path / "canonical checkout"
    manifest["checkout"] = str(checkout)
    (root / ".published-source.json").write_text(json.dumps(manifest), encoding="utf-8")
    scripts = root / "scripts"
    scripts.mkdir()
    shutil.copytree(SCRIPTS / "systemd", scripts / "systemd")
    monkeypatch.setattr(engine, "__file__", str(scripts / "oc_engine.py"))
    monkeypatch.setattr(engine, "HERE", scripts)
    for name in LOCKED_UNITS:
        template = (SCRIPTS / "systemd" / name).read_text(encoding="utf-8")
        expected = (template.replace("@OC_SH@", str(checkout / "scripts/oc.sh"))
                    .replace("@REPO@", str(checkout)).replace("@USER@", "fixture user")
                    .replace("@HOME@", "/fixture/home"))
        assert engine.unit_text(name, user="fixture user", home="/fixture/home") == expected
