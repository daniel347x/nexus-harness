"""Fast, offline release smoke checks for migrated readers and direct-path imports.

Use the real Store, migration entry points, Room, fence and launcher. Only external
Workflowy and runtime inventory ports are synthetic. Every database and child home
belongs to tmp_path; this suite never activates services or launches a model.

Python -I removes the script directory from sys.path. Check that required mode AND
ordinary direct-path execution: only the latter reproduces sibling queue.py shadowing.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

from conductor_fence import (
    ConductorHoldUnknown, conductor_wait_superseded, require_conductor_hold,
)
from engine.meta import _lifecycle, index
from engine.prog import ProgRecords
from engine.prog.bookkeeping import Bookkeeping
from engine.prog.bookkeeping_migrate import migrate_bookkeeping
from engine.prog.migrate import apply_migration
from engine.room import Room
from engine.seats import load, tenures
from engine.store import Store
from fixtures.w1_fixtures import make_card1, plant_heartbeat


SCRIPTS = Path(__file__).resolve().parent
ENGINE = SCRIPTS / "engine"
P = "[ap:SMOKE1]"
SCOPE = f"program:{P}"
OLD = "ses_smoke_predecessor"
HOLDER = "ses_smoke_holder"
SUCCESSOR = "ses_smoke_successor"
AUTHORITY = "[ap:SMKAUT]"
STATE = "[ap:SMKSTA]"
HISTORY = "[ap:SMKHIS]"


class OfflineWorkflowy:
    """A small external port; unexpected reads and mutations fail rather than go live."""

    def __init__(self):
        self.notes = {
            P: ("```yaml\nprogram_interface:\n  schema_version: 1\n"
                f"  state: '{STATE}'\n  seed:\n    kind: job\n  sessions: []\n```\n"),
            STATE: ("```yaml\nconductor_state:\n  schema_version: 1\n  version: 3\n"
                    "  next_step: Verify the migrated command paths.\n  next_reads: []\n```\n"),
        }
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        return f"{handle} Post-migration smoke", self.notes[handle]

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if (family, verb) == ("node", "scry"):
            assert params["root_handle"] == P
            return json.dumps({
                "success": True, "root": {"id": "smoke-root", "ap_id": P},
                "children": [{"id": "smoke-state", "ap_id": STATE, "parent_id": "smoke-root",
                              "name": f"{STATE} ConductorState · Smoke"}],
            })
        if (family, verb) == ("anchor", "dock.create"):
            assert params["parent_handle"] == P
            return json.dumps({"success": True, "ap_id": HISTORY})
        if (family, verb) == ("node", "pin"):
            assert params["handles"] == [HISTORY]
            return json.dumps({"success": True})
        raise AssertionError(f"Unexpected external call: {family}.{verb} {params}")


def _seed_legacy_row(store, tx, table, values):
    """Insert one pre-W4-E v9 row using only columns present on that legacy table before index.ensure upgrades it."""
    cols = [r["name"] for r in store.read(f"PRAGMA table_info({table})")]
    present = [c for c in cols if c in values]
    sql = f"INSERT INTO {table}({','.join(present)}) VALUES ({','.join('?' * len(present))})"
    tx.execute(sql, tuple(json.dumps(values[c]) if isinstance(values[c], (dict, list, tuple)) else values[c]
                          for c in present))


def _seed_session(store, sid, now):
    card = make_card1(sid, phase="done", lifetime_class="conductor", program=P,
                      role="conductor", labels={"kind": "conductor"}, updated_at=now)
    row = _lifecycle({
        "id": sid, "backend": "opencode", "program": P, "kind": "conductor",
        "role": "conductor", "place": "CONDUCTOR", "created": now, "recency": now,
        "updated_at": now, "busy": 0, "tracked": 1, "archived": 0, "facts": {"card1": card},
    }, now=now)
    with store.write("meta") as tx:
        _seed_legacy_row(store, tx, "meta_sessions", row)


@pytest.fixture
def migrated(tmp_path, monkeypatch):
    """Seed an older real store, then apply production DDL and both program cutovers."""
    assert not str(tmp_path).startswith("/mnt/"), "SQLite must use the runner's ext4 tmp_path"
    path = tmp_path / "engine" / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(path.parent))
    now = time.time()
    wf = OfflineWorkflowy()
    roles = load()
    with Store.open(path) as store:
        # W4-A authority plus the pre-W4-E index. This must be an upgrade, not
        # merely an empty Store.open followed by seeding the latest schema.
        store.schema(index.SCHEMA_NAME, index.SCHEMA[:9])
        tenures.ensure(store)
        ProgRecords.ensure(store)
        Bookkeeping.ensure(store)
        assert not store.table_exists("meta_program_summaries")
        assert not ProgRecords.is_migrated(store)
        assert not Bookkeeping.is_migrated(store)
        with store.write("meta") as tx:
            _seed_legacy_row(store, tx, "meta_programs", {
                "handle": P, "core": "SMOKE1", "name": "Post-migration smoke",
                "kind": "full", "status": "running", "registry": "[]", "records": "{}",
                "read_at": now, "updated_at": now, "version": 1,
            })
            for backend in ("claude", "opencode", "antigravity", "workflowy",
                            "history", "opencode.history"):
                index.set_cursor(tx, backend, "0", now=now)
        for sid in (OLD, HOLDER, SUCCESSOR):
            _seed_session(store, sid, now)
        for number, sid in enumerate((OLD, HOLDER), 1):
            tenures.bind(store, roles, scope=SCOPE, role="conductor", to=sid,
                         expect=number - 1, authority=AUTHORITY, briefs=["[ap:SMKBRF]"],
                         model="openai/gpt-6.1-sol", variant="high", entry_action="resume",
                         now=now)
        plant_heartbeat(store, at=now)
        assert tenures.holder(store, roles, "conductor", scope=SCOPE).session == HOLDER
        assert store.read("SELECT state FROM meta_sessions WHERE id=?", (HOLDER,))[0][0] == "open"

        # The real schema migration and non-vacuous legacy card/state importers.
        index.ensure(store)
        tenures.ensure(store)
        marks = tmp_path / "marks"
        cards = marks / "program-cards"
        cards.mkdir(parents=True)
        (cards / "SMOKE1.json").write_text(
            json.dumps({"resumed_at": now - 10, "resumed_how": "accepted"}),
            encoding="utf-8")
        settings = SimpleNamespace(
            app_marks_dir=marks,
            mark_path=lambda kind: {"cards": cards, "seals": marks / "program-seals.jsonl"}[kind],
        )
        records_result = apply_migration(store, settings, now=now)
        assert records_result["ok"], records_result
        room = Room.over(store)
        result = asyncio.run(migrate_bookkeeping(
            store, wf=wf, room=room, programs=[P], base_dir=tmp_path / "bookkeeping", now=now))
        assert result["ok"] and result["programs"] == 1 and not result["already_migrated"], result
        assert store.table_exists("meta_program_summaries")
        assert ProgRecords.is_migrated(store) and Bookkeeping.is_migrated(store)
        assert store.read("SELECT 1 FROM prog_records WHERE program=? AND kind='resume'", (P,))
        assert store.read("SELECT version FROM engine_schema WHERE name=?",
                          (index.SCHEMA_NAME,))[0][0] == len(index.SCHEMA)
        yield SimpleNamespace(store=store, path=path, roles=roles, wf=wf, now=now)


def _assert_answer(answer):
    assert answer["ok"] is True and answer["error"] is None, answer
    assert answer["coverage"]["store"] == "ok", answer
    return answer


def test_post_migration_real_readers_and_conductor_fence(migrated, capsys):
    """A holder can act; a real retired predecessor gets the canonical exit 5."""
    with Store.reader(migrated.path) as reader:
        room = Room.over(reader)
        held = _assert_answer(room.holds(SCOPE, session=HOLDER, index_only=True))
        retired = _assert_answer(room.holds(SCOPE, session=OLD, index_only=True))
        assert held["data"]["ok"] is True
        assert retired["data"]["ok"] is False
        assert retired["data"]["holder_session"] == HOLDER
        program = _assert_answer(room.program(P, index_only=True))
        assert program["data"]["conductor_history_dock"] == HISTORY
        page = _assert_answer(room.tenures(SCOPE, limit=1, index_only=True))
        assert page["items"][0]["session"] == HOLDER and page["has_more"]
        tail = _assert_answer(room.tenures(SCOPE, limit=1, cursor=page["next_cursor"], index_only=True))
        assert tail["items"][0]["session"] == OLD and not tail["has_more"]
    # Do not substitute Room.open or the fence: these open the isolated file themselves.
    assert require_conductor_hold(P, session=HOLDER) is None
    with pytest.raises(SystemExit) as exit_info:
        require_conductor_hold(P, session=OLD)
    assert exit_info.value.code == 5
    assert "You are retired:" in capsys.readouterr().err
    assert conductor_wait_superseded(P, HOLDER)() is False
    assert conductor_wait_superseded(P, OLD)() is True


def test_post_migration_self_resume_cli_and_cas_handoff(migrated, monkeypatch, capsys):
    """Exercise the real CLI parser/dry run, then commit and challenge the real CAS."""
    import oc_launch

    monkeypatch.setenv("OPENCODE_SESSION_ID", HOLDER)
    monkeypatch.setenv("OC_PROGRAM", P)
    monkeypatch.setattr(oc_launch, "Workflowy", lambda: migrated.wf)
    monkeypatch.setattr(oc_launch, "oc_sessions", lambda: [{
        "id": HOLDER, "title": f"{P}-002 · Smoke", "agent": "conductor",
        "metadata": {"kind": "conductor", "program": P, "conductor_n": 2},
    }])
    monkeypatch.setattr(oc_launch, "oc_status", lambda: (True, {HOLDER: "busy"}))
    monkeypatch.setattr(oc_launch, "claude_records", lambda *a, **k: (None, {}, None))

    def no_runtime_write(*args, **kwargs):
        raise AssertionError("A dry run must not create, modify or prompt a runtime session")

    for name in ("oc_create_session", "oc_prompt", "oc_update_session", "oc_request"):
        monkeypatch.setattr(oc_launch, name, no_runtime_write)
    before = "\n".join(migrated.store.db.iterdump())
    calls_before = list(migrated.wf.calls)
    with pytest.raises(SystemExit) as exit_info:
        oc_launch.main([P, "--self-resume", "--dry-run", "--target", "0.7"])
    assert exit_info.value.code == 0
    output = capsys.readouterr()
    assert "DRY RUN · LAUNCH" in output.out and "new row -003" in output.out
    assert f"SELF-RESUME: predecessor row -002 ({HOLDER})" in output.out
    assert "openai/gpt-6.1-sol#high" in output.out
    assert "Cannot verify Conductor hold" not in output.err
    assert migrated.wf.calls == calls_before
    assert "\n".join(migrated.store.db.iterdump()) == before

    successor = tenures.bind(
        migrated.store, migrated.roles, scope=SCOPE, role="conductor", to=SUCCESSOR,
        expect=2, expect_session=HOLDER, authority=AUTHORITY, entry_action="resume",
        model="openai/gpt-6.1-sol", variant="high", now=migrated.now + 1)
    assert successor.number == 3 and successor.successor_of == 2 and successor.state == "open"
    predecessor = tenures.get(migrated.store, SCOPE, "conductor", 2)
    assert predecessor.state == "ended" and predecessor.ending == "handed_over"
    committed = "\n".join(migrated.store.db.iterdump())
    with pytest.raises(tenures.TenureConflict):
        tenures.bind(migrated.store, migrated.roles, scope=SCOPE, role="conductor", to=OLD,
                     expect=2, expect_session=HOLDER, now=migrated.now + 2)
    assert "\n".join(migrated.store.db.iterdump()) == committed
    assert require_conductor_hold(P, session=SUCCESSOR) is None
    with pytest.raises(SystemExit) as retired:
        require_conductor_hold(P, session=HOLDER)
    assert retired.value.code == 5


@pytest.mark.parametrize("damage", ["missing_store", "missing_tenures"])
def test_unmigrated_store_refuses_known_conductor(tmp_path, monkeypatch, damage, capsys):
    """Removing migration protection must produce UNKNOWN, not an empty successful hold."""
    path = tmp_path / "unmigrated" / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(path.parent))
    if damage == "missing_tenures":
        with Store.open(path) as store:
            index.ensure(store)
            assert not store.table_exists("seats_tenures")
    known_caller = {"role": "conductor", "program": P, "session": HOLDER}
    with pytest.raises(ConductorHoldUnknown):
        conductor_wait_superseded(P, HOLDER)()
    with pytest.raises(SystemExit) as refused:
        require_conductor_hold(P, session=HOLDER, caller=known_caller)
    assert refused.value.code == 5
    assert "Cannot verify Conductor hold" in capsys.readouterr().err
    if damage == "missing_store":
        assert not path.exists(), "A read must not create or migrate an absent store"
    else:
        with Store.reader(path) as store:
            assert not store.table_exists("seats_tenures"), "A refused read must not admit the schema"


def _direct_entrypoints(root):
    """Discover Python shebangs and executable __main__ guards, without importing modules."""
    found = []
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        first = source.splitlines()[0] if source else ""
        tree = ast.parse(source, filename=str(path))
        guarded = any(
            isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
            and len(node.test.comparators) == 1
            and {ast.dump(node.test.left), ast.dump(node.test.comparators[0])}
            == {ast.dump(ast.Name(id="__name__", ctx=ast.Load())),
                ast.dump(ast.Constant(value="__main__"))}
            for node in ast.walk(tree)
        )
        if (first.startswith("#!") and "python" in first.lower()) or guarded:
            found.append(path.resolve())
    return found


def _help_result(path, tmp_path, *, isolated):
    """A clean direct-by-path subprocess with no inherited scripts, imports or live home."""
    python = shutil.which("python3")
    assert python, "The direct-path guard requires python3"
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {
        "PATH": os.defpath, "HOME": str(home), "LANG": "C.UTF-8",
        "XDG_STATE_HOME": str(home / "state"), "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_CACHE_HOME": str(home / "cache"), "OC_ENGINE_DIR": str(home / "engine"),
        "OC_ENGINE_SENDS": "off", "OC_CLAUDE_HOST_SOCKET": str(home / "no-host.sock"),
    }
    return subprocess.run(
        [python, *(["-I"] if isolated else []), str(path.resolve()), "--help"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15,
    )


def _assert_help_ok(result):
    output = result.stdout + result.stderr
    assert result.returncode == 0, (
        f"Direct-path --help failed: {result.args!r}\nexit {result.returncode}\n{output}")
    assert "ImportError" not in output and "AttributeError" not in output, output


ENTRYPOINTS = _direct_entrypoints(ENGINE)


def test_direct_entrypoint_discovery_is_nonempty_and_covers_both_forms(tmp_path):
    assert ENTRYPOINTS, "The engine entrypoint discovery must not pass vacuously"
    for name, source in {
        "shebang.py": "#!/usr/bin/env python3\n",
        "guard.py": "if __name__ == '__main__':\n    pass\n",
        "reverse.py": 'if "__main__" == __name__:\n    pass\n',
        "module.py": '"""if __name__ == "__main__": is only documentation."""\n',
    }.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    assert {p.name for p in _direct_entrypoints(tmp_path)} == {
        "shebang.py", "guard.py", "reverse.py"}


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS, ids=lambda p: p.relative_to(ENGINE).as_posix())
@pytest.mark.parametrize("isolated", [True, False], ids=["isolated", "ordinary"])
def test_engine_direct_entrypoint_help(entrypoint, isolated, tmp_path):
    _assert_help_ok(_help_result(entrypoint, tmp_path, isolated=isolated))


def test_shadowing_guard_catches_planted_queue_and_accepts_corrected_path(tmp_path):
    """Prove -I alone misses the old outage; the ordinary direct-path check must bite."""
    script = tmp_path / "entry.py"
    body = (
        "from concurrent.futures import ThreadPoolExecutor\n"
        "ThreadPoolExecutor(max_workers=1)\n"
        "import argparse\nargparse.ArgumentParser().parse_args()\n"
    )
    (tmp_path / "queue.py").write_text("# A planted sibling shadows the standard library.\n",
                                       encoding="utf-8")
    script.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    _assert_help_ok(_help_result(script, tmp_path, isolated=True))
    broken = _help_result(script, tmp_path, isolated=False)
    assert broken.returncode != 0 and "AttributeError" in broken.stderr
    assert "queue" in broken.stderr
    with pytest.raises(AssertionError, match="Direct-path --help failed"):
        _assert_help_ok(broken)
    # The actual wrapper's remedy: remove its sibling directory, not an allowlist
    # of module names that would miss the next stdlib collision.
    script.write_text(
        "#!/usr/bin/env python3\nimport os, sys\n"
        "here = os.path.dirname(os.path.abspath(__file__))\n"
        "sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.getcwd()) != here]\n"
        + body, encoding="utf-8")
    for isolated in (True, False):
        _assert_help_ok(_help_result(script, tmp_path, isolated=isolated))
