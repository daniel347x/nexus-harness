"""U01 revision 4 core contracts over private real Store, Room and Boom owners."""
from __future__ import annotations

import hashlib
import asyncio
from concurrent.futures import ThreadPoolExecutor
import inspect
import json
import os
import select
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_view_cache as cache_mod
import oc_view_research as research
import oc_view_run as view_run
from engine.prog.boom import Boom, BoomAnswerError, OperationConflictError
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.state.process import capture_witness
from engine.store import Store


PROGRAM = "[ap:CORE01]"
MIGRATED = "11111111-2222-4333-8444-555555555555"
CONFIG = {"model": "test/model", "effort": "high", "policy": cache_mod.POLICY}
NOW = 100_000.0


_SERVICE_CHILD = """
import asyncio, os, sys
from pathlib import Path
from engine.prog.boom import Boom
from engine.room import Room
from engine.state.process import capture_witness
from engine.store import Store
from oc_view_cache import Cache
from oc_view_run import _write_draft, publish_claimed_run
path, root, scratch, rid, action, event, release = sys.argv[1:]
event, release = int(event), int(release)
def signal(text):
    os.write(event, (text + "\\n").encode())
if action == "early":
    signal("early exit")
    sys.exit(17)
with Store.open(path) as store:
    boom, room = Boom(store), Room(store)
    witness = capture_witness(os.getpid())
    claim = boom.claim_run(rid, witness)
    assert claim["status"] == "claimed", claim
    cache = Cache(claim["run"]["program_uuid"], root=Path(root), scratch=Path(scratch))
    if action == "question":
        signal("question held")
        assert os.read(release, 1)
        assert boom.finish_no_generation(rid, owner_witness=witness)["applied"]
    elif action == "crash":
        with (Path(root) / "native-generation-count.txt").open("a") as count:
            count.write("One controlled native generation\\n")
            count.flush()
            os.fsync(count.fileno())
        draft, sha = _write_draft(Path(scratch) / rid, {
            "status": "ready", "text": "Retained standing generation",
            "model": None, "effort": None, "at": 100_001.0,
        }, {"coverage": {"status": "complete"}})
        assert boom.record_stage(rid, owner_witness=witness, state="generated",
            writer_state="completed", generation_path=draft, generation_sha256=sha)["applied"]
        signal("generation retained")
        sys.exit(19)
    elif action == "recover":
        assert claim["form"] == "recover_publish"
        result = asyncio.run(publish_claimed_run(
            rid, witness, cache=cache, boom=boom, room=room))
        assert result["state"] == "ready", result
        signal("publication recovered")
    else:
        body, sha = cache.write_body_blob(rid, "Standing completed while the question is held")
        assert boom.publish_account(rid, owner_witness=witness,
            body_path=body, body_sha256=sha)["published"]
        signal("standing published")
"""


class _ServiceCase:
    """Real children and real Store owners; pipes control only external work and observations."""
    def __init__(self, tmp_path, monkeypatch):
        import engine.prog.boom as owner

        tmp_path.mkdir(parents=True, exist_ok=True)
        self.path, self.root, self.scratch = tmp_path / "engine.sqlite3", tmp_path / "content", tmp_path / "scratch"
        self.root.mkdir()
        self.store = Store.open(self.path, create=True)
        Boom.ensure(self.store)
        self.boom = Boom(self.store)
        self.boom.register_program(MIGRATED, PROGRAM)
        self.room = Room(self.store)
        self.event_r, self.event_w = os.pipe()
        self.release_r, self.release_w = os.pipe()
        self.released = False
        self.actions, self.counts, self.children = {}, {}, []
        self.messages = []
        self.pool, self.future = ThreadPoolExecutor(max_workers=1), None
        self.maintenance = threading.Event()
        self.question_held = threading.Event()
        self.config = tmp_path / "boom.json"
        self.config.write_text('{"boom_detail_retention_s":86400}')
        original = self.boom.drop_expired_details

        def maintain(**kwargs):
            result = original(**kwargs)
            if self.question_held.is_set():
                self.maintenance.set()
            return result

        monkeypatch.setattr(self.boom, "drop_expired_details", maintain)
        monkeypatch.setattr(owner, "MAINTENANCE_SECONDS", 0.05, raising=False)

    def enqueue(self, rid, *, standing, at, identity=(MIGRATED, PROGRAM)):
        return self.boom.enqueue_run(
            program_uuid=identity[0], program=identity[1], account_key=rid, is_standing=standing,
            mode="summary" if standing else "tools", kind="full", config_model="test/model",
            config_effort="high", config_policy="test policy", run_id=rid, now=at,
        )

    def spawn(self, cmd):
        rid = cmd[-1]
        self.counts[rid] = self.counts.get(rid, 0) + 1
        action = self.actions[rid]
        row = Boom.read_run(self.store, rid)
        if action == "crash" and row["state"] == "failed":
            action = "recover"
        if action == "early":
            assert self.counts[rid] == 1, "The same unadvanced run/form was spawned again"
        child = subprocess.Popen(
            [sys.executable, "-c", _SERVICE_CHILD, str(self.path), str(self.root), str(self.scratch),
             rid, action, str(self.event_w), str(self.release_r)],
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)},
            stdin=subprocess.DEVNULL, pass_fds=(self.event_w, self.release_r),
        )
        self.children.append(child)
        return child

    def start(self):
        self.future = self.pool.submit(
            self.boom.drive_step, config_path=self.config, worker_runner=self.spawn,
            root=self.root, scratch=self.scratch,
        )

    def observe(self, message, timeout=5):
        deadline = time.monotonic() + timeout
        while message not in self.messages:
            ready, _, _ = select.select([self.event_r], [], [], max(0, deadline - time.monotonic()))
            assert ready, f"Did not observe {message}"
            self.messages.extend(os.read(self.event_r, 4096).decode().splitlines())

    def release(self):
        if not self.released:
            os.write(self.release_w, b"x")
            self.released = True

    def close(self):
        self.release()
        try:
            if self.future is not None:
                try:
                    self.future.result(timeout=10)
                except TimeoutError:
                    for child in self.children:
                        if child.poll() is None:
                            child.terminate()
                    self.future.result(timeout=10)
                except AssertionError:
                    pass  # A deliberately mutated control may fail its repeated-spawn assertion.
        finally:
            self.pool.shutdown()
            for child in self.children:
                assert child.returncode is not None, "An actual child was not awaited"
            for fd in (self.event_r, self.event_w, self.release_r, self.release_w):
                os.close(fd)
            self.store.close()


def _mutate_drive(monkeypatch, old, new):
    """A labelled failing control, not an alternate production implementation."""
    import engine.prog.boom as owner

    source = textwrap.dedent(inspect.getsource(Boom.drive_step))
    assert old in source
    namespace = dict(owner.__dict__)
    exec(compile(source.replace(old, new, 1), "<controlled service mutation>", "exec"), namespace)
    monkeypatch.setattr(Boom, "drive_step", namespace["drive_step"])


def test_stalled_question_does_not_block_new_standing_or_cleanup(tmp_path, monkeypatch):
    case = _ServiceCase(tmp_path / "overlap", monkeypatch)
    try:
        case.actions = {"question": "question", "standing": "standing"}
        case.enqueue("question", standing=False, at=NOW)
        case.start()
        case.observe("question held")
        case.question_held.set()
        # This enqueue occurs after the question child is actually holding its pipe.
        case.enqueue("standing", standing=True, at=NOW + 1)
        case.observe("standing published")
        assert not case.released and not case.future.done()
        assert case.maintenance.wait(5)
        assert case.room.boom_run("standing")["data"]["publication_state"] == "published"
        case.release()
        result = case.future.result(timeout=10)
        assert result["ok"] and len(result["workers"]) == 2
        assert all(row["returncode"] == 0 for row in result["workers"])
    finally:
        case.close()
    _early_exit_progress(tmp_path / "early", monkeypatch)
    with monkeypatch.context() as control:
        _mutate_drive(control, "attempted.add((rid, form))", "pass")
        with pytest.raises(AssertionError, match="same unadvanced run/form"):
            _early_exit_progress(tmp_path / "guard control", control)


def _early_exit_progress(path, monkeypatch, *, recovery=False):
    case = _ServiceCase(path, monkeypatch)
    try:
        case.actions = {"early": "early", "next": "standing"}
        case.enqueue("early", standing=True, at=NOW)
        other = ("22222222-2222-4333-8444-555555555555", "[ap:NEXT01]")
        case.boom.register_program(*other)
        case.enqueue("next", standing=True, at=NOW + 1, identity=other)
        if recovery:
            witness = capture_witness(os.getpid())
            assert case.boom.claim_run("early", witness)["status"] == "claimed"
            assert case.boom.record_stage(
                "early", owner_witness=witness, state="generated", writer_state="completed",
                generation_path=str(path / "retained draft"), generation_sha256="a" * 64,
            )["applied"]
            assert case.boom.fail_run(
                "early", owner_witness=witness, failed_stage="owner",
                error_code="owner_died", error_detail="Controlled retained generation",
            )["applied"]
        case.start()
        result = case.future.result(timeout=10)
        assert not result["ok"] and "exited 17" in result["errors"][0]
        assert case.counts == {"early": 1, "next": 1}
        unchanged = case.room.boom_run("early")["data"]
        assert unchanged["state"] == ("failed" if recovery else "queued")
        if not recovery:
            assert unchanged["owner_pid"] is None
        assert result["workers"][0]["form"] == ("recover_publish" if recovery else "execute")
        assert case.room.boom_run("next")["data"]["publication_state"] == "published"
        assert result["detail_retention"] is not None
    finally:
        case.close()


