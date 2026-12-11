"""W1-E acceptance T, P1: real owner reads, unchanged cards, and canonical unit keys.

Contract: MasterSpec T938KJ section 6 W1-E, Q9GZBU Dispositions 1, 3, 6, and 7.
The shared fixture observes real Room methods; it never substitutes their answers.
"""
import scratch_settings  # noqa: F401 -- isolate the Library before App imports

from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
import http.client
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "transcription-pane")]

from engine.meta import Meta, index
from engine.room import Room
from engine.store import FILE_NAME, Store
from fixtures.w1_fixtures import T0, make_card1, make_meta_store
import oc_history_settings
import oc_seal_ledger
import pane_program_cards
from program_cards import ProgramCards
from oc_pins import SessionPins
from universe import UniverseEvidence, session_key, unit_keys
import test_engine_guards as guards
from test_app_cpu_hotspots import _put_meta_program, _write_card
from test_universe import row as universe_row

BASE = "5803964d6578d1b384440e1b3033115ccf54c01b"
PROGRAM = "[ap:PROG01]"
SOCKET = "[ap:SOCK01]"


def execution(backend, number):
    """Use IDs accepted by the existing native adapters, not bare UUIDs."""
    if backend == "opencode":
        return f"ses_w1e{number:012d}"
    return ("cc-" if backend == "claude" else "agy-") + str(uuid.UUID(int=number + 1))


