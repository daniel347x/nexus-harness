"""Unit 3 3c (U3-P3) tests: I-12 Claude write & answer, zero-buffer FIFO, delivery='steer'|'queue', no receipts."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time
import types
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless import channels, host as host_mod
from engine import identity
from engine.state import messages, schema as state_schema, sessions as session_writers
from engine.store import Store as EngineStore


def _bind_f1_x1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "_test_u3_write_f1") -> None:
    mod = types.ModuleType(name)
    mod.make_f1 = lambda ctx: {"X1": lambda tx, **kw: None}
    monkeypatch.setitem(sys.modules, name, mod)
    cfg = tmp_path / f"{name}.toml"
    cfg.write_text(
        'message_key_families = []\n\n'
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{name}:make_f1"\ninterfaces = ["X1"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)


def _open_engine(tmp_path: Path) -> EngineStore:
    store = EngineStore.open(tmp_path / "engine.sqlite3")
    state_schema.ensure(store)
    from engine.login import schema as login_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    return store


def _seed_passing(
    eng: EngineStore,
    *,
    session_id: str,
    generation: int,
    native_id: str,
    witness: dict,
    key: str,
    delivery: str = "steer",
    marked: bool = True,
    state: str = "passing",
) -> int:
    with eng.write("state") as tx:
        if tx.execute("SELECT 1 FROM sessions WHERE id = 'ses_sender'").fetchone() is None:
            session_writers.start(
                tx,
                core_row={
                    "id": "ses_sender",
                    "engine": "opencode",
                    "program": None,
                    "socket": None,
                    "parent": None,
                    "role": "worker",
                    "model": None,
                    "requested_model": "gpt-6",
                    "generation": None,
                    "pid": None,
                    "pid_start": None,
                    "boot_id": None,
                    "binding_sha256": None,
                    "spool": None,
                    "read_offset": None,
                    "seat": None,
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": None,
                    "close_on_done": 0,
                },
            )
        msg, _ = messages.insert_message(
            tx,
            key=key,
            kind="steer",
            sender="ses_sender",
            to=session_id,
            body="payload",
            delivery=delivery,
        )
        tx.execute(
            """UPDATE messages
               SET state = ?, passed_to = ?, native_id = ?, generation = ?,
                   marked_at = ?, claim_pid = ?, claim_start = ?, claim_boot = ?, claims = 1
               WHERE id = ?""",
            (
                state,
                session_id,
                native_id,
                generation,
                time.time() if marked else None,
                witness["pid"],
                witness["pid_start"],
                witness["boot_id"],
                msg["id"],
            ),
        )
        return int(msg["id"])


def test_written_only_when_every_frame_byte_is_in_the_pipe(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_zero_buf")
    eng = _open_engine(tmp_path)
    out_file = tmp_path / "captured.jsonl"
    script = tmp_path / "echo_reader.py"
    script.write_text(
        "import pathlib, sys\n"
        f"out = pathlib.Path({str(out_file)!r})\n"
        "for line in sys.stdin:\n"
        "    with out.open('a', encoding='utf-8') as f:\n"
        "        f.write(line)\n"
        "        f.flush()\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-zb"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-zb", witness=w, key="k-zb")
        ans = await sess.send(generation=1, message_id=mid, native_id="nid-zb", witness=w, text="zero-buf-check", delivery="steer")
        assert ans["status"] == "written"

        # Prove zero write-buffer limits on the connected StreamWriter transport!
        assert sess.process.stdin.writer is not None
        transport = sess.process.stdin.writer.transport
        assert transport.get_write_buffer_limits() == (0, 0)
        assert transport.get_write_buffer_size() == 0

        deadline = time.monotonic() + 3.0
        while not out_file.exists() or not out_file.read_text(encoding="utf-8").strip():
            if time.monotonic() >= deadline:
                raise AssertionError("child did not read frame")
            await asyncio.sleep(0.02)
        parsed = json.loads(out_file.read_text(encoding="utf-8").splitlines()[0])
        assert parsed["uuid"] == "nid-zb"
        assert parsed["message"]["content"] == "zero-buf-check"

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_engine_gone_mid_frame_answered_stdin_ended_mid_frame(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_mid_frame")
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
    )

    class _MidFrameBrokenInput:
        def __init__(self) -> None:
            self.closed = False
            self.writer = None

        async def connect(self) -> None:
            return None

        def write(self, data: bytes) -> None:
            pass  # Partial bytes sent before engine closes pipe mid-frame.

        async def drain(self) -> None:
            raise BrokenPipeError("peer exited mid-frame")

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return None

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True
        sess.process.stdin = _MidFrameBrokenInput()  # type: ignore[assignment]

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-mf"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-mf", witness=w, key="k-mf")
        ans = await sess.send(generation=1, message_id=mid, native_id="nid-mf", witness=w, text="midframe", delivery="steer")
        # Neither 'written' nor 'refused' — explicitly stdin_ended_mid_frame!
        assert ans["status"] == "stdin_ended_mid_frame"
        assert ans["code"] == "stdin_ended_mid_frame"

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_refused_when_row_not_marked_by_witness(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_not_marked")
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-nm"}
        # Unmarked row (marked_at IS NULL) refuses with not_marked.
        m_unmarked = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-u1", witness=w, key="k-u1", marked=False)
        ans1 = await sess.send(generation=1, message_id=m_unmarked, native_id="nid-u1", witness=w, text="x", delivery="steer")
        assert ans1["status"] == "refused" and ans1["code"] == "not_marked"

        # Wrong claim witness refuses with witness_mismatch.
        with eng.write("state") as tx:
            tx.execute("UPDATE messages SET marked_at = ? WHERE id = ?", (time.time(), m_unmarked))
        bad_w = {"pid": os.getpid() + 1, "pid_start": 1, "boot_id": "boot-nm"}
        ans2 = await sess.send(generation=1, message_id=m_unmarked, native_id="nid-u1", witness=bad_w, text="x", delivery="steer")
        assert ans2["status"] == "refused" and ans2["code"] == "witness_mismatch"

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_no_receipt_kept(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_no_receipt")
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-nr"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-nr", witness=w, key="k-nr")
        ans = await sess.send(generation=1, message_id=mid, native_id="nid-nr", witness=w, text="no-receipt", delivery="steer")
        assert ans["status"] == "written"

        # Zero receipts/controls/sessions tables in host.sqlite3, and receipt verb is cut.
        tables = {r["name"] for r in h.store.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "receipts" not in tables
        assert "controls" not in tables
        assert "sessions" not in tables
        assert "receipt" not in host_mod.IMPLEMENTED_VERBS

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_no_workflowy_invocation_machine(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    try:
        tables = {r["name"] for r in h.store.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "workflowy_invocations" not in tables
        assert not hasattr(h, "workflowy")
        assert "claude_headless.workflowy" not in sys.modules
    finally:
        h.close_stores()
        eng.close()


def test_i12_delivery_queue_writes_priority_later_without_turn_or_card_check(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_deliv_queue")
    eng = _open_engine(tmp_path)
    out_file = tmp_path / "queue_frames.jsonl"
    script = tmp_path / "cap_q.py"
    script.write_text(
        "import pathlib, sys\n"
        f"out = pathlib.Path({str(out_file)!r})\n"
        "for line in sys.stdin:\n"
        "    with out.open('a', encoding='utf-8') as f:\n"
        "        f.write(line)\n"
        "        f.flush()\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-dq"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-dq", witness=w, key="k-dq", delivery="queue")
        ans = await sess.send(generation=1, message_id=mid, native_id="nid-dq", witness=w, text="queued-msg", delivery="queue")
        assert ans["status"] == "written"
        assert ans["delivery"] == "queue"

        deadline = time.monotonic() + 3.0
        while not out_file.exists() or not out_file.read_text(encoding="utf-8").strip():
            if time.monotonic() >= deadline:
                raise AssertionError("child did not read queued frame")
            await asyncio.sleep(0.02)
        payload = json.loads(out_file.read_text(encoding="utf-8").splitlines()[0])
        assert payload["priority"] == "later"
        assert payload["message"]["content"] == "queued-msg"

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_i12_delivery_steer_omits_priority_and_never_writes_now(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_deliv_steer")
    eng = _open_engine(tmp_path)
    out_file = tmp_path / "steer_frames.jsonl"
    script = tmp_path / "cap_s.py"
    script.write_text(
        "import pathlib, sys\n"
        f"out = pathlib.Path({str(out_file)!r})\n"
        "for line in sys.stdin:\n"
        "    with out.open('a', encoding='utf-8') as f:\n"
        "        f.write(line)\n"
        "        f.flush()\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-ds"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-ds", witness=w, key="k-ds", delivery="steer")
        ans = await sess.send(generation=1, message_id=mid, native_id="nid-ds", witness=w, text="steer-msg", delivery="steer")
        assert ans["status"] == "written"
        assert ans["delivery"] == "steer"

        deadline = time.monotonic() + 3.0
        while not out_file.exists() or not out_file.read_text(encoding="utf-8").strip():
            if time.monotonic() >= deadline:
                raise AssertionError("child did not read steer frame")
            await asyncio.sleep(0.02)
        raw_line = out_file.read_text(encoding="utf-8").splitlines()[0]
        payload = json.loads(raw_line)
        assert "priority" not in payload
        assert '"now"' not in raw_line

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_i12_missing_or_invalid_delivery_refused_before_write(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_deliv_bad")
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-db"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-db", witness=w, key="k-db")
        for bad in (None, "", "now", "later", 123):
            ans = await sess.send(generation=1, message_id=mid, native_id="nid-db", witness=w, text="bad", delivery=bad)
            assert ans["status"] == "refused"
            assert ans["code"] == "invalid_delivery"
        assert sess.writes.empty()

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