def test_owner_and_publication_recovery_keep_existing_fences(tmp_path, monkeypatch):
    def scenario(path, patcher):
        case = _ServiceCase(path, patcher)
        try:
            case.actions = {"question": "question", "standing": "crash"}
            case.enqueue("question", standing=False, at=NOW)
            case.start()
            case.observe("question held")
            case.enqueue("standing", standing=True, at=NOW + 1)
            case.observe("generation retained")
            case.observe("publication recovered", timeout=2)
            assert not case.released and not case.future.done()
            run = case.room.boom_run("standing")["data"]
            assert run["publication_state"] == "published" and run["writer_state"] == "completed"
            assert case.counts["standing"] == 2
            assert (case.root / "native-generation-count.txt").read_text().splitlines() == [
                "One controlled native generation",
            ]
            case.release()
            result = case.future.result(timeout=10)
            assert result["failed_dead_owners"] == ["standing"]
            assert [w["form"] for w in result["workers"] if w["run_id"] == "standing"] == [
                "execute", "recover_publish",
            ]
            assert any("exited 19" in error for error in result["errors"])
        finally:
            case.close()

    scenario(tmp_path / "recovery", monkeypatch)
    _early_exit_progress(tmp_path / "unadvanced recovery", monkeypatch, recovery=True)
    with monkeypatch.context() as control:
        # Reconcile only at initial entry and final drain, not while another lane is live.
        import engine.prog.boom as owner
        source = textwrap.dedent(inspect.getsource(Boom.drive_step))
        source = source.replace("                while True:\n", "                reconcile()\n                while True:\n", 1)
        source = source.replace("                    reconcile()\n", "                    pass\n", 1)
        namespace = dict(owner.__dict__)
        exec(compile(source, "<controlled reconciliation mutation>", "exec"), namespace)
        control.setattr(Boom, "drive_step", namespace["drive_step"])
        with pytest.raises(AssertionError, match="Did not observe publication recovered"):
            scenario(tmp_path / "reconciliation control", control)


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in ("OPENCODE_SESSION_ID", "CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID"):
        monkeypatch.delenv(name, raising=False)
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session and Room.program read the real purge schema.
    purge_schema.ensure(store)
    Boom.ensure(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, lifecycle, excluded_families, started_at) "
            "VALUES (?, 'full', 'Private Boom program', 'open', '[]', ?)",
            (PROGRAM, NOW - 1000),
        )
        tx.execute(
            # [ap:40QKKD] rev 5 §2.2: socket resolution uses Room.running_sessions.
            "INSERT INTO sessions(id, engine, role, program, socket, started_at, holds_seat, covered_seq, close_on_done, live_state) "
            "VALUES ('ses_boom_caller', 'opencode', 'worker', ?, '[ap:SOCK01]', ?, 0, 0, 0, 'running')",
            (PROGRAM, NOW - 100),
        )
    boom = Boom(store, clock=lambda: NOW)
    room = Room(store, clock=lambda: NOW)
    monkeypatch.setattr(
        Store, "reader", classmethod(lambda *a, **k: pytest.fail("A caller bypassed the injected real Room")),
    )
    cache = cache_mod.Cache(PROGRAM.lower(), root=tmp_path / "content", scratch=tmp_path / "scratch")
    yield SimpleNamespace(store=store, boom=boom, room=room, cache=cache, tmp=tmp_path)
    store.close()


def request(world, *, hint=None, now=NOW, row=None, **kwargs):
    return view_run.request(
        world.cache,
        key=cache_mod.account_key(world.cache.program_uuid, hint),
        configuration=CONFIG if hint is None else {"mode": "tools", "policy": cache_mod.POLICY},
        row=row or {"handle": PROGRAM, "title": "Private Boom program"},
        hint=hint,
        mode="summary" if hint is None else "tools",
        now=now,
        room=world.room,
        boom=world.boom,
        **kwargs,
    )


def publish(world, run, text, *, at=NOW, record=None):
    rid = run["runId"]
    witness = capture_witness(__import__("os").getpid())
    assert world.boom.claim_run(rid, witness)["status"] == "claimed"
    body, sha = world.cache.write_body_blob(rid, text)
    if record is not None:
        world.cache.save_question({
            "v": 1, "runId": record, "key": run["key"], "question": run["hint"],
            "answer": text, "askedAt": at - 1, "answeredAt": at, "nodes": [],
            "answerSha256": hashlib.sha256(text.encode()).hexdigest(), "partial": False,
        })
    assert world.boom.publish_account(
        rid, owner_witness=witness, body_path=body, body_sha256=sha, record_id=record,
        published_model=CONFIG["model"] if run["mode"] == "summary" else "tools",
        published_effort=CONFIG["effort"] if run["mode"] == "summary" else "tools",
        published_policy=cache_mod.POLICY, now=at,
    )["published"]


def test_saved_answers_survive_cache_and_pipeline_cleanup(world, monkeypatch):
    import asyncio

    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_boom_caller")
    standing = request(world)
    publish(world, standing, "Standing account stays separate")

    def publish_draft(run, text, at):
        witness = capture_witness(os.getpid())
        assert world.boom.claim_run(run["runId"], witness)["status"] == "claimed"
        draft, sha = view_run._write_draft(
            world.cache.scratch / run["runId"],
            {"status": "ready", "text": text, "at": at, "model": None, "effort": None},
            {"coverage": {"status": "complete"}},
        )
        assert world.boom.record_stage(
            run["runId"], owner_witness=witness, state="generated", writer_state="completed",
            generation_path=draft, generation_sha256=sha,
        )["applied"]
        result = asyncio.run(view_run.publish_claimed_run(
            run["runId"], witness, cache=world.cache, boom=world.boom,
            room=world.room, clock=lambda: at,
        ))
        assert result["state"] == "ready"

    first = request(world, hint="Same words")
    publish_draft(first, "First exact answer", NOW)
    second = request(world, hint="Same words", refresh=True, now=NOW + 2)
    publish_draft(second, "Second exact answer", NOW + 3)
    assert first["key"] == second["key"] and first["runId"] != second["runId"]
    assert request(world, hint="Same words", now=NOW + 10)["runId"] == second["runId"]
    for run, text in ((first, "First exact answer"), (second, "Second exact answer")):
        reply = world.room.boom_answer(PROGRAM, run["runId"], root=world.cache.root)
        assert reply["ok"] and reply["data"]["record"]["answer"] == text
        assert reply["data"]["effective_record_id"] == run["runId"]

    class FilingTransport:
        def __init__(self):
            self.notes = {}
            self.captures = []

        async def call(self, family, verb, params):
            if (family, verb) == ("anchor", "point.capture"):
                assert params["ap_id"] == "auto"
                self.captures.append(dict(params))
                self.notes["[ap:FILED1]"] = params["content"]
                return {"ap_id": "[ap:FILED1]"}
            assert (family, verb) == ("node", "read")
            Path(params["output_file"]).write_text(self.notes[params["node_handle"]], encoding="utf-8")
            return {"success": True}

    transport = FilingTransport()
    for _ in range(2):
        filed = asyncio.run(view_run.keep_answer(
            world.cache, first["runId"], ["[ap:DEST01]"], wf=transport, room=world.room,
        ))
        assert filed[0]["ok"]
    assert len(transport.captures) == 1
    assert "First exact answer" in transport.captures[0]["content"]
    nodes = world.cache.load_question(first["runId"])["nodes"]
    assert nodes == [{"parent": "[ap:DEST01]", "ap": "[ap:FILED1]"}]

    world.boom._root, world.boom._scratch = world.cache.root, world.cache.scratch
    world.boom.sweep_idle_blobs(now=NOW + 8 * 86400)
    reclaimed = world.boom.reclaim_step(root=world.cache.root, scratch=world.cache.scratch, now=NOW + 8 * 86400)
    assert reclaimed["ok"] and reclaimed["reclaimed"] >= 1
    world.boom.prune_runs_step(now=NOW + 31 * 86400)
    assert world.room.boom_run(first["runId"])["error"]["code"] == "not_found"
    for program in (PROGRAM, None):
        reply = world.room.boom_answer(program, first["runId"], root=world.cache.root)
        assert reply["ok"] and reply["data"]["record"]["answer"] == "First exact answer"
        assert reply["data"]["record"]["nodes"] == nodes
        assert reply["data"]["run_row"] is None and reply["data"]["account_row"] is None
    assert world.room.boom(PROGRAM, body=True)["data"]["body"] == "Standing account stays separate"
    assert {r["answer"] for r in world.cache.questions()} == {"First exact answer", "Second exact answer"}
    old = world.cache.question_path(first["runId"])
    raw = json.loads(old.read_text())
    raw["answer"] = "Corrupted answer"
    old.write_text(json.dumps(raw))
    assert world.room.boom_answer(PROGRAM, first["runId"], root=world.cache.root)["error"]["code"] == "question_sha_mismatch"
    old.write_text("{")
    assert world.room.boom_answer(PROGRAM, first["runId"], root=world.cache.root)["error"]["code"] == "blob_corrupt"
    old.unlink()
    assert world.room.boom_answer(PROGRAM, first["runId"], root=world.cache.root)["error"]["code"] == "boom_answer_not_found"