class RoomRig:
    """One isolated file store and reusable App boundaries for both acceptance files."""

    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.root = tmp_path
        self.now = T0
        self.engine_dir = tmp_path / "engine"
        self.path = self.engine_dir / FILE_NAME
        monkeypatch.setenv("OC_ENGINE_DIR", str(self.engine_dir))
        settings = replace(
            oc_history_settings.load(),
            library_dir=str(tmp_path / "library"),
            lock_dir=str(tmp_path / "locks"),
            archive_path=str(tmp_path / "history-copy.db"),
        )
        monkeypatch.setattr(oc_history_settings, "load", lambda *a, **kw: settings)
        self.settings = settings
        seed = make_meta_store(now=T0)
        try:
            seed.backup(self.path)
        finally:
            seed.close()
        self.writer = Store.open(self.path)
        self.calls = defaultdict(list)
        self.meta_reads = []
        self.readers, self.caches, self.builders, self.facades, self.servers = [], [], [], [], []
        self.pins = SessionPins(settings.mark_path("stars"), settings.mark_lock("stars"), clock=lambda: self.now)
        self.evidence = UniverseEvidence(settings=settings, pins=self.pins, ledger=lambda: {})
        self.cards = ProgramCards(settings.mark_path("cards"), settings.mark_lock("cards"))

        real_open = Room.open.__func__

        def opened(cls, path=None):
            answer = real_open(cls, path)
            # Keep cold misses offline too. The only record enrichment is the isolated seal ledger.
            records = SimpleNamespace(
                seal=lambda handle: oc_seal_ledger.latest().get(handle.removeprefix("[ap:").removesuffix("]")),
                socket=lambda handle: None,
                program=lambda handle: None,
            )
            answer.meta = Meta(answer.store, feeds={"records": records}, clock=lambda: self.now)
            answer.clock = lambda: self.now
            self.readers.append(answer.store)
            return answer

        monkeypatch.setattr(Room, "open", classmethod(opened))
        for name in ("program", "programs", "sessions", "session", "socket", "tenures", "changes", "turns"):
            original = getattr(Room, name)

            def observed(room, *args, _name=name, _original=original, **kwargs):
                answer = _original(room, *args, **kwargs)
                self.calls[_name].append((args, dict(kwargs), deepcopy(answer)))
                return answer

            monkeypatch.setattr(Room, name, observed)
        original_program = Meta.program

        def program_read(meta, *args, **kwargs):
            self.meta_reads.append((args, dict(kwargs)))
            return original_program(meta, *args, **kwargs)

        monkeypatch.setattr(Meta, "program", program_read)
        monkeypatch.setattr(pane_program_cards, "_engine_pause_cache", self.pause_cache())

    def clear_calls(self):
        self.calls.clear()
        self.meta_reads.clear()

    def room(self):
        return Room.open(self.path)

    def pause_cache(self):
        cache = pane_program_cards._EnginePauseCache()
        self.caches.append(cache)
        return cache

    def program(self, core="PROG01", *, paused=False, version=1, name=None, kind=None):
        _put_meta_program(self.writer, core, paused=paused, version=version, now=self.now)
        if name is not None or kind is not None:
            handle = f"[ap:{core}]"
            row = index.program(self.writer, handle)
            if name is not None:
                row["name"] = name
            if kind is not None:
                row["kind"] = kind
            with self.writer.write("meta") as tx:
                index.put_program(tx, row)

    def session(self, sid, *, program=PROGRAM, socket=None, parent=None, kind="worker", role="worker",
                phase="done", created=None, title=None, card=True, owner_gone=False, **fields):
        created = self.now - 60 if created is None else created
        lifetime = ("manager" if role == "Manager" else "conductor" if kind == "conductor"
                    else "standing" if kind == "standing" else "job")
        labels = {"kind": kind, "title": title or sid, "program": program}
        c1 = make_card1(
            sid, phase=phase, lifetime_class=lifetime, program=program, socket=socket, parent=parent,
            role=role, labels=labels, owner_gone=owner_gone, updated_at=self.now,
        )
        row = {
            "id": sid, "kind": kind, "role": role, "program": program, "socket": socket, "parent": parent,
            "title": title or sid, "created": created, "recency": created,
            "facts": {"card1": c1, "labels": c1["labels"], "metadata": c1["labels"]} if card else {},
            **fields,
        }
        seed = make_meta_store(sessions=[row], now=self.now)
        try:
            row = index.session(seed, sid)
        finally:
            seed.close()
        with self.writer.write("meta") as tx:
            index.put_sessions(tx, [row])
        return c1

    def leg(self, socket=SOCKET, *, program=PROGRAM, dispatched=None, status="done"):
        with self.writer.write("meta") as tx:
            index.put_leg(tx, {
                "socket": socket, "program": program, "line": "Line 1", "leg": 1, "status": status,
                "dispatched_at": self.now if dispatched is None else dispatched, "read_at": self.now,
                "noted": "Fixture result",
            })

    def event(self, sid=None, *, kind="seat.started", program=PROGRAM):
        return self.writer.event("meta", kind, at=self.now, program=program, session=sid)

    def remove_session(self, sid):
        with self.writer.write("meta") as tx:
            tx.execute("DELETE FROM meta_sessions WHERE id=?", (sid,))

    def replace_store(self, sid):
        """Replace the complete isolated SQLite cohort, leaving old readers to detect its new identity."""
        self.writer.close()
        self.writer = None
        incoming = self.root / "incoming-engine"
        replacement = make_meta_store(
            sessions=[make_card1(sid, role="worker", program=PROGRAM)],
            programs=[{"handle": PROGRAM, "name": "Replacement program", "kind": "quick"}],
            now=self.now,
        )
        try:
            replacement.backup(incoming / FILE_NAME)
        finally:
            replacement.close()
        self.engine_dir.rename(self.root / "retired-engine")
        incoming.rename(self.engine_dir)
        self.writer = Store.open(self.path)

    def facade(self, claude_rows=(), neon_rows=()):
        from claude_live import ClaudeFacade
        from claude_reader import ClaudeReader
        from test_card_map import CardFixtureHost

        host = CardFixtureHost(claude_rows, neon_rows=neon_rows)
        facade = ClaudeFacade(
            ClaudeReader([]), host, command_client=host, universe_state=self.evidence,
            clock=lambda: self.now,
        )
        facade.claude_list.autostart = False
        self.facades.append(facade)
        return facade, host

    def builder(self, *, with_pauses=True):
        owner = SimpleNamespace(meta_db_path=self.path)
        import program_cards

        owner.pause_reader = program_cards.pauses
        builder = pane_program_cards.SnapshotBuilder(
            self.cards, self.pins, self.evidence,
            pauses=(lambda cores: pane_program_cards.pauses(owner, self.cards, self.pins, self.evidence))
            if with_pauses else None,
            seals=lambda: {"sealed": {}, "reopened": [], "queue": None, "scan_as_of": None},
            interval=3600,
        ).start()
        self.builders.append(builder)
        builder.refresh(wait=True)
        return builder

    def http(self, reader):
        import server

        httpd = server.PaneHTTPServer(("127.0.0.1", 0), server.Handler)
        httpd.daemon_threads = True
        httpd.claude_reader = reader
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.servers.append((httpd, thread))
        return httpd

    @staticmethod
    def get(httpd, route):
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
        try:
            connection.request("GET", route)
            reply = connection.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            connection.close()

    def close(self):
        for httpd, thread in self.servers:
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)
        for builder in self.builders:
            builder.close()
        for facade in self.facades:
            facade.claude_list.close()
        for cache in self.caches:
            cache._close_conn()
        for store in self.readers:
            store.close()
        if self.writer is not None:
            self.writer.close()


