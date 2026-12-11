"""Immutable W4-C rev 2 acceptance tests at the real App bridge and HTTP route."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
from http.server import ThreadingHTTPServer
import json
import os
import threading

import pytest

from engine.store import Store
from test_engine_boom import (DAY, EFFORT, MODEL, P, U, boot, claim, key, lab, live_witness,
                              publish, room, row, run_id, update, values)


def modules():
    import boom_bridge
    import server
    return boom_bridge, server


def stored_question(lab, *, at=None):
    question, identifier = "Which evidence remains available?", "2" * 32
    account_key = key(lab, question, tools=True)
    claim(lab, identifier, at=at, account_key=account_key, is_standing=False, mode="tools",
          hint=question, record_id=identifier)
    record = {"v": 1, "runId": identifier, "program": U, "key": account_key,
              "question": question, "answer": "The complete stored question answer.",
              "askedAt": lab.clock() - 1, "answeredAt": lab.clock(), "asker": {"kind": "manager"},
              "nodes": [], "size": len("The complete stored question answer."), "partial": False}
    lab.cache.save_question(record)
    publish(lab, identifier, record["answer"], record_id=identifier, account_detail_patch={"thread_record": record})
    return record, account_key


@contextmanager
def serving(bridge):
    _, server = modules()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.boom = bridge
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)
        assert not thread.is_alive()


def post(httpd, body):
    connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
    try:
        connection.request("POST", "/api/boom", json.dumps(body),
                           {"Content-Type": "application/json", "Host": f"127.0.0.1:{httpd.server_port}"})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), json.loads(response.read())
    finally:
        connection.close()


def request(mode, **fields):
    return {"schemaVersion": 1, "mode": mode, **({} if mode == "list" else {"handle": P}), **fields}


def test_boom_bridge_reads_room_without_subprocesses_and_503_pre_migration(lab):
    boom = boot(lab, migrated=False)
    bridge_module, _ = modules()
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(args)
        pytest.fail("A read-only Boom request spawned an oc.sh child.")

    bridge = bridge_module.BoomBridge(runner=forbidden, clock=lab.clock)
    bodies = [request("list"), request("program"), request("questions"),
              request("answer", run="2" * 32), request("cast"),
              request("rebuild", operationId="operation-rebuild-1"),
              request("ask", operationId="operation-ask-1", question="A valid question."),
              request("operation", operationId="operation-poll-1")]
    with serving(bridge) as httpd:
        before = lab.store.db.total_changes
        for body in bodies:
            code, headers, payload = post(httpd, body)
            assert code == 503 and headers["Retry-After"] == "5", (body, code, payload)
            assert payload["schemaVersion"] == 1 and payload["status"] == "error"
            assert payload["code"] == "boom_migration_pending"
        assert lab.store.db.total_changes == before and calls == []
        boom.mark_migrated()
        claim(lab, "1" * 32, operation_id="operation-standing-1")
        publish(lab, "1" * 32, "The standing account from SQLite.")
        record, _ = stored_question(lab)
        for body in (request("program"), request("operation", operationId="operation-standing-1"),
                     request("questions"), request("answer", run=record["runId"])):
            code, _, payload = post(httpd, body)
            assert code == 200 and payload["schemaVersion"] == 1 and payload["status"] == "ok", payload
            if body["mode"] == "program":
                assert "The standing account from SQLite." in list(values(payload))
                assert payload["entries"][0]["handle"] == P
            elif body["mode"] == "questions":
                assert any(item["runId"] == record["runId"] for item in payload["questions"])
            elif body["mode"] == "answer":
                assert payload["record"]["answer"] == record["answer"]
    assert calls == [] and not hasattr(bridge, "kept") and not hasattr(bridge, "operations")


def test_boom_bridge_touch_debounce_answer_only_zero_poll_writes(lab, monkeypatch):
    boom = boot(lab)
    bridge_module, _ = modules()
    claim(lab, "1" * 32, operation_id="operation-standing-1")
    publish(lab, "1" * 32)
    record, question_key = stored_question(lab)
    update(lab, "prog_boom_accounts", "account_key=?", (question_key,), last_used_at=None)
    calls, threads = [], []
    real_touch = lab.module.Boom.touch
    event = threading.Event()

    def touch(self, program_uuid, account_key, **kwargs):
        calls.append((program_uuid, account_key, threading.get_ident()))
        try:
            return real_touch(self, program_uuid, account_key, **kwargs)
        finally:
            event.set()

    monkeypatch.setattr(lab.module.Boom, "touch", touch)

    def start(work):
        thread = threading.Thread(target=work, daemon=True)
        threads.append(thread)
        thread.start()

    def no_child(*args, **kwargs):
        pytest.fail("A status poll spawned a child.")

    bridge = bridge_module.BoomBridge(runner=no_child, clock=lab.clock, start=start)
    before = lab.store.db.total_changes
    account_before = row(lab, "prog_boom_accounts", "account_key=?", (question_key,))
    with Store.reader(lab.store.path) as witness:
        version = witness.read("PRAGMA data_version")[0][0]
        for _ in range(2):
            for body in (request("program"), request("questions"),
                         request("operation", operationId="operation-standing-1")):
                assert bridge.answer(body)[0] == 200
        assert witness.read("PRAGMA data_version")[0][0] == version
    assert calls == [] and lab.store.db.total_changes == before
    request_thread = threading.get_ident()
    assert bridge.answer(request("answer", run=record["runId"]))[0] == 200
    assert event.wait(5), "The explicit answer open did not dispatch its touch."
    for thread in threads:
        thread.join(5)
    assert len(calls) == 1 and calls[0][:2] == (U, question_key)
    assert calls[0][2] != request_thread
    after = row(lab, "prog_boom_accounts", "account_key=?", (question_key,))
    assert after["last_used_at"] == lab.clock() and after["published_at"] == account_before["published_at"]
    with Store.reader(lab.store.path) as witness:
        version = witness.read("PRAGMA data_version")[0][0]
        assert bridge.answer(request("answer", run=record["runId"]))[0] == 200
        for thread in threads:
            thread.join(5)
        assert witness.read("PRAGMA data_version")[0][0] == version
    assert len(calls) == 1
    assert row(lab, "prog_boom_accounts", "is_standing=1")["last_used_at"] is None


def test_boom_bridge_survives_app_restart_and_operation_conflict(lab):
    boot(lab)
    bridge_module, server = modules()
    import oc_view_run
    from test_w4c_boom_cli_lifecycle import row_data
    calls, work = [], []
    activity = server.PaneActivity()
    config = {"model": MODEL, "effort": EFFORT, "policy": lab.cache_module.POLICY}

    def child(argv, cwd, text=None):
        assert "--operation-id" in argv and activity.snapshot()["quiet"] is False
        operation = argv[argv.index("--operation-id") + 1]
        calls.append((argv, text))
        run = oc_view_run.request(lab.cache, key=key(lab), configuration=config, row=row_data(),
                                   operation_id=operation, refresh="--refresh" in argv,
                                   json_mode=True, now=lab.clock(), start=lambda *args: live_witness()[:2])
        return 0, json.dumps({"schemaVersion": 1, "mode": "program", "status": "ok",
                              "asOf": int(lab.clock() * 1000),
                              "entries": [{"handle": P, "title": "A program.",
                                           "detail": {"summary": {"status": "skipped",
                                                                  "update": {"runId": run_id(run),
                                                                             "state": "launching"}}}}]}), ""

    lab.boom.register_program(U, P)
    first = bridge_module.BoomBridge(runner=child, clock=lab.clock, activity=activity, start=work.append)
    body = request("rebuild", operationId="operation-restart-99")
    assert first.answer(body)[0] == 202
    assert len(work) == 1 and not calls

    def cli_call():
        return oc_view_run.request(lab.cache, key=key(lab), configuration=config, row=row_data(),
                                    operation_id="operation-concurrent-cli", refresh=True,
                                    json_mode=True, now=lab.clock(), start=lambda *args: live_witness()[:2])

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(work.pop())
        two = pool.submit(cli_call)
        one.result()
        cli_run = two.result()
    assert len(calls) == 1 and activity.snapshot()["quiet"] is True
    operation = row(lab, "prog_boom_operations", "operation_id=?", ("operation-restart-99",))
    assert operation["run_id"] == run_id(cli_run)
    assert len(lab.store.read("SELECT * FROM prog_boom_runs")) == 1

    def no_child(*args, **kwargs):
        pytest.fail("A restarted App polled through a subprocess.")

    second = bridge_module.BoomBridge(runner=no_child, clock=lab.clock)
    code, payload = second.answer(request("operation", operationId="operation-restart-99"))
    assert code == 200 and operation["run_id"] in list(values(payload))
    assert second.answer(body)[0] == 202
    with pytest.raises(bridge_module.BoomError) as conflict:
        second.answer(request("ask", operationId="operation-restart-99", question="Changed request fields."))
    assert conflict.value.code == 400
    with pytest.raises(bridge_module.BoomError) as missing:
        second.answer(request("operation", operationId="operation-before-cutover"))
    assert missing.value.code == 404


def test_boom_bridge_has_no_ram_kept_or_operations_state(lab):
    bridge_module, _ = modules()
    bridge = bridge_module.BoomBridge(runner=lambda *args: pytest.fail("The constructor started a child."))
    assert not hasattr(bridge, "kept")
    assert not hasattr(bridge, "operations")
    assert not hasattr(bridge_module, "REUSE_SECONDS")
