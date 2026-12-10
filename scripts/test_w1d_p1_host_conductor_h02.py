"""W1-D T, F1: host holder acquisition, H02 and the staged A4/N3 check.

Contract: T938KJ section 6 W1-D, ZHDPVE and QNZU3R Dispositions 2, 4, 5, 6, 8, 9.
The shared scene is also used by F2/F3. Only source transports are synthetic:
Store, Meta, Seats, Room, lifecycle rules and the default host resolver are real.
No test requires either retired definition to be deleted before P6.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from functools import wraps
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import threading
from types import SimpleNamespace

import pytest

import oc_meta
from claude_headless import observer_recovery
from engine.meta import Meta, index, rules
from engine.meta.feeds import (
    HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryJournal,
    MemoryOpenCode, MemoryRecords,
)
from engine.room import Room
from engine.seats import Seats
from engine.store import Store
from fixtures.w1_fixtures import T0, make_card1, make_meta_store


SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
P, S = "[ap:PROG01]", "[ap:SOCK01]"
IDS = {
    "claude": "cc-11111111-1111-4111-8111-111111111111",
    "opencode": "ses_w1dconductor0001",
    "antigravity": "agy-33333333-3333-4333-8333-333333333333",
}
WORKERS = {
    "claude": "cc-44444444-4444-4444-8444-444444444444",
    "opencode": "ses_w1dworker000002",
    "antigravity": "agy-66666666-6666-4666-8666-666666666666",
}
REAL_HOST_RESOLVER = observer_recovery.resolve_current_conductor


def native_session(sid, *, program=P, socket=None, parent=None, number=None, created=T0, phase="done"):
    """Existing OpenCode-shaped display metadata, never a second lifecycle evaluator."""
    backend = rules.backend_of(sid)
    metadata = {
        "program": program, "kind": "conductor" if number else "seat", "socket": socket,
        "parent_seat": parent, "stamp_v": 1, "row": "CONDUCTOR" if number else "IMPL.primary",
        "launcher": "oc_launch" if number else "oc_seat.quick",
    }
    if number:
        metadata["conductor_n"] = number
    provider = {"claude": "anthropic", "opencode": "openai", "antigravity": "antigravity"}[backend]
    model = {"claude": "claude-opus-5-5", "opencode": "gpt-6.1-sol", "antigravity": "gemini-4-neon"}[backend]
    return {
        "id": sid, "backend": backend, "title": f"{program}-007 · Fixture program" if number else "Fixture worker",
        "agent": "conductor" if number else "quick-neon-xhigh" if backend == "antigravity" else "quick-sol61-low",
        "model": {"providerID": provider, "id": model, "variant": "high"}, "metadata": metadata,
        "parentID": parent, "location": {"directory": "/fixture/repository"},
        "time": {"created": int(created * 1000), "updated": int((created + 1) * 1000)},
    }


class Scene:
    """One real read model, plus native metadata supplied at existing external edges."""

    def __init__(self, monkeypatch, *, root, backend="antigravity", phase="done", silent=(), extra=0,
                 sid=None, program=P, workers=True):
        self.patch, self.program = monkeypatch, program
        self.root = root
        self.root.mkdir()
        self.snapshots = []
        self.sid = sid or IDS[backend]
        self.calls = []
        self.cards, self.raw, self.native = {}, {}, []
        self.registry = [{"number": 7, "execution": {"backend": backend, "id": self.sid}, "state": "running"}]
        self.tenures = [{"program": program, "number": 7, "session": self.sid, "state": "running", "since": T0}]
        self.feeds = {
            "claude": MemoryClaude(), "opencode": MemoryOpenCode(),
            "journal": MemoryJournal(), "records": MemoryRecords(),
        }
        self.agy_host = MemoryAntigravity()
        self.feeds["antigravity"] = HostAntigravity(self.agy_host)
        self.add(self.sid, phase=phase, number=7)
        if workers:
            for n, (name, worker) in enumerate(WORKERS.items()):
                self.add(worker, parent=self.sid, socket=S, created=T0 + n + 1)
        for n in range(extra):
            self.add(f"ses_w1dpage{n:04d}", parent=self.sid, socket=S, created=T0 + n + 10)
        self.feeds["records"].roots[program] = {
            "id": "11111111-aaaa-4111-8111-111111111111",
            "name": f"{program} Fixture program #prog-root", "note": "",
            "registry": self.registry, "children": [],
        }
        self.feeds["records"].sockets[S] = {"name": f"{S} Fixture socket #prog-result", "note": ""}
        rows = [
            {"id": sid, "backend": rules.backend_of(sid), "program": program, "socket": card["identity"]["socket"],
             "parent": card["identity"]["parent"], "kind": "conductor" if sid == self.sid else "seat",
             "role": "CONDUCTOR" if sid == self.sid else "IMPL.primary", "title": self.raw[sid]["labels"]["title"],
             "created": self.raw[sid]["created"], "recency": self.raw[sid]["recency"],
             "facts": {**self.raw[sid], **next(s for s in self.native if s["id"] == sid), "card1": card}}
            for sid, card in self.cards.items()
        ]
        self.store = make_meta_store(
            sessions=rows, programs=[{"handle": program, "name": "Fixture program", "kind": "full",
                                    "registry": self.registry, "note": "", "status": "running"}],
            tenures=self.tenures, silent_feeds=silent,
        )
        self.seats = Seats(self.store)
        self.meta = Meta(self.store, self.seats, feeds=self.feeds, clock=lambda: T0 + 100)
        self.meta._w1d_scene = self
        for name in silent:
            port = self.feeds.get(name)
            if port is not None:
                for verb in ("session", "select", "page", "active", "card", "root", "registry"):
                    if hasattr(port, verb):
                        monkeypatch.setattr(port, verb, self.unavailable)
        self.room = Room.over(self.store, meta=self.meta, seats=self.seats, clock=self.meta.clock)
        monkeypatch.setattr(oc_meta, "open_meta", self.open_meta_snapshot)
        monkeypatch.setattr(observer_recovery, "resolve_current_conductor", REAL_HOST_RESOLVER)
        for name in ("holder", "program", "session", "sessions", "socket", "tenures", "turns"):
            original = getattr(Room, name)

            @wraps(original)
            def counted(room, *args, _name=name, _original=original, **kwargs):
                answer = _original(room, *args, **kwargs)
                if getattr(room.meta, "_w1d_scene", None) is self:
                    self.calls.append((_name, args, dict(kwargs), deepcopy(answer), threading.get_ident()))
                return answer

            monkeypatch.setattr(Room, name, counted)

    def open_meta_snapshot(self, **kwargs):
        """Give each owned opener a real reader it can close, without closing the supplied fixture Meta."""
        path = self.store.backup(self.root / f"reader-{len(self.snapshots)}.sqlite3")
        store = Store.reader(path)
        meta = Meta(store, Seats(store, roles=self.seats.roles), feeds=self.feeds, clock=self.meta.clock)
        meta._w1d_scene = self
        self.snapshots.append(meta)
        return meta

    @staticmethod
    def unavailable(*args, **kwargs):
        raise ConnectionError("The isolated source is unavailable.")

    def add(self, sid, *, phase="done", parent=None, socket=None, number=None, created=T0):
        native = native_session(sid, program=self.program, socket=socket, parent=parent,
                                number=number, created=created, phase=phase)
        labels = {**native["metadata"], "title": native["title"], "registry_n": number}
        backend = rules.backend_of(sid)
        owner = "gone" if phase == "closed" else "unknown" if phase == "unknown" else (
            "host" if backend == "claude" else "owned")
        card = make_card1(
            sid, phase="done" if phase == "closed" else phase, owner_gone=phase == "closed",
            program=self.program, socket=socket, parent=parent,
            lifetime_class="conductor" if number else "job", role="conductor" if number else "worker",
            labels=labels, updated_at=T0,
        )
        raw = {
            "id": sid, "execution_id": sid, "role": "conductor" if number else "worker",
            "program": self.program, "socket": socket, "parent": parent, "labels": labels,
            "title": native["title"], "created": created, "recency": created + 1, "owner": owner,
            "phase": "done" if phase == "closed" else phase, "state": "exited" if phase == "closed" else "ready",
            "agent": native["agent"], "model": native["model"]["id"],
            "requested_model": "claude-opus-5-5", "requested_effort": "high",
            "native_session_state": "running" if phase == "running" else "idle",
            "primary_turn_open": phase == "running", "generation": 1, "first_launched_at": created,
            "last_activity_at": created + 1, "durability": "verified", "occupied": False,
            "own_turn": "running" if phase == "running" else "idle",
            "fully_idle": phase in ("done", "closed"), "pending_inputs": [], "pending_message_uuids": [],
            "tasks": {"coverage": "complete", "items": []}, "wake_pending": False, "reasons": [],
            "background_level_known": True, "card1": card, "native_session_id": card.get("native_id"),
        }
        self.native.append(native)
        self.raw[sid], self.cards[sid] = raw, card
        if backend == "claude":
            self.feeds["claude"].put(raw)
            self.feeds["claude"].records[sid] = {"phase": raw["phase"]}
        elif backend == "antigravity":
            fields = {k: v for k, v in raw.items() if k not in ("id", "execution_id")}
            if number:
                fields["labels"] = {**labels, "standing_role": "conductor"}
            self.agy_host.put(sid, **fields)
        else:
            self.feeds["opencode"].write(native)
            self.feeds["opencode"].phases[sid] = ("gone" if phase == "gone" else raw["phase"], None)
            if phase == "running":
                self.feeds["opencode"].busy.add(sid)

    def require(self, *methods, scenario, fresh=None):
        calls = [c for c in self.calls if c[0] in methods]
        if fresh is not None:
            calls = [c for c in calls if c[2].get("fresh", False) is fresh
                     and (not fresh or c[2].get("index_only", False) is False)]
        assert calls, f"{scenario}: The reader did not acquire its canonical answer through real Room {methods}."
        return calls

    def reset(self):
        self.calls.clear()


@pytest.fixture
def scene(monkeypatch, tmp_path):
    """Share one real scene per test, with cleanup owned by this fixture."""
    made = []

    def create(**kwargs):
        result = Scene(monkeypatch, root=tmp_path / f"room-scene-{len(made)}", **kwargs)
        made.append(result)
        return result

    yield create
    for result in made:
        for meta in result.snapshots:
            meta.store.close()
        result.store.close()


def current_conductor_violations(source, relative):
    """Exact AST consumers, with only the two retained definitions' internal shim leg excepted."""
    tree = ast.parse(source)
    allowed_shim = relative == "scripts/oc_common.py"
    shims = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and node.name == "current_conductor"] if allowed_shim else []
    aliases, module_aliases, violations = set(), {}, []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                module_aliases[name.asname or name.name.split(".")[0]] = name.name
        elif isinstance(node, ast.ImportFrom):
            for name in node.names:
                if name.name != "current_conductor":
                    continue
                aliases.add(name.asname or name.name)
                exact = (allowed_shim and node.module == "engine.meta.rules" and node.level == 0
                         and len(node.names) == 1 and name.asname == "_meta_current_conductor")
                if not exact:
                    violations.append((node.lineno, "import", name.asname or name.name))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else None
            if name not in aliases | {"current_conductor"}:
                continue
            internal = (allowed_shim and isinstance(fn, ast.Name) and fn.id == "_meta_current_conductor"
                        and any(n.lineno <= node.lineno <= n.end_lineno for n in shims))
            if not internal:
                violations.append((node.lineno, "call", name))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            name = value.id if isinstance(value, ast.Name) else value.attr if isinstance(value, ast.Attribute) else None
            if name in aliases | {"current_conductor"}:
                violations.append((node.lineno, "re-export", name))
    return sorted(set(violations))