@pytest.fixture
def room_app(tmp_path, monkeypatch):
    rig = RoomRig(tmp_path, monkeypatch)
    try:
        yield rig
    finally:
        rig.close()


def test_G01_real_guard7_has_no_table_name_in_the_complete_cards_file_or_checkout():
    """The real scanner includes comments and docstrings, with its original sole self exemption."""
    path = ROOT / "transcription-pane" / "pane_program_cards.py"
    text = path.read_text(encoding="utf-8")
    forbidden = [table for table in guards.META_TABLES if table in text]
    violations = guards.meta_tables_outside(
        ROOT, ROOT / "scripts" / "engine", besides=(Path(guards.__file__).resolve(),)
    )
    assert (forbidden, violations) == ([], []), (
        "G01: the complete cards file or real checkout scan still names Program Core tables"
    )


def test_G01_cards_file_uses_the_store_reader_instead_of_opening_sqlite():
    offenders = guards.store_file_openers(
        ROOT, ROOT / "scripts" / "engine", besides=(Path(guards.__file__).resolve(),)
    )
    assert not [entry for entry in offenders if entry.startswith("transcription-pane/pane_program_cards.py ")], (
        "G01: the cards reader still opens the engine store outside Store.reader"
    )


def test_C01_in_force_pause_is_frozen_and_other_unreadable_or_ended_pauses_are_omitted(room_app):
    rig = room_app
    rig.program(paused=True)
    rig.program("PROG02", paused=True)
    rig.program("PROG03", paused=True)
    bad = index.program(rig.writer, "[ap:PROG02]")
    ended = index.program(rig.writer, "[ap:PROG03]")
    bad["records"]["pause"] = {"problem": "Fixture pause record is unreadable"}
    ended["records"]["pause"]["unpaused_at"] = "2026-12-07T00:00:00Z"
    with rig.writer.write("meta") as tx:
        index.put_program(tx, bad)
        index.put_program(tx, ended)
    _, found = rig.pause_cache().all_paused(rig.path, None)
    assert set(found) == {"PROG01"}
    assert found["PROG01"]["in_force"] is True
    assert found["PROG01"]["by"] == "Dan"
    assert found["PROG01"]["why"] == "hold"
    with pytest.raises(TypeError):
        found["PROG01"]["why"] = "An accidental mutation"


def test_C02_pause_output_change_moves_the_publication_token(room_app):
    rig = room_app
    rig.program(paused=True)
    cache = rig.pause_cache()
    before, first = cache.all_paused(rig.path, None)
    row = index.program(rig.writer, PROGRAM)
    row["version"] += 1
    row["records"]["pause"]["why"] = "A changed pause reason"
    with rig.writer.write("meta") as tx:
        index.put_program(tx, row)
    after, current = cache.all_paused(rig.path, None)
    assert after > before and current != first
    assert current["PROG01"]["why"] == "A changed pause reason"


