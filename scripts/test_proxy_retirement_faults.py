"""Real main retirement keeps unrelated admitted work and its final observation FIFO.

All listeners, signals (captured callbacks only), transports and state are private.
Wait bounds diagnose fixture failures; they are not production work deadlines.
"""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import signal
import socket
import socketserver
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
import oc_payload_proxy as proxy
from stream_observation import ObservationStore
from test_oc_stream_observation import frame, metadata, native, native_file
from test_proxy_handoff import free_port
from test_proxy_observer_overlap import read_snapshot, wait_for


@pytest.mark.parametrize("fault", ["aborted_accept", "dispatch_start"])
def test_main_retirement_contains_connection_fault_until_handler_and_fifo_finish(tmp_path, monkeypatch, fault):
    entered, release_handler, consuming, release_consumer, retiring, sweep, saw_fault, done = (
        threading.Event() for _ in range(8))
    state, native_root = tmp_path / "state", tmp_path / "native"
    store = ObservationStore(state, native_root=native_root)
    original_consume, original_tail = store._consume, store._tail_native
    signals, servers, witnesses, accepted, errors = {}, [], [], [], []
    main_results, injected = [], [False]

    def consume(kind, value):
        if kind == "request":
            consuming.set()
            assert release_consumer.wait(10)
        original_consume(kind, value)

    def final_only_tail():
        if store.stop_event.is_set() and store.jobs.empty():
            original_tail()

    class HeldHandler(socketserver.BaseRequestHandler):
        def handle(self):
            if entered.is_set():
                self.request.sendall(b"q")
                return
            witness = store.open_exchange(headers=metadata(), session="ses_retirement", route="openai", model="m",
                original_body=b"{}", started_at_ms=store.clock(), path="/openai/v1/responses")
            witness.attempt(1)
            witness.response(200, [("content-type", "text/event-stream")])
            witness.chunk(frame("response.completed", response={"id": "resp_retirement"}), True)
            witnesses.append(witness)
            entered.set()
            assert release_handler.wait(10)
            witness.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
            self.request.sendall(b"r")

    server_type = proxy.HandoffServer

    def make_server(address, handler, *, listener=None):
        server = server_type(address, HeldHandler, listener=listener)
        servers.append(server)
        original_get, original_serve = server.get_request, server.serve_forever

        def get_request():
            if retiring.is_set() and fault == "aborted_accept" and not injected[0]:
                injected[0] = True
                saw_fault.set()
                raise ConnectionAbortedError(errno.ECONNABORTED, "")
            item = original_get()
            accepted.append(item[0])
            return item

        def serve_forever(**kwargs):
            original_serve(**kwargs)
            retiring.set()  # the real accept loop has stopped, before main's broker.stop/drain
            assert sweep.wait(10)

        monkeypatch.setattr(server, "get_request", get_request)
        monkeypatch.setattr(server, "serve_forever", serve_forever)
        return server

    original_start = threading.Thread.start

    def start(thread):
        if retiring.is_set() and fault == "dispatch_start" and not injected[0]:
            injected[0] = True
            saw_fault.set()
            raise RuntimeError()
        return original_start(thread)

    def run_main():
        try:
            main_results.append(proxy.main())
        except Exception as error:
            errors.append(type(error).__name__)
        finally:
            done.set()

    monkeypatch.setattr(store, "_consume", consume)
    monkeypatch.setattr(store, "_tail_native", final_only_tail)
    monkeypatch.setattr(proxy, "HandoffServer", make_server)
    monkeypatch.setattr(proxy, "ObservationStore", lambda *args, **kwargs: store)
    monkeypatch.setattr(proxy, "STATE_DIR", state)
    monkeypatch.setattr(proxy.signal, "signal", lambda sig, callback: signals.setdefault(sig, callback))
    monkeypatch.setattr(sys, "argv", ["private-proxy", "--port", str(free_port()), "--upstream", "http://127.0.0.1:1"])
    monkeypatch.setattr(threading.Thread, "start", start)
    thread = threading.Thread(target=run_main, name="private-proxy-main")
    thread.start()
    first = queued = shared = None
    try:
        wait_for(lambda: bool(servers) and bool(store.live_thread) and signal.SIGTERM in signals)
        server = servers[0]
        shared = socket.socket(fileno=os.dup(server.socket.fileno()))
        inode = os.fstat(shared.fileno()).st_ino
        first = socket.create_connection(server.server_address, timeout=5)
        assert entered.wait(5) and consuming.wait(5) and server.active_connections == 1
        signals[signal.SIGTERM](None, None)  # only the private callback, never a process signal
        assert retiring.wait(5)
        queued = socket.create_connection(server.server_address, timeout=5)
        sweep.set()
        assert saw_fault.wait(5)
        early = done.wait(.1)
        held = server.active_connections
        stopped_early = store.stop_event.is_set()
        # Q either runs normally after the aborted accept, or is cleaned after
        # failed dispatch. Neither case closes R or destroys the shared listener.
        if not early:
            assert queued.recv(1) == (b"q" if fault == "aborted_accept" else b"")
            wait_for(lambda: server.active_connections == 1)
            assert os.fstat(shared.fileno()).st_ino == inode
            assert shared.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        release_handler.set()
        assert first.recv(1) == b"r", "the unrelated real handler must successfully finish"
        if not early:
            wait_for(store.stop_event.is_set)
            assert not done.is_set() and store.worker.is_alive(), "main must join the queued observation FIFO"
            assert not read_snapshot(store).get("final", False)
        witness = witnesses[0]
        path, _ = native_file(store, witness.base["native_epoch"], witness.base["plugin_generation"], [
            {**native(witness, "execution.succeeded", 10), "observation_seq": 1}])
        release_consumer.set()
        assert done.wait(5)
        final = read_snapshot(store)  # before fixture cleanup can call finish itself
        assert not errors, "a connection-local fault escaped actual main retirement"
        assert not early and held == 1 and not stopped_early
        assert main_results == [0] and server.active_connections == 0
        assert all(request.fileno() == -1 for request in accepted)
        assert server.socket.fileno() == -1 and shared.fileno() >= 0
        assert final["final"] and final["streams"] == []
        assert final["native_checkpoint"]["files"][0]["offset"] == path.stat().st_size
        usage = [json.loads(line) for line in (store.usage_dir / "openai-usage.jsonl").read_text().splitlines()]
        assert len(usage) == 1 and usage[0]["exchange_id"] == witness.base["exchange_id"]
        assert usage[0]["terminal_type"] == "response.completed"
        assert store.health["worker_state"] == "retired" and not store.worker.is_alive()
    finally:
        sweep.set(); release_handler.set(); release_consumer.set()
        thread.join(5)
        for client in (first, queued, shared):
            if client is not None:
                client.close()
        for server in servers:
            server.server_close()
        store.finish()
    assert not thread.is_alive()
