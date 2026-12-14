"""Immutable L7WER9 rev 6 section 9, P4, including Tower D1 and D2.

The loopback service owns native sessions and exact prompt receipts. Production
cmd_ask_proxy, memory.seats.start_seat, oc_seat.start_quick, record_first_input,
prompt_evidence and finish_first_input stay real. Only model admission/readiness,
caller identity and the completed proxy answer are external observations.
"""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace as NS
from urllib.parse import urlsplit

import pytest
import yaml

from engine.desk import Desk
from memory import seats as memory_seats
from proc_witness import proc_witness
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db

RUN = "DK-20261211-120000"
CC = "cc-00000000-0000-4000-8000-000000000001"
MID = "00000000-0000-4000-8000-000000000001"
QUESTION = {"n": 1, "q": "Which source is authoritative?", "recommended": "Use the typed store.", "item_ref": "B1.1"}
FIRST = "The original durable prompt, including café and an exact newline.\nDo not recompose it."


def desk_for(store):
    import oc_desk
    from test_mem_desk import go_live
    d = Desk(store)
    go_live(d)
    oc_desk.Mail.ensure(store)
    # This is fixture admission of the existing mailbox protocol, not a transport double.
    with store.write("msg") as tx:
        tx.execute("INSERT INTO msg_counters(key,value,text_value,updated_at) VALUES ('cutover_state',1,'live',?) "
                   "ON CONFLICT(key) DO UPDATE SET value=1,text_value='live',updated_at=excluded.updated_at", (H.T,))
    d.mail = oc_desk.Mail(store, oc_desk.Seats(store))
    return d


def seed_run(d, run=RUN):
    if not d.store.read("SELECT 1 FROM desk_runs WHERE run_id=?", (run,)):
        d.create_run(run, "Desk-001", "B1", [{"ref": "B1.1", "program": H.P,
                     "text": "Which source is authoritative?", "inbox_n": 1}],
                     state="running", desk_session=CC, now_ms=int(H.T * 1000))
    # The parent Desk stays alive while only its proxy starter is killed.
    witness = proc_witness(os.getpid())
    with d.store.write("desk") as tx:
        tx.execute("UPDATE desk_runs SET creator_pid=?,creator_start_ticks=? WHERE run_id=?",
                   (witness["pid"], str(witness["start_ticks"]), run))


def claim(d, *, run=RUN, round_num=1, eid=H.E, mid=H.I, claimant=None, text=FIRST, **extra):
    return H.need(d, "claim_proxy_round")(run, round_num, [QUESTION], proxy_session=eid,
             round_input_uuid=mid, claimant=claimant or proc_witness(os.getpid()),
             first_prompt_text=text, asked_at_ms=int(H.T * 1000), **extra)


def answer(d, run=RUN, round_num=1):
    return d.record_proxy_answers(run, round_num,
        [{"n": 1, "status": "none", "basis": "none", "verified": False,
          "answer": "", "answer_text": "", "leads": [], "evidence_refs_json": "[]"}],
        answered_at_ms=int(H.T * 1000 + 1))


def dead_claimant(tmp_path):
    script = tmp_path / "claimant.py"
    script.write_text(f"import sys, os, json\nsys.path.insert(0, {str(H.ROOT / 'scripts')!r})\n"
                      "from proc_witness import proc_witness\nprint(json.dumps(proc_witness(os.getpid())))\n",
                      encoding="utf-8")
    result = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=True, timeout=30)
    witness = json.loads(result.stdout)
    assert proc_witness(witness["pid"]) is None
    return witness


