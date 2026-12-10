"""Immutable W4-B acceptance, P4: real App queue, SQLite witnesses and HTTP cutover errors."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from functools import wraps
import http.client
from http.server import ThreadingHTTPServer
import importlib
import importlib.util
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

from engine.store import Store
import test_w4b_prog_schema_migrate as support
from test_w4b_prog_schema_migrate import isolated


P, CORE, T = support.P, support.CORE, support.T


def pane_modules(monkeypatch, *, server=False):
    monkeypatch.syspath_prepend(str(support.PANE))
    queue = importlib.import_module("seal_queue")
    pane = importlib.import_module("pane_program_cards")
    if not server:
        return queue, pane
    name = "_w4b_acceptance_pane_server"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, support.PANE / "server.py")
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
    return queue, pane, sys.modules[name]


def reply(core, *, ok=True, refusal=None, action="seal"):
    return dict(schema=1, action=action, core=core, ok=ok, result="sealed" if ok else "refused",
                placement="root" if ok else None,
                refusal=None if ok else {"class": refusal, "message": "An isolated refusal"},
                message="The isolated action completed" if ok else f"An isolated {refusal} refusal",
                writes=["capture", "index"] if ok else [])


class Child:
    """The only replaced endpoint: no real seal/release/pause child is started."""
    def __init__(self):
        self.answers, self.calls = {}, []

    def __call__(self, argv, deadline):
        self.calls.append((list(argv), deadline))
        core = argv[3]
        value = self.answers.get(core, reply(core))
        if isinstance(value, list):
            answer = value.pop(0)
        else:
            answer = value
        if answer == "deadline":
            return "deadline", "", "The isolated child did not finish"
        if isinstance(answer, str):
            return 1, answer, ""
        return (0 if answer["ok"] else 3), json.dumps(answer) + "\n", ""


def make_app(env, store, queue_module, pane_module, *, child=None, clock=None):
    import oc_seal_ledger
    from oc_pins import SessionPins
    from universe import UniverseEvidence
    child = child or Child()
    clock = clock or (lambda: T)
    queue = queue_module.SealQueue(store=store, runner=child, clock=clock, gap=0)
    cards = support.make_cards(env, clock=clock)
    pins = SessionPins(env.settings.mark_path("stars"), env.settings.mark_lock("stars"), clock=clock)
    evidence = UniverseEvidence(settings=env.settings, pins=pins, ledger=oc_seal_ledger.read)
    owner = SimpleNamespace(seal_queue=queue, seal_scan=None, program_cards=cards,
                            session_pins=pins, session_universe=evidence)
    builder = pane_module.SnapshotBuilder(cards, pins, evidence, pauses={}, programs={},
                                          seals=lambda: pane_module.seal_block(owner), interval=3600)
    owner.program_card_snapshot = builder
    return owner, child


@contextmanager
def http_app(handler, owner):
    """A private loopback HTTP server, never a browser or the live Manager App."""
    class Quiet(handler):
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    server.daemon_threads = True
    for key, value in vars(owner).items():
        setattr(server, key, value)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()

    def request(path, *, method="GET", data=None):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            connection.request(method, path, body=None if data is None else json.dumps(data),
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            body = response.read()
            return response.status, dict(response.getheaders()), json.loads(body or b"{}")
        finally:
            connection.close()
    try:
        yield request
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        owner.program_card_snapshot.close()
        owner.seal_queue.stop()
        assert not thread.is_alive()


def assert_pending_http(status, headers, answer):
    assert status == 503, answer
    error = answer.get("error")
    code = answer.get("status") or (error.get("code") if isinstance(error, dict) else None)
    assert code == "prog_migration_pending", answer
    assert headers.get("Retry-After") == "5"
    assert answer["schemaVersion"] == 1
    assert "cards" not in answer and "queue" not in answer and "sealed" not in answer


@pytest.mark.parametrize("case", ["persistence and recovery", "account pause", "deadlines", "dock pause",
                                 "locked requeue", "single actions and cancellation", "retention", "cutover HTTP"])
def test_seal_queue_sqlite_persistence_and_restart_recovery(isolated, monkeypatch, case):
    module = support.prog()
    queue_module, pane, server = pane_modules(monkeypatch, server=True)
    assert not hasattr(queue_module.SealQueue, "_load") and not hasattr(queue_module.SealQueue, "_save")
    now = [T]
    child = Child()
    with support.records(isolated, migrated=case != "cutover HTTP") as (store, records, mail):
        app, child = make_app(isolated, store, queue_module, pane, child=child, clock=lambda: now[0])
        queue = app.seal_queue
        if case == "cutover HTTP":
            before = support.snapshot(store)
            for call in (queue.status, lambda: queue.submit([{"core": CORE}], via="app:phone"),
                         lambda: queue.unseal([CORE], via="app:phone"), queue.recover, queue.resume,
                         lambda: queue.cancel(ids={"000000000001"}),
                         lambda: queue.dismiss({"000000000001"}), queue.run_one):
                with pytest.raises(module.ProgNotMigrated):
                    call()
                assert support.snapshot(store) == before
            with http_app(server.Handler, app) as request:
                assert_pending_http(*request("/api/program-seal"))
                assert_pending_http(*request("/api/program-seal", method="POST", data={
                    "schemaVersion": 1, "action": "seal", "via": "app:phone", "items": [{"core": CORE}]}))
            assert support.snapshot(store) == before and child.calls == []
        elif case == "persistence and recovery":
            paused = {"class": "account", "at": T, "message": "An existing account pause"}
            support.seed_queue(records, support.queue_entry(state="running"),
                               support.queue_entry(core="OTHER1", number=2),
                               support.queue_entry(core="DONE01", number=3, state="done"),
                               paused=paused, deadlines=1, docks=2)
            fresh = queue_module.SealQueue(store=store, runner=child, clock=lambda: now[0], gap=0)
            assert fresh.status()["paused"] == paused
            with monkeypatch.context() as patch:
                def no_write(*args, **kwargs):
                    raise AssertionError("SealQueue.status must use the read-only Store surface")
                patch.setattr(Store, "write", no_write)
                assert fresh.status()["paused"] == paused
            fresh.recover()
            status = module.ProgRecords.seal_queue_status(store)
            first = next(row for row in status["entries"] if row["core"] == CORE)
            assert first["state"] == "queued" and first["not_before"] == now[0] + queue_module.RETRY_AFTER
            assert "look first" in first["message"]
            assert (status["paused"], status["deadlines"], status["docks"]) == (paused, 1, 2)
            fresh.resume()
            assert fresh.run_one()["core"] == "OTHER1"
            assert fresh.run_one() is None
            now[0] += queue_module.RETRY_AFTER
            assert fresh.run_one()["core"] == CORE
            assert fresh.run_one() is None
            final = module.ProgRecords.seal_queue_status(store)
            assert final["paused"] is None and final["deadlines"] == 0 and final["docks"] == 0
            assert all(row["state"] == "done" for row in final["entries"])
            assert store.read("SELECT COUNT(*) FROM prog_records WHERE kind='seal_request'")[0][0] == 3
            scans = []

            def scan_child(argv, deadline):
                scans.append(argv)
                return 0, json.dumps(dict(as_of=now[0], programs=[dict(core="ARCH01", archived=True)],
                                         seal_notes=[dict(core="SEAL01", state="lost")])), ""

            scan = queue_module.SealScan(runner=scan_child, clock=lambda: now[0])
            assert scan.run_once()["programs"][0]["archived"]
            assert scan.status()["seal_notes"][0]["core"] == "SEAL01"
            assert "--seal-notes" in scans[0]
            fresh.stop()
        elif case == "account pause":
            child.answers[CORE] = reply(CORE, ok=False, refusal="account")
            queue.submit([{"core": CORE}, {"core": "OTHER1"}], via="app:phone", batch=True)
            assert queue.run_one()["state"] == "refused"
            restarted = queue_module.SealQueue(store=store, runner=child, clock=lambda: now[0], gap=0)
            assert restarted.status()["paused"]["class"] == "account"
            assert restarted.run_one() is None and len(child.calls) == 1
            restarted.resume()
            assert restarted.run_one()["core"] == "OTHER1" and len(child.calls) == 2
            restarted.stop()
        elif case == "deadlines":
            child.answers.update(SLOW01="deadline", SLOW02="deadline")
            queue.submit([{"core": core} for core in ("SLOW01", "SLOW02", "OTHER1")], via="app:phone")
            first = queue.run_one()
            assert first["state"] == "queued" and first["not_before"] == T + queue_module.RETRY_AFTER
            assert queue.run_one()["core"] == "SLOW02"
            assert queue.status()["paused"]["class"] == "deadline" and queue.run_one() is None
            status = module.ProgRecords.seal_queue_status(store)
            assert status["deadlines"] == 2
            queue.resume()
            assert queue.run_one()["core"] == "OTHER1"
        elif case == "dock pause":
            child.answers.update(DOCK01=reply("DOCK01", ok=False, refusal="dock"),
                                 DOCK02=reply("DOCK02", ok=False, refusal="dock"))
            queue.submit([{"core": core} for core in ("DOCK01", "DOCK02", "OTHER1")], via="app:phone")
            assert queue.run_one()["state"] == "refused"
            assert queue.run_one()["state"] == "refused"
            assert queue.status()["paused"]["class"] == "dock" and queue.run_one() is None
            assert module.ProgRecords.seal_queue_status(store)["docks"] == 2
        elif case == "locked requeue":
            child.answers[CORE] = [reply(CORE, ok=False, refusal="locked"), reply(CORE)]
            queue.submit([{"core": CORE}, {"core": "OTHER1"}], via="app:phone")
            first = queue.run_one()
            assert first["state"] == "queued" and first["not_before"] == T + queue_module.LOCKED_AFTER
            assert queue.status()["entries"][-1]["core"] == CORE
            assert queue.run_one()["core"] == "OTHER1" and queue.run_one() is None
            now[0] += queue_module.LOCKED_AFTER
            assert queue.run_one()["state"] == "done"
        elif case == "single actions and cancellation":
            for action in ("pause", "unpause"):
                before = support.snapshot(store)
                with pytest.raises(queue_module.QueueError):
                    queue.submit([{"core": CORE}, {"core": "OTHER1"}], via="app:phone", action=action)
                with pytest.raises(queue_module.QueueError):
                    queue.submit([{"core": CORE}], via="app:phone", action=action, batch=True)
                assert support.snapshot(store) == before
                entry = queue.submit([{"core": CORE}], via="app:phone", action=action)[0]
                argv = queue.argv(entry)
                assert argv[2:4] == ["pause", CORE]
                assert "--by" in argv and "Dan" in argv and ("--undo" in argv) == (action == "unpause")
                assert entry["batch"] is None and entry["outcome"] is None and not entry["clear_star"]
                assert queue.run_one()["state"] == "done"
            entries = queue.submit([{"core": CORE}, {"core": "OTHER1"}, {"core": "THIRD1"}],
                                   via="app:phone", batch=True)
            assert queue.unseal([CORE], via="app:phone")[0]["cancelled"] == [entries[0]["id"]]
            running = queue._next()
            assert running["core"] == "OTHER1"
            undo = queue.unseal(["OTHER1"], via="app:phone")[0]
            assert undo["action"] == "reopen" and "--reopen" in queue.argv(undo)
            assert queue.cancel(batch=entries[0]["batch"]) == [entries[2]["id"]]
            assert queue.dismiss({entries[0]["id"], entries[1]["id"], entries[2]["id"]}) is True
            assert any(row["id"] == running["id"] for row in queue.status()["entries"])
            for action in ("release", "release_revoke"):
                entry = queue.submit([{"core": "RELS01"}], via="app:phone", action=action)[0]
                assert queue.argv(entry)[2] == "release"
                assert ("--revoke" in queue.argv(entry)) == (action == "release_revoke")
        elif case == "retention":
            assert queue_module.KEEP_FINISHED == 400
            entries = [support.queue_entry(number=index + 1, state="done", at=T + index) for index in range(405)]
            support.seed_queue(records, *entries, support.queue_entry(number=999, state="queued"))
            actual = queue.status()["entries"]
            finished = [row for row in actual if row["state"] == "done"]
            assert len(finished) == 400 and {row["id"] for row in finished} == {
                row["id"] for row in entries[-400:]}
            assert any(row["id"] == f"{999:012x}" for row in actual)
            assert store.read("SELECT COUNT(*) FROM prog_records WHERE kind='seal_request'")[0][0] == 401
        if case != "cutover HTTP":
            app.program_card_snapshot.close()
            queue.stop()
        assert not isolated.queue.exists()
        assert not list(isolated.locks.rglob("seal-queue*"))


@pytest.mark.parametrize("case", ["unmigrated HTTP and witnesses", "SQLite invalidation"])
def test_pane_program_cards_sqlite_cache_invalidation_witness(isolated, monkeypatch, case):
    module = support.prog()
    queue_module, pane, server = pane_modules(monkeypatch, server=True)
    import oc_seal_ledger as ledger
    with support.records(isolated, migrated=case != "unmigrated HTTP and witnesses") as (store, records, mail):
        app, child = make_app(isolated, store, queue_module, pane)
        if case == "unmigrated HTTP and witnesses":
            support.legacy_inputs(isolated)
            before = support.snapshot(store)
            for read in (pane._seals_ledger_stamp, lambda: pane._queue_mark(app.seal_queue),
                         lambda: pane._cards_mark(app.program_cards)):
                with pytest.raises(module.ProgNotMigrated):
                    read()
            # The builder begins with an empty cached publication. That is not an allowed cutover answer.
            with http_app(server.Handler, app) as request:
                for path in ("/api/program-seal", "/api/program-cards",
                             f"/api/program-cards?core={CORE}",
                             f"/api/program-cards/progress?cores={CORE}"):
                    assert_pending_http(*request(path))
            assert support.snapshot(store) == before and child.calls == []
            return
        cards = app.program_cards
        support.write_card(cards)
        app.session_pins.set("program:" + CORE)
        raw_path = isolated.cards / f"{CORE}.json"
        raw_bytes = raw_path.read_bytes()
        raw_stat = raw_path.stat()
        builder = app.program_card_snapshot
        reads = []
        real_all = cards.all

        @wraps(real_all)
        def counted(*args, **kwargs):
            reads.append("cards")
            return real_all(*args, **kwargs)

        monkeypatch.setattr(cards, "all", counted)
        try:
            builder._lap()
            initial = builder.read()
            builder._lap()
            assert builder.read()["revision"] == initial["revision"] and reads == ["cards"]
            witness = module.ProgRecords.change_witness(store)
            assert witness == module.ProgRecords.change_witness(store)
            assert len(witness) == 4
            original_mark = pane._cards_mark(cards)
            changes = (
                lambda: cards.resume(P, at=T + 1),
                lambda: cards.stop(P, at=T + 2, identity=["D-1"], since=T, by="watch"),
                lambda: cards.typed_wait(P, decision="D-1", ref="[ap:DEC001]", since=T, by="Manager"),
                lambda: cards.milestone(P, name="Accepted", on="Unit 1", at=T + 3,
                                        record="[ap:PROOF1]", by="Manager"),
            )
            prior_revision = initial["revision"]
            for change in changes:
                count = len(reads)
                change()
                mark = pane._cards_mark(cards)
                assert mark != original_mark, "A SQLite local-section mutation did not invalidate the card witness"
                original_mark = mark
                builder._lap()
                answer = builder.read()
                assert len(reads) == count + 1, "The builder kept stale local card sections"
                cached_card = pane._plain(builder._cards_cache[CORE])
                live_card = cards.load(P, strict=True)
                for key in support.LOCAL_KEYS:
                    assert cached_card.get(key) == live_card.get(key)
                # A non-displayed local field need not create a new UI revision.
                prior_revision = answer["revision"]
                count = len(reads)
                builder._lap()
                assert len(reads) == count and builder.read()["revision"] == prior_revision
                assert raw_path.read_bytes() == raw_bytes
            assert raw_path.stat().st_mtime_ns == raw_stat.st_mtime_ns
            assert raw_path.stat().st_ino == raw_stat.st_ino
            first = pane.seal_block(app)
            old_seals_mark = pane._seals_ledger_stamp()
            ledger.append(CORE, int(T * 1000), "[ap:SEAL01]", "oc_seal")
            assert pane._seals_ledger_stamp() != old_seals_mark
            sealed = pane.seal_block(app)
            assert CORE in sealed["sealed"] and CORE not in first["sealed"]
            old_queue_mark = pane._queue_mark(app.seal_queue)
            queued = app.seal_queue.submit([{"core": CORE}], via="app:phone")
            assert pane._queue_mark(app.seal_queue) != old_queue_mark
            updated = pane.seal_block(app)
            assert any(row["id"] == queued[0]["id"] for row in updated["queue"]["entries"])
            assert pane.seal_block(app) == updated
            builder._lap()
            page = builder.read()
            assert CORE in page["seals"]["sealed"]
            assert any(row["id"] == queued[0]["id"] for row in page["seals"]["queue"]["entries"])
            assert raw_path.read_bytes() == raw_bytes
            assert not isolated.seals.exists() and not isolated.queue.exists()
        finally:
            builder.close()
            app.seal_queue.stop()