@pytest.mark.parametrize("confirmed_model", [True, False])
def test_standing_executor_calls_the_real_shared_writer(tmp_path, monkeypatch, confirmed_model):
    """Joined T6: actual collector, summary, writer, dispatcher and Host/Core; only transport is controlled."""
    _standing_writer_case(tmp_path, monkeypatch, confirmed_model)


@pytest.mark.parametrize("confirmed_model", [True, False])
def test_standing_executor_keeps_unreported_usage_unknown(tmp_path, monkeypatch, confirmed_model):
    """Missing native result usage stays unknown even when the assistant frame reports tokens."""
    _standing_writer_case(tmp_path, monkeypatch, confirmed_model, omit_result_usage=True)


def _standing_writer_case(tmp_path, monkeypatch, confirmed_model, *, omit_result_usage=False):
    import functools
    import importlib.util
    import oc_view_summary as summary
    from test_oc_view_story import FakeWF, node, root

    fixture_path = Path(__file__).resolve().parents[1] / "transcription-pane" / "tests" / "test_note_writer.py"
    spec = importlib.util.spec_from_file_location("boom_native_writer_fixtures", fixture_path)
    owners = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owners)
    config = owners._stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(owners.workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing.json")
    monkeypatch.setattr(owners.identity, "attested_unit", lambda environ=None: ("job", "oc-boom"))
    monkeypatch.setattr(
        owners.identity, "attested_peer_unit", lambda _peer, **kwargs: ("job", "oc-boom"),
    )
    # Use G2's actual job declaration, never a private expanded grant.
    ownership = owners.identity.DEFAULT_OWNERSHIP_CONFIG.read_text(encoding="utf-8")
    job = ownership.split('id = "job:oc-boom"', 1)[1].split("[[", 1)[0]
    assert '"scheduled_start"' in job and '"close"' in job
    store = owners._open_full_engine(tmp_path)
    Boom.ensure(store)
    room, boom = Room(store), Boom(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, lifecycle, skyview, excluded_families, started_at) "
            "VALUES (?, 'full', 'Private standing program', 'open', '[ap:SKY001]', '[]', ?)", (PROGRAM, NOW),
        )
    record_file = tmp_path / "native-record.json"
    script = owners._write_fake_writer_cli(
        tmp_path, omit_get_settings_model=not confirmed_model, record_file=record_file,
    )
    if omit_result_usage:
        source = script.read_text(encoding="utf-8")
        result_usage = '\n            "usage": {"input_tokens": 120, "output_tokens": 45},\n'
        assert source.count(result_usage) == 1
        script.write_text(source.replace(result_usage, "\n", 1), encoding="utf-8")
    builder_calls = []
    host = owners.host_mod.Host(
        root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=store,
        auth_reader=owners._writer_auth_reader, bound_usage_reader=owners._writer_bound_usage_reader,
        f1_config_path=config,
        launch_builder=owners._real_build_with_fake_cli(script, seen_builder_kwargs=builder_calls),
    )
    connection = owners._SocketpairHostConnection(host)
    native = owners.note_writer
    actual_start = native.admitted_start
    monkeypatch.setattr(native, "admitted_start", functools.partial(
        actual_start, store=store, room=room, host=connection, env={}, cwd=str(tmp_path),
        catalog=owners.oc_seat.load_provider_catalog(),
    ))
    packet_root = root()
    packet_root["name"] = f"{PROGRAM} Private standing program"
    protected = "Whole protected core.\n" * 65_000 + "END OF WHOLE PROTECTED CORE"
    wf = FakeWF([packet_root, node(2, "SKY001", "SkyView", protected)])
    cache = cache_mod.Cache(PROGRAM.lower(), root=tmp_path / "content", scratch=tmp_path / "scratch")
    try:
        row = boom.enqueue_run(
            program_uuid=PROGRAM.lower(), program=PROGRAM,
            account_key=cache_mod.account_key(PROGRAM.lower(), None), is_standing=True,
            mode="summary", kind="full", config_model=owners.CLAUDE_46, config_effort="high",
            config_policy=cache_mod.POLICY,
            detail={"json": True, "target": PROGRAM, "row": {
                "handle": PROGRAM, "title": "Private standing program", "card": None, "members": [],
                "conductors": [], "state": "Private controlled execution",
            }},
        )["run"]
        witness = capture_witness(os.getpid())
        assert boom.claim_run(row["run_id"], witness)["status"] == "claimed"
        result = asyncio.run(view_run.execute_claimed_run(
            row["run_id"], witness, cache=cache, wf=wf, boom=boom, room=room,
        ))
        assert result["state"] == "ready", result.get("error")
        assert len(connection.calls) == len(builder_calls) == 1
        verb, rpc = connection.calls[0]
        assert verb == "launch" and rpc["attested_job_start"] is True
        assert rpc["system_prompt"] == summary.SYSTEM
        assert rpc["program"] is None and rpc["parent"] is None and rpc.get("app_act") is None
        user = rpc["one_shot_user"]
        assert protected in user and len(user) > 1_200_000
        child = json.loads(record_file.read_text())
        assert [m["message"]["content"] for m in child["received"] if m.get("type") == "user"] == [user]
        account = room.boom(PROGRAM, body=True)["data"]
        assert account["body"] == "Refined note text."
        assert account["account"]["published_model"] == (owners.CLAUDE_46 if confirmed_model else None)
        run = room.boom_run(row["run_id"])["data"]
        usage = run["detail"]["usage"]["sealed"]["usage"]
        assert usage == {
            "input_tokens": None if omit_result_usage else 120,
            "output_tokens": None if omit_result_usage else 45,
            "cache_read_input_tokens": None,
            "cache_creation_input_tokens": None,
        }
        if omit_result_usage:
            assert run["writer_kind"] == "sealed_claude" and run["actual_tokens"] is None
        else:
            assert run["writer_kind"] == "sealed_claude" and run["actual_tokens"] == 120
        assert "actual_tokens" not in run["detail"]
        assert run["writer_model"] == (owners.CLAUDE_46 if confirmed_model else None)
        sessions = store.read("SELECT * FROM sessions WHERE started_by_job='job:oc-boom'")
        # [ap:40QKKD] rev 5 §§2.1, 2.2, 4.1: the job's writer is act-stopped, not close-flagged.
        assert len(sessions) == 1 and sessions[0]["live_state"] == "stopped"
        assert room.session(sessions[0]["id"], live=False)["data"]["ended_by_act"] is True
        assert sessions[0]["drained_generation"] == 1 and sessions[0]["app_act"] is None
    finally:
        host.close_stores()
        store.close()