def test_desk_proxy_tables_schema_unique_answer_and_fk_checks(db):
    d = desk_for(db)
    seed_run(d)
    assert {"round_id", "run_id", "round_num", "question_num", "question_text", "state", "proxy_session",
            "round_input_uuid", "first_prompt_text", "mail_key", "claim_pid", "claim_start_ticks", "claim_boot_id",
            "asked_at_ms", "dispatched_at_ms", "completed_at_ms"} <= H.columns(db, "desk_proxy_rounds")
    claim(d)
    d.mark_proxy_dispatched(RUN, 1, proxy_session=H.E, round_input_uuid=H.I, input_receipt_state="delivered")
    answer(d)
    r = H.one(db, "SELECT * FROM desk_proxy_rounds")
    a = H.one(db, "SELECT * FROM desk_proxy_answers")
    assert r["state"] == "answered" and a["round_id"] == r["round_id"]
    assert type(r["asked_at_ms"]) is int and type(a["answered_at_ms"]) is int
    # A separate raw SQLite client exercises the actual FK and UNIQUE constraints.
    with sqlite3.connect(db.path) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("INSERT INTO desk_proxy_answers(round_id,status,answered_at_ms) VALUES (?,?,?)",
                        (r["round_id"], "none", 1))
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("INSERT INTO desk_proxy_answers(round_id,status,answered_at_ms) VALUES (?,?,?)",
                        ("missing-round", "none", 1))
        for field, value in (("status", "invented"), ("basis", "invented"), ("level", 7),
                             ("load_bearing", 2), ("verified", 2), ("evidence_refs_json", "{}")):
            with pytest.raises(sqlite3.IntegrityError):
                raw.execute(f"UPDATE desk_proxy_answers SET {field}=?", (value,))
        raw.rollback()


def test_desk_proxy_concurrent_start_and_mark_dispatched_rejects_unverified_receipt(db):
    d = desk_for(db)
    seed_run(d)
    H.need(d, "claim_proxy_round")
    barrier = threading.Barrier(2)

    def contender(n):
        with H.Store.open(db.path) as own:
            candidate = Desk(own)
            barrier.wait(timeout=30)
            try:
                claim(candidate, eid=H.E if n == 0 else "ses_000000000002abcdefghijklmn")
                return "claimed"
            except Exception as exc:
                assert type(exc).__name__ == "DeskProxyInFlight"
                return "in flight"

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(contender, n) for n in range(2)]
        assert sorted(f.result(timeout=60) for f in futures) == ["claimed", "in flight"]
    r = H.one(db, "SELECT * FROM desk_proxy_rounds")
    assert r["state"] == "claiming" and r["first_prompt_text"] == FIRST
    for receipt in ("missing", "uncertain", "withheld", "session_exists", "", None):
        before = H.logical_dump(db)
        with pytest.raises(ValueError):
            d.mark_proxy_dispatched(RUN, 1, proxy_session=r["proxy_session"], round_input_uuid=H.I,
                                    input_receipt_state=receipt)
        assert H.logical_dump(db) == before
    d.mark_proxy_dispatched(RUN, 1, proxy_session=r["proxy_session"], round_input_uuid=H.I,
                            input_receipt_state="pending")
    assert H.one(db, "SELECT * FROM desk_proxy_rounds")["state"] == "dispatched"


class Loopback:
    """An actual HTTP native owner. It never runs a model or contacts a live host."""
    def __init__(self):
        self.sessions, self.messages, self.requests = {}, {}, []
        self.created = 0
        self.receipt_error = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_request(self):
                path = urlsplit(self.path).path
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"null")
                owner.requests.append((self.command, path, body))
                status, value = 200, None
                bits = path.strip("/").split("/")
                if self.command == "POST" and path == "/api/session":
                    sid = body["id"]
                    if sid not in owner.sessions:
                        owner.created += 1
                        owner.sessions[sid] = body
                        owner.messages[sid] = {}
                    value = owner.sessions[sid]
                elif self.command == "PUT" and path.endswith("/instructions/entries/memory-doctrine"):
                    status = 204
                elif path == "/api/session/active":
                    value = {}
                elif len(bits) >= 3 and bits[:2] == ["api", "session"]:
                    sid = bits[2]
                    if sid not in owner.sessions:
                        status, value = 404, {"message": "The fixture session is absent."}
                    elif self.command == "POST" and bits[-1] == "prompt":
                        mid = body["id"]
                        item = {"id": mid, "type": "user", "text": body["text"],
                                "payload": {"text": body["text"]}, "parts": [{"type": "text", "text": body["text"]}]}
                        owner.messages[sid].setdefault(mid, item)
                        value = owner.messages[sid][mid]
                    elif bits[-1] == "inbox":
                        status, value = (500, {"message": "Injected receipt read error."}) if owner.receipt_error else (200, [])
                    elif bits[-1] == "message":
                        value = list(owner.messages[sid].values())
                    else:
                        value = owner.sessions[sid]
                else:
                    status, value = 404, {"message": "Unknown fixture endpoint: " + path}
                self.send_response(status)
                if status != 204:
                    payload = json.dumps({"data": value, "cursor": {}} if status < 400 else value).encode()
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if status != 204:
                    self.wfile.write(payload)

            do_GET = do_POST = do_PUT = handle_request

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=30)