@pytest.mark.parametrize("source, expected", [
    ("from oc_common import current_conductor as old\n", True),
    ("from oc_common import current_conductor\n", True),
    ("import oc_common as common\ncommon.current_conductor('x')\n", True),
    ("from oc_common import current_conductor as old\nold('x')\n", True),
    ("import oc_common\nreader = oc_common.current_conductor\n", True),
    ("from claude_headless.observer_recovery import resolve_current_conductor\n"
     "resolve_current_conductor('x')\n", False),
    ("# current_conductor is prose\ntext = 'current_conductor'\n", False),
])
def test_d1_05_scanner_matches_identifiers_not_substrings(source, expected):
    """D1.05 preserved: the scanner itself bites and admits the required longer public name."""
    assert bool(current_conductor_violations(source, "scripts/example.py")) is expected


def test_d1_05_staged_scanner_exception_is_narrow_and_optional():
    """D1.05 preserved: only the retained shim's internal leg is excepted, before or after P6."""
    shim = ("from engine.meta.rules import current_conductor as _meta_current_conductor\n"
            "async def current_conductor(program, **kwargs):\n"
            "    return await _meta_current_conductor(program, **kwargs)\n")
    assert current_conductor_violations(shim, "scripts/oc_common.py") == []
    assert current_conductor_violations("", "scripts/oc_common.py") == []
    assert current_conductor_violations(
        shim + "async def outsider():\n    return await _meta_current_conductor('x')\n", "scripts/oc_common.py")


