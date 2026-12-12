"""Immutable L7WER9 rev 6 section 9, P8: Python refusal and old-process SQL fence."""
from __future__ import annotations

import ast
import json
import sqlite3
import subprocess
import sys

import pytest

import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db


def test_act_intend_requires_typed_fields(db):
    valid = {"owner_module": "sb", "intent_kind": "wake", "target_key": "sb:test"}
    cases = [{k: v for k, v in valid.items() if k != missing} for missing in valid]
    cases += [{**valid, field: value} for field in valid for value in (None, "", " ", 4)]
    cases += [{**valid, "owner_module": "not_a_module"}]
    for n, kwargs in enumerate(cases):
        statements = []
        db.db.set_trace_callback(statements.append)
        with db.once(f"sb:invalid:{n}") as act:
            with pytest.raises(ValueError):
                act.intend({"kind": "wake"}, **kwargs)
        db.db.set_trace_callback(None)
        assert not any(s.lstrip().upper().startswith("BEGIN IMMEDIATE") for s in statements)
        assert not db.read("SELECT * FROM engine_once")


def test_act_intend_preserves_guard_once_cancelled(db):
    module = H.load("engine.store")
    cancelled = H.need(module, "OnceCancelled")
    with db.once("sb:cancelled") as act:
        with pytest.raises(cancelled):
            act.intend({"kind": "wake"}, owner_module="sb", intent_kind="wake",
                       target_key="sb:cancelled", guard=lambda snap: False)
    assert not db.read("SELECT * FROM engine_once")
    with db.once("sb:allowed") as act:
        act.intend({"kind": "wake"}, owner_module="sb", intent_kind="wake",
                   target_key="sb:allowed", guard=lambda snap: not snap.read("SELECT * FROM engine_once"))
    assert len(db.read("SELECT * FROM engine_once")) == 1


@pytest.mark.exclusive
def test_old_snapshot_3col_insert_rejected_by_trigger_and_orphan_recovered(db, tmp_path, monkeypatch):
    sql = H.one(db, "SELECT sql FROM sqlite_master WHERE name='engine_once_require_typed'")["sql"]
    assert "BEFORE INSERT" in sql.upper()
    # A genuinely separate connection/process has none of the new Python argument validation.
    script = tmp_path / "old_child.py"
    script.write_text(
        f"import sqlite3, sys, os, json\nsys.path.insert(0, {str(H.ROOT / 'scripts')!r})\n"
        "from proc_witness import proc_witness\n"
        "print(json.dumps(proc_witness(os.getpid())), flush=True)\n"
        "db = sqlite3.connect(sys.argv[1])\n"
        "try:\n"
        "    db.execute(\"INSERT INTO engine_once(key,intent,intent_at) VALUES (?,?,?)\", "
        "('sb:old-child', '{}', 1.0))\n"
        "    db.commit()\n"
        "except sqlite3.IntegrityError as error:\n"
        "    print(type(error).__name__, str(error))\n"
        "    sys.exit(23)\n"
        "open(sys.argv[2], 'w').write('An external effect ran.')\n", encoding="utf-8")
    effect = tmp_path / "effect"
    result = subprocess.run([sys.executable, str(script), str(db.path), str(effect)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 23, result.stdout + result.stderr
    assert "IntegrityError" in result.stdout and not effect.exists()
    dead = json.loads(result.stdout.splitlines()[0])
    from proc_witness import proc_witness
    assert proc_witness(dead["pid"]) is None
    assert not db.read("SELECT * FROM engine_once WHERE key='sb:old-child'")
    with db.once("sb:backfilled-parent") as act:
        act.intend({"kind": "route_return"}, owner_module="sb", intent_kind="route_return",
                   target_key="sb:backfilled-parent")
    with db.write("engine") as tx:
        tx.execute("UPDATE engine_once SET intent_at=?", (H.T - 1000,))
    from engine.keeper import Keeper
    from engine.switchboard import Switchboard, actions, return_actions
    import published_source
    actions.ensure(db)
    claim = {"pid": dead["pid"], "start": dead["start_ticks"], "boot_id": dead["boot_id"]}
    with db.write("sb") as tx:
        for number, key in enumerate(("sb:backfilled-parent", "sb:orphan"), 1):
            tx.execute("INSERT INTO sb_actions(kind,event,program,key,state,would,intended_at,evidence) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       ("route_return", number, H.P, key, "intended", 0, H.T - 1000,
                        json.dumps({"claim": claim})))
    # Exercise actual Switchboard.settle -> return_actions.settle -> spawn.
    # Its external executable is private; no live return action or model runs.
    launcher = tmp_path / "fresh-snapshot" / "scripts" / "oc.sh"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/bash\nprintf 'Fresh settling child: %s\\n' \"$*\"\n", encoding="utf-8")
    monkeypatch.setattr(return_actions, "LAUNCHER", str(launcher))
    monkeypatch.setattr(published_source, "stable_entry", lambda *a, **kw: launcher)
    children = []
    native_popen = subprocess.Popen

    def popen(argv, **kwargs):
        assert argv[0] == "bash" and str(argv[1]) == str(launcher), argv
        child = native_popen(argv, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(return_actions.subprocess, "Popen", popen)
    keeper = Keeper.__new__(Keeper)
    keeper.store = db
    keeper.switchboard = Switchboard(db)
    keeper.mail = H.NS(is_live=lambda: True)
    keeper.door = H.NS()
    keeper._settle(H.T)
    for child in children:
        assert child.wait(timeout=30) == 0
    assert len(children) == 2, "Both the retained once row and the row orphaned by a trigger abort must progress"
    rows = db.read("SELECT * FROM sb_actions ORDER BY id")
    assert all(json.loads(r["evidence"])["spawn"]["pid"] in {c.pid for c in children} for r in rows)
    assert not db.read("SELECT * FROM engine_once WHERE key='sb:orphan'")


def test_zero_production_act_intend_omits_typed_fields():
    missing = []
    sites = []
    for path in (H.ROOT / "scripts").rglob("*.py"):
        if path.name.startswith("test_") or "fixtures" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                continue
            if call.func.attr != "intend" or not isinstance(call.func.value, ast.Name):
                continue
            if call.func.value.id != "act":
                continue
            sites.append((path, call))
            keys = {kw.arg for kw in call.keywords}
            if not {"owner_module", "intent_kind", "target_key"} <= keys:
                missing.append(f"{path.relative_to(H.ROOT)}:{call.lineno}")
    assert sites, "The guard must actually see production Act.intend sites"
    assert not missing, "Untyped production Act.intend calls: " + ", ".join(missing)