@pytest.fixture
def native():
    owner = Loopback()
    try:
        yield owner
    finally:
        owner.close()


def runtime_setup(url, folder, patch=None):
    """Install only external routing/admission observations, in parent or child."""
    import oc_backend
    import oc_client
    import oc_seat
    import published_source
    folder = Path(folder)
    folder.mkdir(exist_ok=True)
    (folder / "AGENTS.md").write_text("Private runtime fixture.\n", encoding="utf-8")

    def put(obj, key, value):
        if patch is None:
            setattr(obj, key, value)
        else:
            patch.setattr(obj, key, value)

    put(oc_client, "OPENCODE_BASE", url)
    put(oc_client, "_auth", "Basic Zml4dHVyZTpmaXh0dXJl")
    put(oc_seat, "QUICK_DIR", str(folder))
    put(oc_seat, "wait_quick_mcp", lambda *a, **kw: None)
    put(oc_seat, "validate_quick_runtime", lambda *a, **kw: None)
    put(oc_seat, "agent_model", lambda agent: "xai/grok-fixture")
    put(oc_seat, "agent_variant", lambda agent: None)
    put(oc_seat, "seat_backend", lambda *a, **kw: "opencode")
    put(oc_backend, "agent_front_matter", lambda agent: {"model": "xai/grok-fixture"})
    put(oc_backend, "backend_for", lambda agent: "opencode")
    put(published_source, "latest_published_root", lambda *a, **kw: H.ROOT)
    return oc_seat


def cfg_for(folder, store):
    folder = Path(folder)
    nexus = folder / "nexus"
    nexus.mkdir(exist_ok=True)
    if not (nexus / ".git").exists():
        subprocess.run(["git", "init", "--quiet", str(nexus)], check=True, capture_output=True, timeout=30)
    import oc_export_manifest
    (nexus / "manifest.json").write_bytes(
        oc_export_manifest.dump_manifest(oc_export_manifest.empty_index_manifest("2026-12-12T00:00:00Z")))
    return {"state_dir": str(folder / "state"), "nexus_data": str(nexus),
            "engine_store_path": str(store.path), "index_path": str(folder / "memory.sqlite3"),
            "fresh_days": 30, "seats": {"proxy": {"agent": "quick-grok47sub-xhigh", "context_target": 0.6}}}


def round_file(folder, number=1):
    path = Path(folder) / f"round-{number}.yaml"
    path.write_text(yaml.safe_dump({"round": number, "bar": [1, 2], "program": H.P,
                    "context": "Use the typed store.", "questions": [QUESTION]}), encoding="utf-8")
    return path


def ask(d, cfg, path=None, *, collect=False):
    import oc_desk
    from memory import store as memory_store
    args = oc_desk.build_parser().parse_args(["ask-proxy", "--run", RUN, "--json",
            *(["--collect"] if collect else ["--round-file", str(path)])])

    def waited(sid, *, result_text, **kwargs):
        assert H.one(d.store, "SELECT * FROM desk_proxy_rounds WHERE run_id=? AND round_num=1", (RUN,))[
            "state"] == "dispatched", "No answer may be collected before the exact first input is verified"
        result_text.append("```yaml\nanswers: [{n: 1, status: none, leads: []}]\n```")
        return 0

    memory = memory_store.open_index(cfg["index_path"])
    try:
        return oc_desk.cmd_ask_proxy(args, cfg, desk=d, db=memory, wait=waited, live_turns=lambda *a, **kw: [],
                 caller_details=lambda: {"category": "terminal", "run": None, "labels": {}, "identity": {}})
    finally:
        memory.close()


def runtime_child(mode, cfg_path, url):
    """A real CLI call in a separate OS process, killed at the production seam."""
    import oc_desk
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    oc_seat = runtime_setup(url, Path(cfg_path).parent / "quick")
    if mode == "kill after create":
        original = oc_seat.oc_create_session

        def created(**kwargs):
            status, session = original(**kwargs)
            assert status == 200 and session["id"] == kwargs["id"]
            os.kill(os.getpid(), signal.SIGKILL)

        oc_seat.oc_create_session = created
    with H.Store.open(cfg["engine_store_path"]) as store:
        d = Desk(store)
        if mode == "kill after claim":
            claim(d)
            os._exit(72)
        result = ask(d, cfg, round_file(Path(cfg_path).parent))
        raise SystemExit(result)