def test_d1_05_no_production_current_conductor_consumers():
    """D1.05 migration: scan the actual production tree; never exclude a whole shim file."""
    violations = []
    for root in (SCRIPTS, REPO / "transcription-pane"):
        for path in sorted(root.rglob("*.py")):
            if path.name.startswith("test_") or path.name.endswith("_test.py") or path.name == "conftest.py":
                continue
            if any(part in {".venv", "node_modules", "__pycache__", ".git"} for part in path.parts):
                continue
            relative = path.relative_to(REPO).as_posix()
            violations.extend((relative, *row) for row in current_conductor_violations(
                path.read_text(encoding="utf-8"), relative))
    assert not violations, f"D1.05: External current_conductor consumers remain: {violations}"


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("phase", ["starting", "running", "done", "closed"])
def test_d1_01_host_resolver_uses_fresh_real_room(scene, backend, phase):
    """D1.01 migration: retain each current holder while proving the new real acquisition path."""
    state = scene(backend=backend, phase=phase, workers=False)
    assert asyncio.run(observer_recovery.resolve_current_conductor(P)) == (state.sid, 7)
    calls = state.require("holder", scenario="D1.01", fresh=True)
    assert all(call[1][0] == f"program:{P}" for call in calls)
    assert all(call[4] != threading.get_ident() for call in calls)


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("case", ["unknown", "silent", "gone"])
def test_d1_02_host_unknown_is_not_no_holder_or_live(scene, backend, case):
    """D1.02 migration: preserve the old unknown exception and distinguish a proved ended holder."""
    state = scene(backend=backend, phase="unknown" if case == "unknown" else "gone" if case == "gone" else "done",
                  silent=(backend,) if case == "silent" else (), workers=False)
    if case == "gone":
        assert asyncio.run(observer_recovery.resolve_current_conductor(P)) is None
    else:
        with pytest.raises(rules.ConductorUnknown):
            asyncio.run(observer_recovery.resolve_current_conductor(P))
    state.require("holder", scenario="D1.02", fresh=True)