@pytest.mark.parametrize("standing", [True, False])
def test_service_worker_entry_reaches_controlled_packet(tmp_path, standing):
    """Real claim and executor in both lanes; stop at the controlled packet boundary."""
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        Boom.ensure(store)
        boom, room = Boom(store), Room(store)
        boom.register_program(MIGRATED, PROGRAM)
        cache = cache_mod.Cache(MIGRATED, root=tmp_path / "content", scratch=tmp_path / "scratch")
        run_id = "standing-entry" if standing else "question-entry"
        boom.enqueue_run(
            program_uuid=MIGRATED, program=PROGRAM, account_key=run_id,
            is_standing=standing, mode="summary" if standing else "tools", kind="full",
            config_model="test/model", config_effort="high", config_policy="Private entry policy",
            run_id=run_id,
            detail={
                "json": True, "target": PROGRAM, "title": "Private service entry",
                "hint": None if standing else "Private question",
                "row": {"card": None, "members": []},
                "asker": {"kind": "worker", "session": "ses_private"},
            },
        )
        witness = capture_witness(os.getpid())
        current = {"text": "", "messages": [], "errors": []}
        calls = []

        class NoLiveWorkflowy:
            async def call(self, family, verb, params):
                pytest.fail("The service-entry check must not call live Workflowy")

        wf = NoLiveWorkflowy()

        async def controlled_packet(target, *, wf, card, sessions, current, earlier_records, room,
                                    soft_target=None):
            observed = room.boom_run(run_id)["data"]
            assert target == PROGRAM and wf is transport and room is private_room
            assert card is None and sessions == [] and current is current_material
            assert earlier_records is True
            assert observed["state"] == "gathering" and observed["is_standing"] is standing
            assert observed["owner_pid"] == witness["pid"]
            assert str(observed["owner_start"]) == str(witness["pid_start"])
            assert observed["owner_boot_id"] == witness["boot_id"]
            calls.append("Packet boundary reached")
            raise RuntimeError("Controlled packet boundary reached")

        transport, private_room, current_material = wf, room, current
        outcome = view_run.claim_and_run(
            run_id, boom=boom, room=room, cache=cache, witness=witness,
            wf=wf, gather=controlled_packet, current_reader=lambda row: current,
        )
        assert calls == ["Packet boundary reached"]
        assert outcome["status"] == "claimed" and outcome["form"] == "execute"
        assert outcome["exit_code"] == 1
        assert outcome["run"]["state"] == "failed"
        assert outcome["run"]["error"] == "Controlled packet boundary reached"
        observed = room.boom_run(run_id)["data"]
        assert observed["state"] == "failed" and observed["owner_pid"] == witness["pid"]
        assert (observed["config_model"], observed["config_effort"], observed["config_policy"]) == (
            "test/model", "high", "Private entry policy",
        )
        repeated = view_run.claim_and_run(
            run_id, boom=boom, room=room, cache=cache, witness=witness,
        )
        assert repeated["status"] == "not_claimable" and repeated["exit_code"] == 0
        assert calls == ["Packet boundary reached"]
        for function in (view_run.claim_and_run, view_run.execute_claimed_run):
            parameters = inspect.signature(function).parameters
            assert not ({"researcher", "writer", "quota"} & parameters.keys())
            assert all(p.kind is not inspect.Parameter.VAR_KEYWORD for p in parameters.values())


def test_core_only_and_migrated_identity(world):
    assert view_run.canonical_program(PROGRAM, room=world.room) == PROGRAM.lower()
    assert research.resolve_boom_scope(PROGRAM, room=world.room).program == PROGRAM
    assert world.room.resolve_boom_program(PROGRAM)["error"]["code"] == "not_found"
    queued = request(world)
    assert queued["program"] == PROGRAM.lower()
    assert world.room.resolve_boom_program(PROGRAM)["data"]["program_uuid"] == PROGRAM.lower()
    aliases = [r["alias_norm"] for r in world.store.read("SELECT * FROM prog_boom_aliases")]
    assert PROGRAM.lower() in aliases and "[ap:core" not in aliases
    with pytest.raises(research.ScopeError, match="unknown_target_program"):
        view_run.canonical_program("[ap:UNKNOWN]", room=world.room)
    with world.store.write("prog") as tx:
        tx.execute("DELETE FROM prog_boom_accounts")
        tx.execute("DELETE FROM prog_boom_runs")
        tx.execute("DELETE FROM prog_boom_aliases")
        tx.execute("DELETE FROM prog_boom_programs")
    world.boom.register_program(MIGRATED, PROGRAM)
    assert view_run.canonical_program(PROGRAM, room=world.room) == MIGRATED
    assert view_run.canonical_program(MIGRATED[:8], room=world.room) == MIGRATED