def child_command(tmp_path, mode, cfg, native):
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    script = tmp_path / "proxy_child.py"
    script.write_text(f"import sys\nsys.path.insert(0, {str(H.ROOT / 'scripts')!r})\n"
                      "from test_w6_desk_proxy import runtime_child\n"
                      "runtime_child(sys.argv[1], sys.argv[2], sys.argv[3])\n", encoding="utf-8")
    return [sys.executable, str(script), mode, str(cfg_path), native.url]


@pytest.mark.exclusive
def test_desk_proxy_refuses_launch_when_first_input_record_unwritable(db, tmp_path, monkeypatch, native):
    import oc_backend
    runtime_setup(native.url, tmp_path / "quick", monkeypatch)
    denied = tmp_path / "denied"
    denied.mkdir()
    denied.chmod(0o500)
    # ENOTDIR remains a real persistence failure even in a root-run CI job.
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("A file cannot hold first-input records.", encoding="utf-8")
    first_dir = denied if os.geteuid() != 0 else blocked / "inputs"
    monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(first_dir))
    for backend in ("opencode", "claude"):
        calls = []
        monkeypatch.setattr(oc_backend, "backend_for", lambda *a, _b=backend, **kw: _b)

        def host_start(**kwargs):
            calls.append(kwargs)
            return H.E if backend == "opencode" else {"execution_id": CC}

        with pytest.raises(oc_backend.SeatError):
            memory_seats.start_seat("proxy", tmp_path / "proxy", FIRST, agent="quick-grok47sub-xhigh",
                repo_root=H.ROOT, new_execution_id=lambda: H.E if backend == "opencode" else CC,
                message_uuid=H.I if backend == "opencode" else MID, quick_start=host_start, start=host_start,
                launch_choice=lambda **kw: {"model": "fixture", "effort": "high"})
        assert calls == [], "The readback refusal must precede both native create and launch"
    denied.chmod(0o700)
    monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(tmp_path / "first-inputs"))
    runtime_setup(native.url, tmp_path / "quick", monkeypatch)
    d = desk_for(db)
    seed_run(d)
    H.need(d, "claim_proxy_round")
    cfg = cfg_for(tmp_path, db)
    result = subprocess.run(child_command(tmp_path, "kill after claim", cfg, native),
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 72, result.stdout + result.stderr
    row = H.one(db, "SELECT * FROM desk_proxy_rounds")
    import oc_seat
    assert not oc_seat.first_input_path(row["proxy_session"]).exists()
    import oc_desk
    monkeypatch.setattr(oc_desk, "proxy_context", lambda *a, **kw: pytest.fail("Recovery recomposed the durable prompt"))
    assert ask(d, cfg, collect=True) == 0
    saved = json.loads(oc_seat.first_input_path(row["proxy_session"]).read_text(encoding="utf-8"))
    assert saved["message_id"] == row["round_input_uuid"]
    assert saved["text"] == f"You are the proxy (session {row['proxy_session']}).\n\n" + FIRST
    assert native.created == 1


@pytest.mark.exclusive
def test_desk_proxy_kill_between_session_create_and_send_recovers_first_input(db, tmp_path, monkeypatch, native):
    import oc_client
    import oc_desk
    import oc_seat
    runtime_setup(native.url, tmp_path / "quick", monkeypatch)
    d = desk_for(db)
    seed_run(d)
    H.need(d, "claim_proxy_round")
    cfg = cfg_for(tmp_path, db)
    result = subprocess.run(child_command(tmp_path, "kill after create", cfg, native),
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    r = H.one(db, "SELECT * FROM desk_proxy_rounds")
    eid, mid = r["proxy_session"], r["round_input_uuid"]
    assert native.created == 1 and eid in native.sessions
    assert oc_client.prompt_evidence(eid, mid) == ("missing", None)
    assert r["state"] == "claiming"
    assert H.one(db, "SELECT state FROM desk_runs WHERE run_id=?", (RUN,))["state"] == "running"
    assert proc_witness(os.getpid()) is not None, "The parent Desk remains alive"
    saved = json.loads(oc_seat.first_input_path(eid).read_text(encoding="utf-8"))
    assert saved["text"] == f"You are the proxy (session {eid}).\n\n" + r["first_prompt_text"]
    finished = []
    original = oc_seat.finish_first_input

    def finish(*args, **kwargs):
        ans = original(*args, **kwargs)
        finished.append(ans)
        return ans

    monkeypatch.setattr(oc_seat, "finish_first_input", finish)
    assert ask(d, cfg, collect=True) == 0
    assert len(finished) == 1
    assert (finished[0]["session"], finished[0]["message_id"], finished[0]["state"], finished[0]["sent"]) == (
        eid, mid, "delivered", True)
    state, item = oc_client.prompt_evidence(eid, mid)
    assert state == "delivered" and item["id"] == mid and item["text"] == saved["text"]
    assert native.created == 1 and len(native.messages[eid]) == 1
    assert any(method == "PUT" and path.endswith("/memory-doctrine") and body["value"] == saved["system_prompt"]
               for method, path, body in native.requests)
    assert H.one(db, "SELECT * FROM desk_proxy_rounds")["state"] == "answered"
    assert len(db.read("SELECT * FROM desk_proxy_answers")) == 1
    before = H.logical_dump(db)
    assert ask(d, cfg, collect=True) == 0
    assert H.logical_dump(db) == before and len(finished) == 1
    from memory import store as memory_store

    def collect_other(run_id):
        args = oc_desk.build_parser().parse_args(["ask-proxy", "--run", run_id, "--collect", "--json"])
        memory = memory_store.open_index(cfg["index_path"])
        try:
            return oc_desk.cmd_ask_proxy(args, cfg, desk=d, db=memory,
                live_turns=lambda *a, **kw: [],
                wait=lambda *a, **kw: pytest.fail("An unverified first-input recovery reached answer collection"),
                caller_details=lambda: {"category": "terminal", "labels": {}, "run": None})
        finally:
            memory.close()

    # Falsify each post-recovery return guard independently. The real completion
    # owner really sends the exact input and obtains a receipt; only its returned
    # seam value is made contradictory. Ignoring identity or state would now
    # incorrectly dispatch despite the intentionally wrong completion result.
    for number, (field, wrong) in enumerate((
            ("session", "ses_000000000099abcdefghijklmn"),
            ("message_id", "msg_000000000099abcdefghijklmn"),
            ("state", "missing"), ("state", "uncertain"), ("state", "withheld")), 10):
        run_id = RUN + f"-completion-{number}"
        eid_bad = f"ses_{number:012x}abcdefghijklmn"
        mid_bad = f"msg_{number:012x}abcdefghijklmn"
        seed_run(d, run_id)
        claim(d, run=run_id, eid=eid_bad, mid=mid_bad, claimant=dead_claimant(tmp_path))
        native.sessions[eid_bad] = {"id": eid_bad, "model": {"providerID": "xai", "id": "grok-fixture"}}
        native.messages[eid_bad] = {}
        text = f"You are the proxy (session {eid_bad}).\n\n" + FIRST
        oc_seat.record_first_input(eid_bad, "opencode", text, None, socket=None, message_id=mid_bad,
                                  system_prompt="Fixture memory doctrine.", directory=str(tmp_path / "quick"))

        def contradictory(sid, _field=field, _wrong=wrong, **kwargs):
            completed = original(sid, **kwargs)
            assert completed["sent"] and completed["state"] == "delivered"
            return {**completed, _field: _wrong}

        monkeypatch.setattr(oc_seat, "finish_first_input", contradictory)
        assert collect_other(run_id) == 2
        assert H.one(db, "SELECT state FROM desk_proxy_rounds WHERE run_id=?", (run_id,))["state"] == "claiming"
        assert len(native.messages[eid_bad]) == 1
    monkeypatch.setattr(oc_seat, "finish_first_input", finish)
    run_id = RUN + "-body-conflict"
    seed_run(d, run_id)
    conflict_eid = "ses_000000000098abcdefghijklmn"
    claim(d, run=run_id, eid=conflict_eid, claimant=dead_claimant(tmp_path))
    native.sessions[conflict_eid] = {"id": conflict_eid}
    native.messages[conflict_eid] = {H.I: {"id": H.I, "type": "user", "text": "A different admitted prompt.",
                                         "payload": {"text": "A different admitted prompt."}}}
    previous_sends = len([r for r in native.requests if r[0] == "POST"])
    assert collect_other(run_id) == 3
    assert H.one(db, "SELECT state FROM desk_proxy_rounds WHERE run_id=?", (run_id,))["state"] == "claiming"
    assert len([r for r in native.requests if r[0] == "POST"]) == previous_sends
    # Retryable uncertain/withheld Claude receipts are real native observations,
    # not proof of dispatch. The existing finish owner never resends them.
    for receipt_state in ("uncertain", "withheld"):
        run_id = RUN + "-" + receipt_state
        seed_run(d, run_id)
        cc = "cc-00000000-0000-4000-8000-00000000000" + ("2" if receipt_state == "uncertain" else "3")
        claim(d, run=run_id, eid=cc, mid=MID, claimant=dead_claimant(tmp_path))
        sends = []

        class Host:
            def call(self, verb, **kwargs):
                if verb == "state":
                    return {"execution_id": cc, "owner": "alive", "last_input_uuid": None,
                            "pending_message_uuids": [], "generation": 1}
                if verb == "receipt":
                    return {"message_uuid": MID, "status": receipt_state}
                sends.append(verb)
                pytest.fail("An uncertain receipt must cause neither launch nor resend")

        import oc_claude
        monkeypatch.setattr(oc_claude, "connect", lambda: Host())
        args = oc_desk.build_parser().parse_args(["ask-proxy", "--run", run_id, "--collect", "--json"])
        from memory import store as memory_store
        memory = memory_store.open_index(cfg["index_path"])
        try:
            code = oc_desk.cmd_ask_proxy(args, cfg, desk=d, db=memory, live_turns=lambda *a, **kw: [],
                caller_details=lambda: {"category": "terminal", "labels": {}, "run": None})
        finally:
            memory.close()
        assert code == 2 and sends == []
        assert H.one(db, "SELECT state FROM desk_proxy_rounds WHERE run_id=?", (run_id,))["state"] == "claiming"
    # A real OpenCode HTTP read error must have the same no-resend semantics.
    run_id = RUN + "-read-error"
    seed_run(d, run_id)
    eid2 = "ses_000000000002abcdefghijklmn"
    native.sessions[eid2], native.messages[eid2] = {"id": eid2}, {}
    claim(d, run=run_id, eid=eid2, claimant=dead_claimant(tmp_path))
    native.receipt_error = True
    previous = len([r for r in native.requests if r[0] == "POST"])
    args = oc_desk.build_parser().parse_args(["ask-proxy", "--run", run_id, "--collect", "--json"])
    memory = memory_store.open_index(cfg["index_path"])
    try:
        assert oc_desk.cmd_ask_proxy(args, cfg, desk=d, db=memory,
            caller_details=lambda: {"category": "terminal", "labels": {}, "run": None}) == 2
    finally:
        memory.close()
    assert len([r for r in native.requests if r[0] == "POST"]) == previous
    assert H.one(db, "SELECT state FROM desk_proxy_rounds WHERE run_id=?", (run_id,))["state"] == "claiming"


def followup_child(path, phase):
    with H.Store.open(path) as store:
        d = desk_for(store)
        if phase == "before commit":
            store.db.set_trace_callback(lambda sql: os._exit(74) if sql.strip().upper() == "COMMIT" else None)
        claim(d, round_num=2, mid="msg_000000000002abcdefghijklmn", mail_body="The exact second round.")
        os._exit(75)


@pytest.mark.exclusive
def test_desk_proxy_followup_atomic_mail_no_double_send_on_crash(db, tmp_path):
    d = desk_for(db)
    seed_run(d)
    claim(d)
    d.mark_proxy_dispatched(RUN, 1, proxy_session=H.E, round_input_uuid=H.I, input_receipt_state="delivered")
    answer(d)
    script = tmp_path / "followup.py"
    script.write_text(f"import sys\nsys.path.insert(0, {str(H.ROOT / 'scripts')!r})\n"
                      "from test_w6_desk_proxy import followup_child\nfollowup_child(sys.argv[1], sys.argv[2])\n",
                      encoding="utf-8")
    for phase, code in (("before commit", 74), ("after commit", 75)):
        result = subprocess.run([sys.executable, str(script), str(db.path), phase],
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == code, result.stdout + result.stderr
        rows = db.read("SELECT * FROM desk_proxy_rounds WHERE round_num=2")
        mail = db.read("SELECT * FROM msg_messages WHERE key=?", (f"desk:proxy:{RUN}:r2",))
        assert bool(rows) is (phase == "after commit") and bool(mail) is bool(rows)
    assert len(rows) == len(mail) == 1 and rows[0]["mail_key"] == mail[0]["key"]
    before = H.logical_dump(db)
    with pytest.raises(Exception) as refused:
        claim(d, round_num=2, mail_body="The exact second round.")
    assert type(refused.value).__name__ == "DeskProxyInFlight"
    assert H.logical_dump(db) == before


def test_desk_proxy_double_collect_and_sweep_abandon(db, tmp_path):
    from engine.desk import sweep
    d = desk_for(db)
    seed_run(d)
    claim(d)
    d.mark_proxy_dispatched(RUN, 1, proxy_session=H.E, round_input_uuid=H.I, input_receipt_state="accepted")
    first = answer(d)
    before = H.logical_dump(db)
    assert answer(d) == first and H.logical_dump(db) == before
    other = RUN + "-dead"
    seed_run(d, other)
    claim(d, run=other, eid="ses_000000000003abcdefghijklmn")
    sweep(db, {}, now_ms=int((H.T + 100) * 1000), proc_alive_fn=lambda *a: False,
          meta_reader=lambda sid: {"state": "ended"}, standing_fn=lambda *a, **kw: True,
          spawn_fn=lambda *a: pytest.fail("This sweep must not launch a model"))
    assert H.one(db, "SELECT state FROM desk_runs WHERE run_id=?", (other,))["state"] in ("abandoned", "failed")
    assert H.one(db, "SELECT state FROM desk_proxy_rounds WHERE run_id=?", (other,))["state"] == "abandoned"


def test_desk_explain_and_l45_use_structured_records_and_report_id(db, tmp_path, monkeypatch):
    import oc_desk
    from memory import formats, l45_files, store as memory_store
    from test_desk_explain import Reports
    from test_mem_desk import seed_ruling
    d = desk_for(db)
    seed_run(d)
    ruling = seed_ruling(d, run=RUN, outcome="to-dan", title="Typed proxy evidence")
    question = {**QUESTION, "ruling_id": ruling["id"]}
    H.need(d, "claim_proxy_round")(RUN, 1, [question], proxy_session=H.E, round_input_uuid=H.I,
         claimant=proc_witness(os.getpid()), first_prompt_text=FIRST)
    d.mark_proxy_dispatched(RUN, 1, proxy_session=H.E, round_input_uuid=H.I, input_receipt_state="delivered")
    answer(d)
    assert d.proxy_rounds(RUN, ruling_id=ruling["id"])
    monkeypatch.setattr(formats, "parse_grill_note", lambda *a, **kw: pytest.fail("A live reader parsed grill Markdown"))
    cfg = cfg_for(tmp_path, db)
    cfg["desk_reports"] = {"dock": "[ap:DOCK01]", "writer": "quick-fixture", "for": ["to-dan"]}
    reports = Reports(cfg)
    reports.install(monkeypatch)
    args = oc_desk.build_parser().parse_args(["explain", ruling["id"], "--write-report", "--json"])
    H.adapt(oc_desk.cmd_explain, args=args, cfg=cfg, desk=d,
            caller_details=lambda: {"category": "terminal", "labels": {}, "run": None})
    current = d.ruling_by_id(ruling["id"])
    assert current["report"]["id"]
    memory = memory_store.open_index(cfg["index_path"])
    try:
        document = l45_files.ruling_document(memory, current)
        assert current["report"]["id"] in json.dumps(document)
        assert current["id"] in json.dumps(document)
    finally:
        memory.close()


def test_desk_delivery_text_single_fail_closed_definition():
    from engine.desk import store
    source = Path(store.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert len([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_delivery_text"]) == 1
    with pytest.raises(ValueError, match="a delivery needs message_builder or message_text"):
        store._delivery_text({}, "DR-20261211-001")
    assert store._delivery_text({"message_text": "A complete message."}, "DR-20261211-001") == "A complete message."