def test_C03_new_recorded_leg_work_ends_the_pause_and_moves_the_token(room_app):
    rig = room_app
    rig.program(paused=True)
    cache = rig.pause_cache()
    before, _ = cache.all_paused(rig.path, None)
    rig.leg(dispatched=T0)
    after, current = cache.all_paused(rig.path, None)
    assert after > before and dict(current) == {}


def test_C04_new_stamped_program_work_session_ends_the_pause(room_app):
    rig = room_app
    rig.program(paused=True)
    cache = rig.pause_cache()
    before, _ = cache.all_paused(rig.path, None)
    sid = execution("opencode", 4)
    rig.session(sid, created=T0, kind="seat", role="worker")
    from engine.meta import rules
    assert rules.program_work(index.session(rig.writer, sid), PROGRAM)
    after, current = cache.all_paused(rig.path, None)
    assert after > before and dict(current) == {}


def test_C05_tenure_witness_rechecks_candidates_without_churning_an_unchanged_publication(room_app):
    rig = room_app
    rig.program(paused=True)
    cache = rig.pause_cache()
    before, first = cache.all_paused(rig.path, None)
    witness = cache._pause_witness
    rig.clear_calls()
    with rig.writer.write("seats") as tx:
        tx.execute(
            "INSERT INTO seats_tenures("
            "scope, role, number, sub_ordinal, title, session, backend, page, "
            "state, started_at, ended_at, ending, source, version, briefs_json"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"program:{PROGRAM}", "conductor", 1, "", "Conductor -001",
             execution("opencode", 5), "opencode", None,
             "ended", T0, T0, "ended", "backfill", 1, "[]"),
        )
    after, same = cache.all_paused(rig.path, None)
    assert cache._pause_witness != witness
    assert rig.meta_reads, "C05: the changed tenure witness must re-evaluate a real program view"
    assert after == before and same == first
    rig.program(paused=False, version=2)
    moved, empty = cache.all_paused(rig.path, None)
    assert moved > after and dict(empty) == {}


def test_C06_unchanged_data_version_returns_the_cached_proxy_and_token(room_app):
    rig = room_app
    rig.program(paused=True)
    cache = rig.pause_cache()
    token, first = cache.all_paused(rig.path, None)
    mark, witness = cache._data_mark, cache._pause_witness
    rig.clear_calls()
    again, same = cache.all_paused(rig.path, None)
    assert same is first and again == token
    assert cache._data_mark == mark and cache._pause_witness == witness
    assert rig.meta_reads == [] and rig.calls["program"] == []


def test_C07_unrelated_writes_keep_the_publication_but_a_seal_stamp_invalidates_it(room_app):
    rig = room_app
    rig.program(paused=True)
    cache = rig.pause_cache()
    stamp = pane_program_cards._seals_ledger_stamp()
    token, first = cache.all_paused(rig.path, stamp)
    rig.session(execution("opencode", 7), program="[ap:OTHER1]")
    rig.clear_calls()
    unchanged, same = cache.all_paused(rig.path, stamp)
    assert unchanged == token and same is first and rig.meta_reads == []
    oc_seal_ledger.append("PROG01", int(T0 * 1000), "[ap:SEAL01]", "oc_seal", outcome="completed")
    new_stamp = pane_program_cards._seals_ledger_stamp()
    assert new_stamp != stamp
    changed, empty = cache.all_paused(rig.path, new_stamp)
    assert changed > token and dict(empty) == {}


@pytest.mark.parametrize("fault", ["missing", "unreadable"])
def test_C08_store_loss_clears_a_previous_pause_without_guessing(room_app, fault):
    rig = room_app
    rig.program(paused=True)
    cache = rig.pause_cache()
    token, first = cache.all_paused(rig.path, None)
    assert first
    rig.writer.close()
    rig.writer = None
    rig.path.unlink()
    if fault == "unreadable":
        rig.path.write_bytes(b"This fixture is not a SQLite database.\n")
    changed, empty = cache.all_paused(rig.path, None)
    assert changed > token and dict(empty) == {}
    assert cache.all_paused(rig.path, None)[0] == changed