@pytest.mark.parametrize("backend", IDS)
def test_d1_03_notice_prepare_uses_the_real_default_room_route(scene, tmp_path, backend):
    """D1.03 migration: the real default resolver stages a current recipient, without sending."""
    from claude_headless.conductor_notice import ConductorNotices
    from claude_headless.store import Store as HostStore
    from test_claude_conductor_notice import finalize, own_wait, switch

    state = scene(backend=backend, workers=False)
    store = HostStore(tmp_path / "notice-host")
    try:
        switch(store, "fixture-switch", [own_wait(state.sid, program=P)])
        record = finalize(store, "fixture-switch")
        host = SimpleNamespace(store=store, state=lambda sid: dict(state.raw[sid]))
        notices = ConductorNotices(host, clock=lambda: T0)
        entry = asyncio.run(notices.prepare(record, P, record["conductor_notices"][P]))
        assert entry["recipient"]["session"] == state.sid and entry["recipient"]["number"] == 7
        assert entry["recipient"]["backend"] == backend
        assert entry["status"] == ("inapplicable" if backend == "antigravity" else "sending")
        if backend == "antigravity":
            assert entry.get("message_id") is None
        else:
            assert entry["message_id"] and entry["text"]
        assert store.get("observer_recoveries", "", "fixture-switch")["conductor_notices"][P] == entry
        state.require("holder", scenario="D1.03", fresh=True)
    finally:
        store.db.close()