def test_resolution_is_read_only_and_registration_is_atomic(world):
    before = world.store.read("SELECT total_changes() AS n")[0]["n"]
    assert view_run.canonical_program(PROGRAM, room=world.room) == PROGRAM.lower()
    assert research.resolve_boom_scope("[ap:SOCK01]", room=world.room).program == PROGRAM
    assert research.resolve_boom_scope("ses_boom_caller", room=world.room).program == PROGRAM
    assert world.store.read("SELECT total_changes() AS n")[0]["n"] == before
    with world.store.write("prog") as tx:
        tx.execute(
            "CREATE TRIGGER prog_reject_boom_enqueue BEFORE INSERT ON prog_boom_runs "
            "BEGIN SELECT RAISE(ABORT, 'controlled enqueue failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="controlled enqueue failure"):
        request(world)
    assert world.store.read("SELECT * FROM prog_boom_programs") == []
    assert world.store.read("SELECT * FROM prog_boom_aliases") == []
    assert world.store.read("SELECT * FROM prog_boom_accounts") == []


def test_question_queues_under_its_own_key_without_selection(world, monkeypatch):
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_boom_caller")
    for symbol in ("follow_up", "question_base"):
        if hasattr(view_run, symbol):
            monkeypatch.setattr(view_run, symbol, lambda *a, **k: pytest.fail("Pre-queue selection ran"))
    hint = "Case  A\r\nUnicode \u2028 value\r\n"
    normalized = "Case  A\nUnicode \u2028 value"
    key = hashlib.sha256(json.dumps(
        [PROGRAM.lower(), normalized], ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()
    assert cache_mod.account_key(PROGRAM.lower(), hint) == key
    queued = request(world, hint=hint)
    assert queued["key"] == key and queued["kind"] == "full"
    raw = world.room.boom_run(queued["runId"])["data"]
    assert raw["state"] == "queued" and raw["owner_pid"] is None
    assert raw["detail"]["hint"] == normalized
    publish(world, {**queued, "hint": normalized}, "Exact saved answer", record=queued["runId"])
    assert request(world, hint=hint, now=NOW + 100)["runId"] == queued["runId"]
    assert request(world, hint=hint, now=NOW + 3601)["runId"] != queued["runId"]


def test_repeat_request_reports_the_real_active_run(world, monkeypatch):
    first = request(world)
    assert request(world)["runId"] == first["runId"]
    assert len(world.store.read("SELECT * FROM prog_boom_runs")) == 1
    publish(world, first, "First body")
    cached = request(world, operation_id="operation-one")
    assert cached["runId"] == first["runId"]
    second = request(world, now=NOW + 4000, refresh=True)
    publish(world, second, "Second body", at=NOW + 4001)
    assert request(world, operation_id="operation-one")["runId"] == first["runId"]
    assert request(world, operation_id="operation-two")["runId"] == second["runId"]
    with pytest.raises(OperationConflictError):
        view_run.request(
            world.cache, key=cache_mod.account_key(PROGRAM.lower(), None),
            configuration={**CONFIG, "effort": "low"},
            row={"handle": PROGRAM}, operation_id="operation-one",
            room=world.room, boom=world.boom, now=NOW + 4002,
        )
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_boom_caller")
    question = request(world, hint="A different question")
    row = SimpleNamespace(
        handle=PROGRAM, title="Private Boom program", card=None, lead=None, number=None,
        group="finished", reason="Controlled observation", busy=[],
        entry=SimpleNamespace(conductors=[], members=[], leads=[], numbers={}),
    )
    monkeypatch.setattr(view_run, "_tenures", lambda *a, **k: [])
    observed = view_run.observe(
        row, SimpleNamespace(source_status={}), model=CONFIG["model"], effort=CONFIG["effort"],
        hint="A different question",
        now=NOW + 4002, cache=world.cache, room=world.room, boom=world.boom,
        live_reader=lambda *a, **k: {"text": "", "messages": []},
    )
    assert observed["update"]["runId"] == question["runId"]
    assert observed["cache"]["focusMatched"] is False
    assert "Showing the standing account" in observed["text"] and "Second body" in observed["text"]
    failed = request(world, now=NOW + 8000, refresh=True)
    witness = capture_witness(__import__("os").getpid())
    assert world.boom.claim_run(failed["runId"], witness)["status"] == "claimed"
    assert world.boom.fail_run(
        failed["runId"], owner_witness=witness, failed_stage="writer",
        error_code="controlled_writer_failure", error_detail="Controlled writer failure",
        now=NOW + 8001,
    )["status"] == "ok"
    assert request(world, now=NOW + 8002)["runId"] == failed["runId"]
    retry = request(world, now=NOW + 8002, refresh=True)
    assert retry["runId"] != failed["runId"]
    assert world.boom.claim_run(retry["runId"], witness)["status"] == "claimed"
    assert world.boom.record_stage(
        retry["runId"], owner_witness=witness, writer_state="completed",
        generation_path=str(world.tmp / "retained-draft.json"), generation_sha256="a" * 64,
    )["status"] == "ok"
    assert world.boom.fail_run(
        retry["runId"], owner_witness=witness, failed_stage="publication",
        error_code="controlled_publication_failure", error_detail="Controlled publication failure",
        now=NOW + 8003, set_cooldown=False,
    )["status"] == "ok"
    for index in range(55):
        noise = world.boom.enqueue_run(
            program_uuid=world.cache.program_uuid, program=PROGRAM,
            account_key=f"unrelated-{index}", is_standing=False, mode="tools", kind="full",
            config_model="tools", config_effort="tools", config_policy=cache_mod.POLICY,
            now=NOW + 9000 + index,
        )["run"]["run_id"]
        world.boom.cancel_run(noise, reason="Controlled unrelated history")
    count = len(world.store.read("SELECT * FROM prog_boom_runs"))
    assert request(world, now=NOW + 10000, operation_id="recover-operation")["runId"] == retry["runId"]
    assert len(world.store.read("SELECT * FROM prog_boom_runs")) == count


def test_real_room_reader_matrix(world, monkeypatch):
    verify = Boom.verify_and_load_answer

    def verify_off_snapshot(meta, **kwargs):
        assert not world.store.db.in_transaction
        return verify(meta, **kwargs)

    monkeypatch.setattr(Boom, "verify_and_load_answer", staticmethod(verify_off_snapshot))
    first = request(world)
    publish(world, first, "Standing body")
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_boom_caller")
    question = request(world, hint="Question text")
    publish(world, question, "Question answer", record=question["runId"])
    standing = world.room.boom(PROGRAM, body=True)["data"]
    assert standing["body"] == "Standing body" and standing["account"]["is_standing"] == 1
    keyed = world.room.boom(PROGRAM, account_key=question["key"], include_runs=True)["data"]
    assert keyed["account"]["is_standing"] == 0 and keyed["latest_run"]["run_id"] == question["runId"]
    assert all(r["account_key"] == question["key"] for r in keyed["runs"])
    missing = world.room.boom(PROGRAM, account_key="absent")["data"]
    assert missing["account"] is None and missing["latest_run"] is None
    assert missing["retry_eligibility"] is None
    monkeypatch.setattr(cache_mod, "ROOT", world.cache.root)
    checked = world.room.boom(PROGRAM, account_key=question["key"], body=True)["data"]
    assert checked["answer"]["record"]["answer"] == "Question answer" and "body" not in checked
    record = world.cache.load_question(question["runId"])
    record["partial"] = True
    world.cache.save_question(record)
    with world.store.write("prog") as tx:
        tx.execute("UPDATE prog_boom_accounts SET is_partial=1 WHERE account_key=?", (question["key"],))
    partial = world.room.boom(PROGRAM, account_key=question["key"], body=True)["data"]
    assert partial["account"]["is_partial"] == 1 and partial["answer"]["record"]["partial"] is True
    with world.store.write("prog") as tx:
        tx.execute(
            "UPDATE prog_boom_accounts SET retry_eligible_at = ? WHERE account_key = ?",
            (NOW + 1000, question["key"]),
        )
        tx.execute(
            "UPDATE prog_boom_runs SET retry_eligible_at = NULL WHERE run_id = ?", (question["runId"],),
        )
    keyed = world.room.boom(PROGRAM, account_key=question["key"])["data"]
    assert keyed["retry_eligibility"]["retry_eligible_at"] == NOW + 1000
    path = world.cache.question_path(question["runId"])
    path.unlink()
    missing_content = world.room.boom(PROGRAM, account_key=question["key"], body=True)
    assert not missing_content["ok"] and missing_content["error"]["code"] == "blob_missing"
    path.write_text("not valid JSON")
    corrupt = world.room.boom(PROGRAM, account_key=question["key"], body=True)
    assert not corrupt["ok"] and corrupt["error"]["code"] == "blob_corrupt"
    _real_view_consumers(world, monkeypatch)
    # An actual account row, not a newer historical run, owns its publication and retry facts.
    with world.store.write("prog") as tx:
        tx.execute(
            "UPDATE prog_boom_accounts SET published_run_id=NULL, published_at=NULL, retry_eligible_at=? "
            "WHERE account_key=?", (NOW + 2000, question["key"]),
        )
    unpublished = world.room.boom(PROGRAM, account_key=question["key"], body=True)["data"]
    assert unpublished["account"]["published_run_id"] is None and unpublished["latest_run"]["state"] == "ready"
    assert "answer" not in unpublished and unpublished["retry_eligibility"]["retry_eligible_at"] == NOW + 2000
    empty = Store.memory()
    try:
        no_schema = Room(empty).boom(PROGRAM)
        assert not no_schema["ok"] and no_schema["error"]["code"] == "unknown_coverage"
    finally:
        empty.close()


def _real_view_consumers(world, monkeypatch):
    import asyncio
    import os
    import engine.room as room_mod
    import oc_view
    import oc_view_find
    import oc_view_now as now_mod
    import oc_view_reports
    import oc_view_sources
    import oc_view_story
    from engine.mark.schema import ensure as mark_ensure
    from engine.prog.cards import CardsStore
    from engine.prog.reports import ReportsStore

    CardsStore(world.store)
    reports = ReportsStore(world.store)
    mark_ensure(world.store)
    witness = capture_witness(os.getpid())
    states = {"cc-live": "running", "cc-idle": "idle", "cc-action": "waiting (requires action)"}
    # These are native observations only; every managed row and Room query remains real.
    monkeypatch.setattr(room_mod, "_read_claude_turn", lambda row, process: states.get(row["id"], "idle"))
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(room_mod, "_read_opencode_live_state", lambda *a, **k: {})
    with world.store.write("state") as tx:
        tx.execute(
            "UPDATE programs SET skyview='[ap:SKY001]', brief='[ap:BRIEF1]', started_by='cc-fork' WHERE id=?",
            (PROGRAM,),
        )
        for sid, role, number, closed in (
            ("cc-old", "conductor", 1, NOW - 30), ("cc-live", "conductor", 2, None),
            ("cc-idle", "worker", None, None), ("cc-action", "worker", None, None),
        ):
            tx.execute(
                # [ap:40QKKD] rev 5 §§2.1, 2.2: running inventory and overlap use state and activity.
                "INSERT INTO sessions(id, engine, role, program, model, effort, pid, pid_start, boot_id, "
                "seat, seat_number, holds_seat, covered_seq, close_on_done, started_at, live_state, last_activity_at, stopped_at) "
                "VALUES (?, 'claude', ?, ?, 'claude-opus-5-5', 'high', ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)",
                (sid, role, PROGRAM, witness["pid"], int(witness["pid_start"]), witness["boot_id"],
                 f"program:{PROGRAM}" if number else None, number, int(number == 2), NOW - 200_000,
                 "stopped" if closed is not None else "running", closed, closed),
            )
    reports.open_report(
        "[ap:RPT001]", caller="ses_boom_caller", title="An actual HTML report", home_program=PROGRAM,
        state="writing", report_kind="program", repository="nexus-data",
        artifact_path="reports/programs/BOOM01--boom/202612/RPT001/index.html", now=NOW - 10,
    )
    assert len(world.room.reports(program=PROGRAM)["items"]) == 1
    assert world.room.session_by_prefix("cc-")["error"]["code"] == "ambiguous_prefix"
    args = SimpleNamespace(
        program=[], full=False, no_modal=True, tags=[], tab=None, modal=None, recent=None,
        sid=["cc-"], title=[], lines=5, bytes=2000, workers="all", show_tools=False,
    )
    assert asyncio.run(oc_view.run_selected(args, room=world.room)) == 1
    before = world.store.read("SELECT total_changes() AS n")[0]["n"]
    window = now_mod.window_inventory((NOW - 100) * 1000, programs=[PROGRAM], room=world.room)
    assert window.status["cc-live"] == "running"
    assert window.status["cc-action"] == "waiting (requires action)"
    assert window.status["cc-idle"] == "idle"
    # [ap:40QKKD] rev 5 §2.2: the historical overlap row carries stopped state, not live shows.
    assert window.status["cc-old"] == "stopped"
    assert "cc-live" in window.room["active"] and "cc-action" not in window.room["active"]
    assert "cc-old" in {row["id"] for row in window.sessions}
    row = next(r for r in now_mod.program_rows(window, now_ms=NOW * 1000, room=world.room) if r.handle == PROGRAM)
    assert row.number == 2 and row.group == "running"
    tenures = oc_view._all_room_tenures(PROGRAM, room=world.room)
    assert [(r["number"], r["session"]) for r in tenures] == [(1, "cc-old"), (2, "cc-live")]
    assert all(r["report"] is None for r in tenures)
    assert all(r["briefs_known"] is False for r in oc_view_story._room_brief_tenures(PROGRAM, room=world.room))
    records = oc_view.program_records(program=PROGRAM, room=world.room)
    assert "Brief [ap:BRIEF1]" in records and "SkyView [ap:SKY001]" in records
    info = asyncio.run(oc_view.load_program(None, PROGRAM, compact=True, pointers=False, room=world.room))
    assert info["registry"] == tenures and not any("--ledger" in line for line in info["pointers"])
    projected = now_mod._session_from_room(world.room.session("cc-live")["data"])
    assert projected["seat_number"] == 2 and projected["effort"] == "high"
    assert oc_view_sources._who(projected, {}) == "claude-opus-5-5#high"
    assert oc_view_sources._liveness(projected) == "live busy"
    assert oc_view_sources._liveness({"shows": "prompt open"}) == "live busy"
    assert oc_view_sources._liveness({"shows": "waiting on covered:1"}) == "live idle"
    assert oc_view_sources._liveness({"shows": "no prompt open"}) == "live idle"
    assert oc_view_sources._liveness({"shows": None}) == "not known"
    # [ap:40QKKD] rev 5 §§2.1, 2.2: absent native shows preserves the recorded stopped state.
    assert now_mod.phase_token({"live_state": "stopped", "shows": None}) == "stopped"
    assert oc_view_reports._recorded_time({"started_at": 10, "stopped_at": 20}) == 20_000
    selected = oc_view_reports.selected_workers(
        SimpleNamespace(workers=lambda entry: [projected, {"id": "cc-unknown"}]), None, True,
        {"cc-live": "running", "cc-unknown": "not known"}, finished=0,
    )
    assert selected == [projected]
    with world.store.write("state") as tx:
        tx.execute("UPDATE programs SET paused_until='forever' WHERE id=?", (PROGRAM,))
    paused = world.room.program(PROGRAM)["data"]
    assert paused["shows"] == "paused"
    indexed = oc_view_find.program_index({}, {}, {}, {"CORE01": paused})[0]
    assert indexed["group"] == "paused"
    with world.store.write("state") as tx:
        tx.execute("UPDATE programs SET paused_until=NULL, kind=NULL WHERE id=?", (PROGRAM,))
    row.program_kind = None
    now_mod.fill_kinds([row], room=world.room)
    assert row.program_kind is None
    assert world.store.read("SELECT total_changes() AS n")[0]["n"] == before + 2


def test_bare_terminal_reads_but_does_not_ask(world, capsys):
    from engine.identity import IdentityRefused

    assert view_run.show_asked(PROGRAM, root=world.cache.root, room=world.room, json_mode=True) == 0
    assert json.loads(capsys.readouterr().out) == []
    queued = request(world)
    publish(world, queued, "A terminal may read the standing account")
    assert request(world)["runId"] == queued["runId"]
    before = world.store.read("SELECT total_changes() AS n")[0]["n"]
    with pytest.raises(IdentityRefused) as refused:
        request(world, hint="A bare-terminal question")
    assert refused.value.code == "no_identity"
    assert world.store.read("SELECT total_changes() AS n")[0]["n"] == before
    for retired in ("--program", "--programless", "--queue", "--measure"):
        with pytest.raises(SystemExit) as error:
            view_run.main(["--run", "never claimed", retired, PROGRAM])
        assert error.value.code == 2
    with pytest.raises(SystemExit) as help_result:
        view_run.main(["--help"])
    assert help_result.value.code == 0
    help_text = capsys.readouterr().out
    assert all(flag not in help_text for flag in ("--program", "--programless", "--queue", "--measure"))


def test_standing_summary_keeps_requested_opencode_model_separate(world, monkeypatch):
    """Real shared writer, default-false call shape and external stateless transport only."""
    import oc_client
    import oc_view_summary as summary

    received = []

    def generate(method, path, payload):
        received.append((method, path, payload))
        return 200, {"text": "A real stateless writer result"}

    monkeypatch.setattr(oc_client, "oc_request", generate)
    result = summary.summarize_one("Exact packet\n  spaces  ", "openai/gpt-6.1-sol", "high")
    assert len(received) == 1
    assert received[0][1] == "/api/experimental/generate/text"
    assert received[0][2]["prompt"] == summary.SYSTEM + "\n\n--- User material ---\n\nExact packet\n  spaces  "
    assert result["text"] == "A real stateless writer result" and result["writer_kind"] == "sealed_opencode"
    assert result["model"] is None and result["requestedModel"] == "openai/gpt-6.1-sol"
    assert result["usage"] == {} and result["route"]["usageAvailable"] is False


def test_packet_keeps_core_and_drops_oldest_soft_notes():
    import copy
    import oc_view_story as story
    from test_oc_view_story import node, root

    rows = [
        root({"sessions": []}),
        node(2, "REPORT", "Conductor Report", "Protected report body\n" + "R" * 640_000, tags=["prog-report"]),
        node(3, "OLD001", "Old working note", "a" * 8000),
        node(4, "TIE001", "First tied working note", "b" * 8000),
        node(5, "TIE002", "Second tied working note", "c" * 8000),
        node(6, "UNKNOWN", "Undated working note", "d" * 8000),
    ]
    for row, created in zip(rows[2:], (100, 200, 200, None)):
        row["created_at"] = created
    first = story.select_sources(copy.deepcopy(rows), {"sessions": []})
    second = story.select_sources(copy.deepcopy(rows), {"sessions": []})
    selected = {item["handle"] for item in first["items"]}
    assert "[ap:REPORT]" in selected and "R" * 640_000 in first["text"]
    assert "[ap:OLD001]" not in selected and "[ap:TIE001]" not in selected
    assert "[ap:TIE002]" in selected and "[ap:UNKNOWN]" in selected
    assert first["text"] == second["text"] and first["coverage"] == second["coverage"]
    omissions = [item for item in first["coverage"]["omissions"] if item.get("handle") in {
        "[ap:OLD001]", "[ap:TIE001]", "[ap:TIE002]", "[ap:UNKNOWN]",
    }]
    assert [item["handle"] for item in omissions] == ["[ap:OLD001]", "[ap:TIE001]"]
    assert cache_mod.opus_tokens(first["text"]) <= cache_mod.BUDGET_TOKENS
    whole_question = story.select_sources(copy.deepcopy(rows), {"sessions": []}, soft_target=None)
    assert {item["handle"] for item in whole_question["items"]} >= {
        "[ap:REPORT]", "[ap:OLD001]", "[ap:TIE001]", "[ap:TIE002]", "[ap:UNKNOWN]",
    }
    assert not whole_question["coverage"]["omissions"]
    rows[1]["note"] = "Protected core over the soft target\n" + "R" * 900_000
    over = story.select_sources(rows, {"sessions": []})
    assert "R" * 900_000 in over["text"]
    assert cache_mod.opus_tokens(over["text"]) > cache_mod.BUDGET_TOKENS


def test_selected_stage_reaches_dispatch_once(tmp_path, monkeypatch):
    """Current OpenCode prepared inputs and real dispatcher/Core, with native transport controlled."""
    import oc_backend
    import oc_client
    import oc_seat
    from engine import identity
    from test_oc_seat_dispatch_two_transactions import _setup_store

    store, room = _setup_store()
    try:
        for name in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_disp_caller")
        monkeypatch.setattr(oc_seat, "_open_store_and_room", lambda: (store, room, False))
        catalog = {
            "models": {"openai/gpt-6.1-sol": {"family": "openai"}},
            "rules": {"no_chinese": ["deepseek", "qwen", "glm"]},
        }
        path = tmp_path / "providers.json"
        path.write_text(json.dumps(catalog))
        monkeypatch.setattr(oc_seat, "DEFAULT_CATALOG_PATH", path)
        created = []

        def native_create(**kwargs):
            assert not store.db.in_transaction
            created.append(kwargs)
            return {"id": f"ses_selected_{len(created)}"}

        monkeypatch.setattr(oc_client, "oc_create_session", native_create)
        import prompt_composer

        entries = []

        def native_entry(sid, key, value):
            entries.append((sid, key, value))
            return 204, None

        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", native_entry)
        expected_quick = prompt_composer.compose("opencode_quick_doctrine", strict=True)["text"]
        launch = {
            "agent": None, "model": "openai/gpt-6.1-sol", "variant": "high",
            "pool": None, "pool_read": None, "ladder": "selected-ladder", "rung": "selected-rung",
        }
        attachment = "Exact attachment\nUnicode: \u2603\n"
        sid = research._start_one(
            launch, socket="[ap:SOCK81]", title="Selected finder", log_path=tmp_path / "native.log",
            launcher="oc_view.find", default_row="MGR_TOOL.finder", attachment=attachment,
            exclusions=("rule:no_chinese",), producer_key="boom:selected:finder:1",
        )
        assert sid == "ses_selected_1" and len(created) == 1
        assert entries == [("ses_selected_1", "launch-doctrine", expected_quick)]
        assert created[0]["directory"] == str(oc_seat.QUICK_DIR)
        assert created[0]["model"] == {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"}
        row = room.session(sid, live=False)["data"]
        assert row["program"] is None and row["parent"] == "ses_disp_caller"
        assert row["requested_model"] == launch["model"] and row["effort"] == "high"
        assert row["requested_ladder"] == launch["ladder"] and row["requested_rung"] == launch["rung"]
        assert row["excluded_families"] == ["rule:no_chinese"] and row["close_on_done"] is True
        provenance = research.investigator_of({**launch, "session": sid}, session=row)
        assert provenance["model"] is None and provenance["requestedModel"] == launch["model"]
        messages = store.read("SELECT id FROM messages WHERE key = ?", ("boom:selected:finder:1",))
        assert len(messages) == 1
        assert room.message(messages[0]["id"])["data"]["body"] == "Quick worker for socket [ap:SOCK81]\n" + attachment

        # An injected real catalog is used even when the default loader's file is absent.
        path.unlink()
        from oc_view_find import launch_finder
        injected, forwarded = launch_finder(
            launch, socket="[ap:SOCK82]", title="Injected catalog", log_path=tmp_path / "native.log",
            exclusions=("rule:no_chinese",),
            producer_key="boom:selected:injected:1", catalog=catalog,
        )
        assert forwarded is launch
        assert injected == "ses_selected_2" and len(created) == 2
        with pytest.raises(oc_backend.SeatError) as missing:
            research._start_one(
                launch, socket="[ap:SOCK83]", title="Missing catalog", log_path=tmp_path / "native.log",
                launcher="oc_view.find", default_row="MGR_TOOL.finder", exclusions=("rule:no_chinese",),
                producer_key="boom:selected:missing:1",
            )
        assert missing.value.code == "not_proved" and "model catalog is absent" in str(missing.value)
        assert len(created) == 2

        # Only the controlled kernel attestation changes for the existing listed-job branch.
        monkeypatch.setattr(identity, "attested_unit", lambda **kwargs: ("job", "oc-boom"))
        service = research._start_one(
            launch, socket="[ap:SOCK84]", title="Service answerer", log_path=tmp_path / "native.log",
            launcher="oc_view.answer", default_row="MGR_TOOL.boom", exclusions=("rule:no_chinese",),
            producer_key="boom:selected:service:1", catalog=catalog, attested_job_start=True,
        )
        actual = room.session(service, live=False)["data"]
        assert actual["program"] is None and actual["parent"] is None
        assert actual["started_by_job"] == "job:oc-boom" and actual["row"] == "MGR_TOOL.boom"
        assert len(created) == 3

        pool_read = {"chosen": "chatgpt", "candidates": {"chatgpt": {"min_remaining": 0.8}}}
        carried = {**launch, "pool": "chatgpt", "pool_read": pool_read}
        pooled = research._start_one(
            carried, socket="[ap:SOCK85]", title="Carried pool observation", log_path=tmp_path / "native.log",
            launcher="oc_view.find", default_row="MGR_TOOL.finder", producer_key="boom:selected:pool:1",
            catalog=catalog,
        )
        pooled_row = room.session(pooled, live=False)["data"]
        assert pooled_row["pool"] == "chatgpt"
        assert json.loads(pooled_row["pool_read"]) == pool_read
        assert len(created) == 4
        assert [entry[0] for entry in entries] == [f"ses_selected_{n}" for n in (1, 2, 3, 4)]
        assert all(entry[1:] == ("launch-doctrine", expected_quick) for entry in entries)

        # Deliberately losing either prepared operand must fail before any managed birth.
        import inspect
        source = inspect.getsource(research._start_one)
        for operand, replacement in (
            ('cwd=prepared["cwd"]', "cwd=None"),
            ('requested_model=prepared["requested_model"]', 'requested_model="openai/gpt-6-sol"'),
        ):
            assert source.count(operand) == 1
            namespace = dict(research.__dict__)
            exec(compile(source.replace(operand, replacement), "<selected stage failing control>", "exec"), namespace)

            def reject_wrong_prepared_inputs(**kwargs):
                assert kwargs["directory"] == str(oc_seat.QUICK_DIR)
                assert kwargs["model"] == {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"}
                pytest.fail("The failing control did not lose its prepared operand")

            monkeypatch.setattr(oc_client, "oc_create_session", reject_wrong_prepared_inputs)
            with pytest.raises(oc_backend.SeatError) as control:
                namespace["_start_one"](
                    launch, socket="[ap:SOCK86]", title="Prepared operand failing control",
                    log_path=tmp_path / "native.log", launcher="oc_view.find", default_row="MGR_TOOL.finder",
                    producer_key=f"boom:selected:control:{operand}", catalog=catalog,
                )
            assert control.value.code == "opencode_create_failed"
        assert len(created) == 4
    finally:
        store.close()


@pytest.fixture
def question_native(world, monkeypatch):
    """Real private owners with controlled external creation and native end observations."""
    import oc_client
    import oc_seat
    from engine import identity
    from engine.alloc import schema as alloc_schema
    from engine.operations import ensure as operations_ensure
    from engine.purge import schema as purge_schema
    from engine.refusals import schema as refusals_schema
    from engine.supervision import schema as supervision_schema

    for schema in (alloc_schema, purge_schema, refusals_schema, supervision_schema):
        schema.ensure(world.store)
    operations_ensure(world.store)
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_boom_caller")
    monkeypatch.setattr(identity, "attested_unit", lambda **kwargs: ("job", "oc-boom"))
    monkeypatch.setattr(oc_seat, "_open_store_and_room", lambda: (world.store, world.room, False))
    settings = {"output": "One saved answer.\n", "end": "done", "refusal": None, "unchecked": None}
    created = []
    picks = []
    actual_choose = research.choose_boom_seat

    def choose(*args, **kwargs):
        choice = actual_choose(*args, **kwargs)
        picks.append(choice)
        return choice

    monkeypatch.setattr(research, "choose_boom_seat", choose)

    def create(**kwargs):
        assert not world.store.db.in_transaction
        if settings["refusal"]:
            raise RuntimeError(settings["refusal"])
        created.append(kwargs)
        folder = world.cache.scratch / "unused"
        # The external transport writes only the actual prepared attempt's deliverable.
        attempts = list(world.cache.scratch.glob("*/attempts/answerer-1"))
        assert len(attempts) == 1
        folder = attempts[0]
        if settings["output"] is not None:
            (folder / "answer.md").write_text(settings["output"], encoding="utf-8")
        if settings["unchecked"] is not None:
            (folder / "unchecked.md").write_text(settings["unchecked"], encoding="utf-8")
        return {"id": f"ses_question_native_{len(created)}"}

    monkeypatch.setattr(oc_client, "oc_create_session", create)
    import prompt_composer

    native_entries = []

    def record_entry(sid, key, value):
        native_entries.append((sid, key, value))
        return 204, None

    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", record_entry)
    actual_session = world.room.session
    actual_watch = world.room.open_state_watch

    def observed_watch():
        if settings["end"] == "unavailable":
            raise OSError("Controlled native completion watch unavailable")
        return actual_watch()

    monkeypatch.setattr(world.room, "open_state_watch", observed_watch)

    def observed_session(sid, **kwargs):
        if sid.startswith("ses_question_native_") and settings["end"] != "unavailable":
            with world.store.write("state") as tx:
                tx.execute(
                    "UPDATE sessions SET stop_kind=?, stopped_at=? WHERE id=?",
                    (settings["end"], NOW, sid),
                )
        return actual_session(sid, **kwargs)

    # Controlled native completion is projected by the actual Room, not returned as a fake envelope.
    monkeypatch.setattr(world.room, "session", observed_session)
    world.native_settings, world.native_created, world.native_picks = settings, created, picks
    world.native_entries = native_entries
    world.native_expected_doctrine = prompt_composer.compose("opencode_quick_doctrine", strict=True)["text"]
    return world


def test_single_answerer_uses_packet_toc_and_saved_history(question_native):
    """T7 joins real question execution, collector, stage owner, dispatcher and private Core."""
    from test_oc_view_story import FakeWF, node, root

    world = question_native
    world.cache.save_question(cache_mod.question_record(
        record="older-record", program=world.cache.program_uuid,
        key=cache_mod.account_key(world.cache.program_uuid, "Earlier words"),
        question="Earlier words", answer="An earlier permanent answer.", asked_at=NOW - 100,
        answered_at=NOW - 90, asker={"kind": "worker"},
    ))
    run = request(
        world, hint="What is the whole answer?",
        answer_agent="quick-sol61-high", tools=cache_mod.tool_numbers("30K"),
        row={"handle": PROGRAM, "title": "Private Boom program", "members": [
            world.room.session("ses_boom_caller", live=False)["data"],
        ], "conductors": []},
    )
    packet_root = root()
    packet_root["name"] = f"{PROGRAM} Private Boom program"
    wf = FakeWF([packet_root, node(2, "SKY001", "SkyView", "Whole source\nUnicode: \u2603\n")])
    captures = []
    actual_call = wf.call

    async def call(family, verb, params):
        if (family, verb) == ("anchor", "point.capture"):
            captures.append(params)
            return json.dumps({"success": True, "ap_id": "[ap:ANS701]"})
        if (family, verb) == ("node", "read"):
            return "Read-only clause body"
        if (family, verb) == ("node", "ancestors"):
            return json.dumps({"success": True, "rows": [{"id": "00000000-0000-4000-8000-000000000000"}]})
        return await actual_call(family, verb, params)

    wf.call = call
    witness = capture_witness(os.getpid())
    assert world.boom.claim_run(run["runId"], witness)["status"] == "claimed"
    checked = {}
    actual_create = __import__("oc_client").oc_create_session

    def create(**kwargs):
        folder = world.cache.scratch / run["runId"]
        packet = (folder / "deterministic-packet.txt").read_bytes()
        toc = (folder / "packet-toc.md").read_text()
        checked.update(packet=packet, toc=toc, prompt=(folder / "prompt.txt").read_text())
        return actual_create(**kwargs)

    import oc_client
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(oc_client, "oc_create_session", create)
        result = asyncio.run(view_run.execute_claimed_run(
            run["runId"], witness, cache=world.cache, wf=wf, boom=world.boom, room=world.room,
            current_reader=lambda row: {"text": "", "messages": [], "errors": []},
        ))
    assert result["state"] == "ready", result.get("error")
    assert len(world.native_created) == 1
    assert len(world.native_picks) == 1
    assert world.native_entries == [
        ("ses_question_native_1", "launch-doctrine", world.native_expected_doctrine)
    ]
    assert b"\r" not in checked["packet"] and b"Whole source" in checked["packet"]
    assert "older-record" in checked["prompt"] and "--asked --all" in checked["prompt"]
    assert "An earlier permanent answer." not in checked["prompt"]
    assert checked["prompt"].endswith(json.dumps(run["hint"], ensure_ascii=True))
    lines = checked["packet"].decode().splitlines()
    import re
    ranges = re.findall(r"(B\d{4}) L(\d+)-(\d+)", checked["toc"])
    assert ranges
    for block, first, last in ranges:
        assert lines[int(first) - 1].startswith(f"### {block} · ")
        assert 1 <= int(first) <= int(last) <= len(lines)
    rows = result["seats"]["answerer"]
    assert len(rows) == 1 and rows[0]["attempt"] == 1
    assert result["usage"]["answerer"]["model"] is None  # OpenCode's actual model is not recorded here.
    content = world.room.boom_answer(PROGRAM, run["runId"], root=world.cache.root)["data"]["record"]
    assert content["answer"] == "One saved answer.\n" and content["question"] == run["hint"]
    first_input = world.store.read("SELECT body FROM messages WHERE key=?", (rows[0]["attemptKey"],))[0]["body"]
    assert checked["prompt"] in first_input and str(world.cache.scratch / run["runId"] / "packet-toc.md") in first_input
    brief = next(item["content"] for item in captures if item["name"].startswith("🧰 Boom answer"))
    assert "answer.md" in brief and "Who is waiting" in brief


@pytest.mark.parametrize("output,refusal,end,unchecked", [
    (None, None, "done", None),
    ("  \n", None, "done", None),
    ("Useful but partial.", None, "partial", "This exact work remains unchecked.\n"),
    ("Unused.", "Controlled external create refusal", "done", None),
    ("Outcome not observed.", None, "unavailable", None),
])
def test_one_attempt_never_starts_a_second_seat(question_native, output, refusal, end, unchecked):
    """T9 uses the real stage/dispatch/Core boundary, including missing output and a useful partial."""
    import oc_view_answer

    world = question_native
    world.native_settings.update(output=output, refusal=refusal, end=end, unchecked=unchecked)
    run = request(
        world, hint="One native attempt", answer_agent="quick-sol61-high",
    )
    scratch = world.cache.scratch / run["runId"]
    run.update(scratch=str(scratch), result="[ap:ANS901]")

    class WF:
        async def call(self, family, verb, params):
            if (family, verb) == ("anchor", "point.capture"):
                return json.dumps({"success": True, "ap_id": "[ap:ANS902]"})
            return "Read-only clause"

    result = asyncio.run(oc_view_answer.answer(run, "Original exact material", wf=WF(), room=world.room))
    rows = run["seats"]["answerer"]
    assert len(rows) == 1 and rows[0]["attempt"] == 1
    assert len(world.native_created) == (0 if refusal else 1)
    assert world.native_entries == (
        [] if refusal
        else [("ses_question_native_1", "launch-doctrine", world.native_expected_doctrine)]
    )
    assert rows[0]["attemptKey"] == f"boom:{run['runId']}:answerer:1"
    assert len(world.native_picks) == 1
    if unchecked:
        assert result["status"] == "ready", result.get("error")
        assert result["answerer"]["partialReason"] == "unchecked"
        assert result["text"].endswith(unchecked)
    else:
        assert result["status"] == "unavailable" and result["text"] is None
        assert rows[0].get("failed"), result
        again = asyncio.run(oc_view_answer.answer(run, "Original exact material", wf=WF(), room=world.room))
        assert again["status"] == "unavailable" and len(world.native_picks) == 1
        assert len(world.native_created) == (0 if refusal else 1)


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
def test_selected_stage_reaches_host_core_once(tmp_path, monkeypatch, engine):
    """T8 native variants use real Host/Core and only controlled child transport and observations."""
    import importlib.util
    import sys
    import oc_backend
    import oc_seat
    import _test_u3_host_fixture
    from test_neon_gate import _fake_neon_script, _plain_scope_spawner

    fixture_path = Path(__file__).resolve().parents[1] / "transcription-pane/tests/test_note_writer.py"
    spec = importlib.util.spec_from_file_location("boom_selected_host_fixtures", fixture_path)
    owners = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owners)
    config = owners._stage_oc_config(tmp_path, monkeypatch)
    _test_u3_host_fixture.stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setattr(owners.identity, "attested_unit", lambda **kwargs: ("job", "oc-boom"))
    monkeypatch.setattr(owners.identity, "attested_peer_unit", lambda *a, **kwargs: ("job", "oc-boom"))
    for key in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    store = owners._open_full_engine(tmp_path)
    _test_u3_host_fixture.ensure_union_schemas(store)
    room = Room(store)
    monkeypatch.setattr(oc_seat, "_open_store_and_room", lambda: (store, room, False))
    model = "anthropic/claude-opus-5-5" if engine == "claude" else "antigravity/gemini-4-neon"
    agent = "quick-opus55-high" if engine == "claude" else "quick-neon-xhigh"
    effort = "high" if engine == "claude" else "xhigh"
    selected = {
        "agent": agent, "model": model, "variant": effort, "pool": None, "pool_read": None,
        "ladder": "selected native ladder", "rung": "selected native rung",
    }
    prepared = oc_seat.prepare_launch_inputs(engine, mode="quick", agent=agent, model=model, variant=effort)
    child = owners._write_fake_writer_cli(tmp_path, applied_model="claude-opus-5-5")
    native_calls = []
    claude_builder = owners._real_build_with_fake_cli(child, seen_builder_kwargs=native_calls)
    neon_script = _fake_neon_script(tmp_path)
    neon_calls = []

    def neon_builder(**kwargs):
        assert not store.db.in_transaction
        neon_calls.append(kwargs)
        return {"argv": [sys.executable, "-u", str(neon_script)], "env": dict(os.environ), "mcp_servers": []}

    host = owners.host_mod.Host(
        root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=store,
        auth_reader=owners._writer_auth_reader, bound_usage_reader=owners._writer_bound_usage_reader,
        f1_config_path=config, launch_builder=claude_builder,
        agy_launch_builder=neon_builder, agy_scope_spawner=_plain_scope_spawner,
        model_catalog=oc_seat.load_provider_catalog(),
    )
    connection = owners._SocketpairHostConnection(host)
    monkeypatch.setattr(oc_backend, "connect", lambda **kwargs: connection)
    sid = None
    attachment = "Exact selected native attachment.\nUnicode: \u2603\n"
    try:
        sid = research._start_one(
            selected, socket="[ap:NATIVE8]", title="Selected native stage", log_path=tmp_path / "stage.log",
            launcher="oc_view.answer", default_row="MGR_TOOL.boom", attachment=attachment,
            target=0.5, exclusions=("rule:no_chinese",), producer_key=f"boom:selected:{engine}:1",
            attested_job_start=True,
        )
        assert len(connection.calls) == 1
        verb, rpc = connection.calls[0]
        assert verb == ("launch" if engine == "claude" else "antigravity")
        assert rpc["effort"] == prepared["variant"] and rpc["system_prompt"] == prepared["system_prompt"]
        assert rpc.get("cwd") == prepared["cwd"]
        assert rpc["model"] == prepared["model"]
        assert rpc["program"] is None and rpc["parent"] is None and rpc["attested_job_start"] is True
        assert rpc["requested_ladder"] == selected["ladder"] and rpc["requested_rung"] == selected["rung"]
        actual = room.session(sid, live=False)["data"]
        assert actual["engine"] == engine and actual["started_by_job"] == "job:oc-boom"
        provenance = research.investigator_of({**selected, "session": sid}, session=actual)
        assert provenance["model"] == actual["model"] and provenance["effort"] == actual["effort"]
        assert provenance["requestedModel"] == selected["model"]
        assert actual["requested_model"] == prepared["requested_model"] and actual["effort"] == effort
        assert actual["context_target"] == 0.5 and actual["row"] == "MGR_TOOL.boom"
        first = store.read("SELECT body FROM messages WHERE key=?", (f"boom:selected:{engine}:1",))
        assert len(first) == 1 and first[0]["body"] == "Quick worker for socket [ap:NATIVE8]\n" + attachment
        assert len(native_calls if engine == "claude" else neon_calls) == 1
    finally:
        if sid is not None:
            if engine == "claude":
                generation = room.session(sid, live=False)["data"]["generation"]
                asyncio.run(host.stop_session(sid, generation))
            else:
                asyncio.run(host.antigravity.close(session_id=sid))
        host.close_stores()
        store.close()