def test_S01_snapshot_reads_room_program_and_uses_only_engine_name_kind_fallback(room_app):
    rig = room_app
    rig.program(name="The engine fallback title", kind="full")
    authored = _write_card(rig.cards, "PROG01", "")
    authored.pop("title")
    authored.pop("kind")
    import mark_files
    mark_files.publish(rig.cards.folder / "PROG01.json", json.dumps(authored).encode("utf-8"))
    rig.pins.set("program:PROG01")
    rig.evidence.publish("claude", [{"program": "PROG01", "live": False, "last_at": (T0 - 60) * 1000}])
    rig.clear_calls()
    builder = rig.builder()
    answer = builder.read(core="PROG01")
    assert any(kw.get("include_sealed") is True for _, kw, _ in rig.calls["programs"]), (
        "S01: SnapshotBuilder still bypasses the real Room.programs reader"
    )
    projected = answer["program"]
    assert answer["schemaVersion"] == 1 and projected["title"] == "The engine fallback title"
    assert projected["kind"] == "full"
    for part in ("purpose", "progress", "result", "reports", "owed", "card"):
        assert projected[part] == authored[part]
    first_revision = answer["revision"]
    rig.clear_calls()
    builder.refresh(wait=True)
    assert builder.read(rev=first_revision) == {
        "schemaVersion": 1, "revision": first_revision, "unchanged": True,
    }
    assert rig.calls["programs"] == [] and rig.calls["program"] == [] and rig.meta_reads == []
    rig.session(execution("opencode", 101), program="[ap:OTHER1]")
    rig.clear_calls()
    builder.refresh(wait=True)
    assert builder.read()["revision"] == first_revision
    assert rig.calls["program"] == [] and rig.meta_reads == []


@pytest.mark.parametrize("sid,key", [
    ("cc-example", "claude:cc-example"),
    ("ses_example", "opencode:ses_example"),
])
def test_U01_existing_native_session_key_mappings_are_preserved(sid, key):
    assert session_key(sid) == key


@pytest.mark.parametrize("key", [
    "claude:cc-example", "opencode:ses_example", "antigravity:agy-example",
])
def test_U01_canonical_session_keys_are_idempotent(key):
    assert session_key(key) == key, "U01: an already canonical session key must not be lost or prefixed twice"


@pytest.mark.parametrize("value", [
    "cc-", "ses_", "agy-", "claude:cc-", "opencode:ses_", "antigravity:agy-",
    "session:claude:cc-example", "session:agy-example", "unknown", "", None,
])
def test_U01_empty_prefixes_pin_keys_and_unknown_inputs_are_not_session_keys(value):
    assert session_key(value) is None


def test_U02_neon_native_id_has_the_canonical_antigravity_key():
    assert session_key("agy-example") == "antigravity:agy-example", (
        "U02: universe.session_key currently drops Neon native IDs"
    )


def test_U03_neon_program_parent_and_mixed_runtime_units_keep_every_session():
    rows = [
        universe_row("antigravity:agy-conductor", program="PROG01"),
        universe_row("antigravity:agy-worker", parent="antigravity:agy-conductor"),
        universe_row("opencode:ses_child", parent="antigravity:agy-worker"),
        universe_row("antigravity:agy-manager", manager=True, program="STRAY1"),
        universe_row("claude:cc-helper", parent="antigravity:agy-manager"),
        universe_row("antigravity:agy-orphan", parent="antigravity:agy-missing"),
        universe_row("antigravity:agy-cycle-a", parent="antigravity:agy-cycle-b"),
        universe_row("antigravity:agy-cycle-b", parent="antigravity:agy-cycle-a"),
    ]
    units = unit_keys(rows)
    assert all(row["key"] in units for row in rows)
    for key in ("antigravity:agy-conductor", "antigravity:agy-worker", "opencode:ses_child"):
        assert units[key] == "program:PROG01"
    assert units["antigravity:agy-manager"] == units["claude:cc-helper"] == "session:antigravity:agy-manager"
    assert units["antigravity:agy-orphan"] == "session:antigravity:agy-missing"
    assert units["antigravity:agy-cycle-a"] == units["antigravity:agy-cycle-b"]