def test_d1_04_default_host_resolver_is_cold_stdlib_and_off_thread(scene, tmp_path):
    """D1.04 preserved: no warmed SDK import or patched resolver hides the actual host constraint."""
    state = scene(backend="claude", workers=False)
    path = state.store.backup(tmp_path / "stdlib.db")
    payload = textwrap.dedent(r"""
        import asyncio, importlib.abc, json, sys, threading
        from pathlib import Path
        from types import SimpleNamespace
        sys.path.insert(0, sys.argv[1])
        class NoSDK(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname.split('.')[0] in {'fastmcp', 'mcp', 'yaml', 'httpx'}:
                    raise ImportError('The host interpreter has no third-party SDK.')
        sys.meta_path.insert(0, NoSDK())
        import oc_meta
        from engine.meta import Meta
        from engine.meta.feeds import MemoryClaude, MemoryOpenCode, MemoryRecords, MemoryJournal
        from engine.store import Store
        from claude_headless.observer_recovery import ObserverRecovery, resolve_current_conductor
        from claude_headless.conductor_notice import ConductorNotices
        from claude_headless.store import Store as HostStore
        sid, program = sys.argv[3:5]
        records = MemoryRecords()
        records.roots[program] = {'name': program + ' Fixture #prog', 'note': '',
            'registry': [{'number': 7, 'execution': {'backend': 'claude', 'id': sid}}], 'children': []}
        native = {'id': sid, 'role': 'conductor', 'program': program, 'owner': 'host',
                  'state': 'ready', 'labels': {'title': 'Fixture conductor'}, 'created': 1800000000,
                  'recency': 1800000001}
        main = threading.get_ident()
        threads = []
        opened = []
        feeds = {'claude': MemoryClaude([native]), 'opencode': MemoryOpenCode(),
                 'records': records, 'journal': MemoryJournal()}
        def open_meta(**kwargs):
            meta = Meta(Store.reader(sys.argv[2]), feeds=feeds, clock=lambda: 1800000100)
            opened.append(meta)
            original = meta.program
            def program_read(*args, **kwargs):
                threads.append(threading.get_ident())
                return original(*args, **kwargs)
            meta.program = program_read
            return meta
        oc_meta.open_meta = open_meta
        try:
            answer = asyncio.run(resolve_current_conductor(program))
            assert answer == (sid, 7), answer
            host_store = HostStore(Path(sys.argv[2]).parent / 'stdlib-notice')
            try:
                owner = ObserverRecovery(host_store)
                record = owner.stage('stdlib-notice', [])
                due = {'program': program, 'status': 'due', 'staged_at': 1800000000,
                       'next_attempt_at': 0, 'attempts': 0, 'recipient': None,
                       'message_id': None, 'text': None, 'problem': None}
                record['conductor_notices'] = {program: due}
                host_store.put('observer_recoveries', '', record, 'stdlib-notice')
                # The compose input needs the switch label; the stored publication
                # record remains the normal complete record built by its real owner.
                compose_record = {**record, 'transition': {'request': {'account': 'fixture'}}}
                host = SimpleNamespace(store=host_store, state=lambda given: {'role': 'conductor'})
                notices = ConductorNotices(host, clock=lambda: 1800000100)
                prepared = asyncio.run(notices.prepare(compose_record, program, due))
                assert prepared['status'] == 'sending'
                assert prepared['recipient']['session'] == sid
                assert prepared['message_id'] and prepared['text']
            finally:
                host_store.db.close()
            assert threads and all(t != main for t in threads), threads
            assert not any(n.split('.')[0] in {'fastmcp', 'mcp', 'yaml', 'httpx'} for n in sys.modules)
            print(json.dumps({'answer': answer, 'off_thread': True, 'stdlib_only': True}))
        finally:
            for meta in opened:
                meta.store.close()
    """)
    result = subprocess.run([sys.executable, "-I", "-S", "-c", payload, str(SCRIPTS), str(path), state.sid, P],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, f"D1.04: The real cold host resolver failed:\n{result.stdout}\n{result.stderr}"
    assert json.loads(result.stdout.strip().splitlines()[-1])["stdlib_only"] is True


def test_d1_06_meta_holds_reads_the_declared_role_without_control_imports(tmp_path, monkeypatch):
    """D1.06 migration: a valid extra role is visible through real Seats and real Meta."""
    import test_engine_guards as guards
    from engine.seats.roles import load

    assert guards.meta_imports_control(guards.ENGINE) == []
    path = tmp_path / "standing_roles.toml"
    path.write_text((REPO / "config/standing_roles.toml").read_text(encoding="utf-8")
                    + '\n[role.readercheck]\nadopt = "manager-sessions"\n', encoding="utf-8")
    monkeypatch.setenv("OC_STANDING_ROLES", str(path))
    sid = IDS["opencode"]
    store = make_meta_store(seats_tenures=[{"role": "readercheck", "session": sid}])
    try:
        seats = Seats(store, roles=load(path))
        assert seats.holder("readercheck").session == sid
        meta = Meta(store, seats, feeds={})
        assert meta._holds().get(sid) == "readercheck", "D1.06: Meta still iterates its fixed four-role tuple."
    finally:
        store.close()


@pytest.mark.parametrize("backend", IDS)
def test_d1_07_seat_conductor_lookup_uses_room(scene, backend):
    """D1.07 migration: the public seat lookup retains its tuple on every backend."""
    import oc_seat
    state = scene(backend=backend, workers=False)
    assert oc_seat.conductor_of(P) == (state.sid, 7)
    state.require("holder", scenario="D1.07", fresh=True)


@pytest.mark.parametrize("returned", [False, True], ids=["manual-fork", "return-fork"])
def test_d1_07_native_fork_currency_check_uses_room_before_effects(scene, monkeypatch, returned):
    """D1.07 migration: exercise the real currency check, stopping after it but before any fork."""
    import oc_manager_fork as forks
    import oc_seat
    state = scene(backend="opencode", workers=False)
    native = deepcopy(state.native[0])
    monkeypatch.setattr(forks, "oc_get", lambda *args, **kwargs: deepcopy(native))

    class AfterCurrency(Exception):
        pass

    def stop(*args, **kwargs):
        raise AfterCurrency

    if returned:
        monkeypatch.setattr(forks, "context_reading", stop)
        record = {"program": P, "base": {"id": state.sid, "number": 7, "message": "msg_boundary"},
                  "action": "fixture-action", "packet": "Fixture packet."}
        with pytest.raises(AfterCurrency):
            forks.start_conductor_return(record=record, seat=oc_seat)
    else:
        monkeypatch.setattr(forks, "call_proof", stop)
        with pytest.raises(AfterCurrency):
            forks.start_conductor(returns=["[ap:RET001]"], note=None,
                                  environ={"OPENCODE_SESSION_ID": state.sid}, seat=oc_seat)
    state.require("holder", scenario="D1.07", fresh=True)


def test_d1_08_meta_compare_retains_old_control_and_reads_new_room_holder(scene):
    """D1.08 migration: the old and new readings remain comparable without the retired shim."""
    state = scene(backend="antigravity", workers=False)
    result = oc_meta.compare(state.meta, "conductor", P)
    assert result["equal"] is True
    assert tuple(result["old"]) == (state.sid, 7)
    assert tuple(result["meta"]) == (state.sid, 7)
    state.require("holder", scenario="D1.08", fresh=True)
