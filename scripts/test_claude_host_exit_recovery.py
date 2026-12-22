"""Proofs P3a and P3b (spec [ap:UM0IN6] rev 2, §5 Proof P3): lock-resilient exited() drain,
Room.neon_input_turn wakeup, and real Neon process=None non-resident live_replacement replay/drain proof.

The P3 red run used b5b7e9572: Item 2 was present, while the Item 3 seams still
matched the old 7d8827d3a behavior:
- P3a drives real Host/NativeSession/Native/channels.Process with real child processes and FIFOs/spools.
  A typed SQLITE_BUSY (sqlite_errorcode = sqlite3.SQLITE_BUSY, sqlite_errors.is_sqlite_locked == True) is
  injected at session_writers.record_drained for determinism while the real DB commit and process
  boundaries remain untouched.  It holds past more than four retry intervals (0.5 s, 1.0 s, 2.0 s max) and
  proves concurrent resume waits, no early resident pop, Room.neon_input_turn ended_without_reply, no
  mark_stopped call by exited(), and g+1 without host restart.  host.stopping exits retry cleanly without
  writing record_drained and a successor Host's adoption drains the gone row.
- P3b drives the existing non-resident live_replacement Runtime._attach seam (g_state == "alive",
  old_session is None) with real child processes: real process=None spool replay projects exact neon_replies
  and usage with zero fabricated activity_at, and checks missing spool, ShortFile, populated scope and a
  non-empty process group all withhold record_drained.  The shared antigravity._prove_neon_drain helper is
  looked up at runtime only after exercising the seam so the red describes missing behavior, not collection.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import adoption, antigravity, channels, close_task, host as host_mod
from engine.room import Room
from engine.state import process as proc_mod, sessions as session_writers
from engine.store import Store as EngineStore
from sqlite_errors import is_sqlite_locked

import test_claude_host_live_resume as _live_resume_fixtures
import test_claude_host_neon_attach as _neon_attach_fixtures
import test_claude_host_neon_one_prompt as _neon_prompt_fixtures


def _typed_busy_error() -> sqlite3.OperationalError:
    """Typed SQLITE_BUSY matching sqlite_errors.is_sqlite_locked (never substring-matched)."""
    exc = sqlite3.OperationalError("database is locked")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
    return exc


class _BusyRecordDrained:
    """Inject typed SQLITE_BUSY at session_writers.record_drained; forward to the real writer once released."""

    def __init__(self, real) -> None:
        self.real = real
        self._lock = threading.Lock()
        self._blocked: set[str] = set()
        self.attempts: dict[str, int] = {}
        self.first_at: dict[str, float] = {}
        self.last_at: dict[str, float] = {}
        self.committed: list[tuple[str, int]] = []

    def block(self, *session_ids: str) -> None:
        with self._lock:
            self._blocked.update(session_ids)

    def release(self, *session_ids: str) -> None:
        with self._lock:
            if session_ids:
                self._blocked.difference_update(session_ids)
            else:
                self._blocked.clear()

    def __call__(self, tx, **kwargs):
        session_id = kwargs.get("session")
        with self._lock:
            self.attempts[session_id] = self.attempts.get(session_id, 0) + 1
            now = time.monotonic()
            self.first_at.setdefault(session_id, now)
            self.last_at[session_id] = now
            blocked = session_id in self._blocked
            if not blocked:
                self.committed.append((session_id, kwargs.get("generation")))
        if blocked:
            raise _typed_busy_error()
        return self.real(tx, **kwargs)


async def _wait_for(predicate, *, timeout: float = 10.0, interval: float = 0.02) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition timed out")
        await asyncio.sleep(interval)


def _scope_events_path(cgroup_root: Path, uid: str, generation: int) -> Path:
    unit = antigravity.neon_scope_unit_name(uid, generation)
    return cgroup_root / "engine-room.slice" / unit / "cgroup.events"


def _write_scope_populated(cgroup_root: Path, uid: str, generation: int, populated: int) -> None:
    path = _scope_events_path(cgroup_root, uid, generation)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"populated {populated}\nfrozen 0\n", encoding="utf-8")


def _claude_sigterm_frame_script(tmp_path: Path, name: str) -> Path:
    script = tmp_path / f"{name}.py"
    script.write_text(
        "import json, pathlib, signal, sys, time\n"
        "ready = pathlib.Path(sys.argv[1])\n"
        "def on_term(signum, frame):\n"
        "    print(json.dumps({'type':'assistant','message':{'model':'claude-opus-4-6','usage':{'input_tokens':512}}}), flush=True)\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "ready.write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    return script


def _neon_sigterm_frame_script(tmp_path: Path, name: str, *, used: int) -> Path:
    script = tmp_path / f"{name}.py"
    script.write_text(
        "import json, pathlib, signal, sys, time\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "ready = pathlib.Path(sys.argv[2])\n"
        "def on_term(signum, frame):\n"
        f"    print(json.dumps({{'jsonrpc':'2.0','method':'session/update','params':{{'update':{{'sessionUpdate':'usage_update','size':1048576,'used':{used}}}}}}}), flush=True)\n"
        "    if cg_events.exists():\n"
        "        cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "ready.write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    return script


def _neon_builder(tmp_path: Path, cgroup_root: Path, script: Path):
    def builder(*, execution_id, generation, run_dir, host_socket, binding):
        unit = antigravity.neon_scope_unit_name(execution_id[4:], generation)
        ev = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        ready = tmp_path / f"neon_g{generation}.ready"
        return {
            "argv": [sys.executable, "-u", str(script), str(ev), str(ready)],
            "env": dict(os.environ),
            "mcp_servers": [],
        }

    return builder


async def _cleanup_sessions(h, cgroup_root: Path, sessions: list) -> None:
    """Bounded teardown: terminate anything alive, gather tasks, close reader fds (never hangs a test)."""
    for sess in sessions:
        if sess is None:
            continue
        proc = getattr(sess, "process", None)
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except Exception:
                pass
    try:
        rows = h.engine_store.read("SELECT run_scope FROM sessions")
    except Exception:
        rows = []
    for row in rows:
        scope = row["run_scope"] if row is not None else None
        if scope:
            ev = Path(cgroup_root) / str(scope).lstrip("/") / "cgroup.events"
            try:
                if ev.exists():
                    ev.write_text("populated 0\nfrozen 0\n", encoding="utf-8")
            except OSError:
                pass
    await asyncio.sleep(0.05)
    tasks = []
    for sess in sessions:
        if sess is None:
            continue
        tasks.extend(getattr(sess, "tasks", []) or [])
    pending = [t for t in tasks if not t.done()]
    if pending:
        try:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=6.0)
        except Exception:
            pass
    for sess in sessions:
        if sess is None:
            continue
        proc = getattr(sess, "process", None)
        if proc is None:
            continue
        if proc.returncode is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                pass
        try:
            proc.close_readers()
        except Exception:
            pass


# ---------------------------------------------------------------------------------------------------------
# P3a — Claude: sustained typed SQLITE_BUSY across >4 retry intervals in exited(), concurrent resume wait,
# no early resident pop, no mark_stopped by exited(), lock release then g+1 without host restart.
# ---------------------------------------------------------------------------------------------------------
def test_p3a_claude_exited_survives_sustained_typed_sqlite_busy_and_resume_waits(tmp_path, monkeypatch):
    _live_resume_fixtures._bind_f1_x1(tmp_path, monkeypatch, "_f1_p3a_claude_busy")
    monkeypatch.setattr(
        close_task.census, "by_binding", lambda *a, **k: {"processes": [], "unknown_proc_entries": []}
    )
    real_record_drained = session_writers.record_drained
    busy = _BusyRecordDrained(real_record_drained)
    monkeypatch.setattr(session_writers, "record_drained", busy)
    mark_calls: list[dict] = []
    real_mark_stopped = session_writers.mark_stopped

    def spy_mark_stopped(tx, **kwargs):
        mark_calls.append(dict(kwargs))
        return real_mark_stopped(tx, **kwargs)

    monkeypatch.setattr(session_writers, "mark_stopped", spy_mark_stopped)
    output_calls: list[dict] = []
    real_record_output = session_writers.record_output

    def spy_record_output(tx, **kwargs):
        rec = dict(kwargs)
        result = real_record_output(tx, **kwargs)
        output_calls.append(rec)
        return result

    monkeypatch.setattr(session_writers, "record_output", spy_record_output)
    assert is_sqlite_locked(_typed_busy_error())

    eng = _live_resume_fixtures._open_engine(tmp_path)
    ready = tmp_path / "claude_g1.ready"
    script = _claude_sigterm_frame_script(tmp_path, "claude_p3a")
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        auth_reader=_live_resume_fixtures._fake_auth_reader,
        bound_usage_reader=_live_resume_fixtures._fake_bound_usage_reader,
        launch_builder=lambda gen_dir, **kw: {
            "argv": [sys.executable, "-u", str(script), str(ready)],
            "env": dict(os.environ),
        },
    )
    tracked = []
    pending = []

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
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
            pid = res["pid"]
            witness = res["process_witness"]
            spool = res["spool"]
            sess = h.sessions[uid]
            tracked.append(sess)
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")
            await _wait_for(ready.exists, timeout=5.0)

            busy.block(exec_id)
            os.kill(pid, signal.SIGTERM)
            exited_task = sess.tasks[3]
            await _wait_for(
                lambda: busy.attempts.get(exec_id, 0) >= 5 or exited_task.done(),
                timeout=20.0,
            )
            if exited_task.done():
                result = (await asyncio.gather(exited_task, return_exceptions=True))[0]
                pytest.fail(
                    "Claude exited() did not survive sustained typed SQLITE_BUSY through more than four "
                    f"retry intervals: attempts={busy.attempts.get(exec_id, 0)}, result={result!r}"
                )
            assert busy.attempts[exec_id] >= 5, busy.attempts
            span = busy.last_at[exec_id] - busy.first_at[exec_id]
            assert span >= 4.0, f"exited() made {busy.attempts[exec_id]} attempts over {span:.3f}s"

            # No early resident pop / no drained_event while record_drained is still refused.
            assert h.sessions.get(uid) is sess, "exited() popped the resident session while still retrying"
            assert not sess.drained_event.is_set(), "drained_event was set while record_drained was still refused"
            row = eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["drained_generation"] is None

            resume_task = asyncio.create_task(
                h.resume(
                    execution_id=exec_id,
                    expect_generation=1,
                    model="anthropic/claude-opus-4-6",
                    auto_initialize=False,
                    stop_grace_s=2.0,
                    kill_grace_s=1.0,
                )
            )
            pending.append(resume_task)
            await asyncio.sleep(0.3)
            assert not resume_task.done(), "concurrent Host.resume returned before the exit drain committed"
            assert h.sessions.get(uid) is sess and not sess.drained_event.is_set()

            g1_spool_size = Path(spool).stat().st_size
            assert g1_spool_size > 0
            busy.release(exec_id)
            res2 = await asyncio.wait_for(resume_task, timeout=12.0)
            pending.clear()
            assert res2["generation"] == 2 and res2["pid"] != pid
            row = eng.read(
                "SELECT generation, drained_generation, read_offset, context_tokens FROM sessions WHERE id = ?",
                (exec_id,),
            )[0]
            assert (row["generation"], row["drained_generation"], row["read_offset"], row["context_tokens"]) == (
                2, 1, 0, 512,
            ), dict(row)
            out_calls = [c for c in output_calls if c.get("session") == exec_id]
            assert any(
                c.get("context_tokens") == 512 and c.get("read_offset") == g1_spool_size
                for c in out_calls
            ), out_calls
            assert Path(spool).stat().st_size == 0
            assert mark_calls == [], f"exited() called mark_stopped: {mark_calls!r}"
            assert proc_mod.read_process(witness["pid"], witness["pid_start"], witness["boot_id"]) == "gone"

            sess2 = h.sessions.get(uid)
            if sess2 is not None:
                tracked.append(sess2)
                await h.stop_session(exec_id, 2, stop_grace_s=2.0, kill_grace_s=1.0)
                try:
                    await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
                except Exception:
                    pass
        finally:
            busy.release()
            for task in list(pending):
                if not task.done():
                    task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)
            await _cleanup_sessions(h, tmp_path / "cgroup", tracked)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


# ---------------------------------------------------------------------------------------------------------
# P3a — Neon: sustained typed SQLITE_BUSY across >4 retry intervals in exited(), concurrent Runtime._attach
# wait, no early resident pop, Room.neon_input_turn ended_without_reply on commit, no mark_stopped by
# exited(), lock release then g+1 without host restart.
# ---------------------------------------------------------------------------------------------------------
def test_p3a_neon_exited_survives_sustained_typed_sqlite_busy_and_input_turn_ends_without_reply(tmp_path, monkeypatch):
    monkeypatch.setattr(
        close_task.census, "by_binding", lambda *a, **k: {"processes": [], "unknown_proc_entries": []}
    )
    real_record_drained = session_writers.record_drained
    busy = _BusyRecordDrained(real_record_drained)
    monkeypatch.setattr(session_writers, "record_drained", busy)
    mark_calls: list[dict] = []
    real_mark_stopped = session_writers.mark_stopped

    def spy_mark_stopped(tx, **kwargs):
        mark_calls.append(dict(kwargs))
        return real_mark_stopped(tx, **kwargs)

    monkeypatch.setattr(session_writers, "mark_stopped", spy_mark_stopped)
    output_calls: list[dict] = []
    real_record_output = session_writers.record_output

    def spy_record_output(tx, **kwargs):
        rec = dict(kwargs)
        result = real_record_output(tx, **kwargs)
        output_calls.append(rec)
        return result

    monkeypatch.setattr(session_writers, "record_output", spy_record_output)
    assert is_sqlite_locked(_typed_busy_error())

    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    script = _neon_sigterm_frame_script(tmp_path, "neon_p3a", used=444)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=_neon_builder(tmp_path, cgroup_root, script),
        agy_scope_spawner=_neon_prompt_fixtures._plain_spawner,
    )
    tracked = []
    pending = []

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            res = await h.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=False,
            )
            exec_id = res["execution_id"]
            pid = res["pid"]
            witness = res["process_witness"]
            spool = res["spool"]
            sess = h.antigravity.sessions[uid]
            tracked.append(sess)
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="antigravity/gemini-4-neon")
            mid = _neon_prompt_fixtures._seed_passing(
                eng,
                session_id=exec_id,
                generation=1,
                native_id="rpc-p3a",
                witness={"pid": os.getpid(), "pid_start": 1, "boot_id": "p3a-claim"},
                key=f"p3a-neon:{uid}",
            )
            with eng.write("state") as tx:
                tx.execute(
                    "UPDATE messages SET state='passed', passed_seq=1, passed_at=? WHERE id=?",
                    (time.time(), mid),
                )
            room = Room(eng)
            before_turn = room.neon_input_turn(mid)
            assert before_turn["ok"], before_turn
            assert (before_turn["data"]["state"], before_turn["data"]["source"]) == ("turn_open", "neon_live")
            await _wait_for((tmp_path / "neon_g1.ready").exists, timeout=5.0)

            busy.block(exec_id)
            os.kill(pid, signal.SIGTERM)
            exited_task = sess.tasks[3]
            await _wait_for(
                lambda: busy.attempts.get(exec_id, 0) >= 5 or exited_task.done(),
                timeout=20.0,
            )
            if exited_task.done():
                result = (await asyncio.gather(exited_task, return_exceptions=True))[0]
                pytest.fail(
                    "Neon exited() did not survive sustained typed SQLITE_BUSY through more than four "
                    f"retry intervals: attempts={busy.attempts.get(exec_id, 0)}, result={result!r}"
                )
            assert busy.attempts[exec_id] >= 5, busy.attempts
            span = busy.last_at[exec_id] - busy.first_at[exec_id]
            assert span >= 4.0, f"exited() made {busy.attempts[exec_id]} attempts over {span:.3f}s"

            assert h.antigravity.sessions.get(uid) is sess, "exited() popped Neon resident while still retrying"
            assert not sess.drained_event.is_set(), "drained_event set while record_drained was refused"
            row = eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["drained_generation"] is None
            during_turn = room.neon_input_turn(mid)["data"]
            assert during_turn["state"] != "turn_ended", f"Neon turn ended before drain committed: {during_turn}"

            resume_task = asyncio.create_task(
                h.antigravity.resume(
                    execution_id=exec_id,
                    expect_generation=1,
                    live_replacement=False,
                    model="antigravity/gemini-4-neon",
                    auto_setup=False,
                    stop_grace_s=2.0,
                    kill_grace_s=1.0,
                )
            )
            pending.append(resume_task)
            await asyncio.sleep(0.3)
            assert not resume_task.done(), "concurrent Runtime._attach returned before exit drain committed"
            assert h.antigravity.sessions.get(uid) is sess and not sess.drained_event.is_set()

            g1_spool_size = Path(spool).stat().st_size
            assert g1_spool_size > 0
            busy.release(exec_id)
            res2 = await asyncio.wait_for(resume_task, timeout=12.0)
            pending.clear()
            assert res2["generation"] == 2 and res2["pid"] != pid
            row = eng.read(
                "SELECT generation, drained_generation, read_offset, context_tokens, context_window "
                "FROM sessions WHERE id = ?",
                (exec_id,),
            )[0]
            assert (
                row["generation"],
                row["drained_generation"],
                row["read_offset"],
                row["context_tokens"],
                row["context_window"],
            ) == (2, 1, 0, 444, 1048576), dict(row)
            out_calls = [c for c in output_calls if c.get("session") == exec_id]
            assert any(
                c.get("context_tokens") == 444 and c.get("read_offset") == g1_spool_size
                for c in out_calls
            ), out_calls
            assert Path(spool).stat().st_size == 0
            assert mark_calls == [], f"exited() called mark_stopped: {mark_calls!r}"

            after_turn = room.neon_input_turn(mid)
            assert after_turn["ok"], after_turn
            data = after_turn["data"]
            assert (
                data["state"],
                data["source"],
                data["outcome"],
            ) == ("turn_ended", "generation_drained", "ended_without_reply"), data
            assert proc_mod.read_process(witness["pid"], witness["pid_start"], witness["boot_id"]) == "gone"
            sess2 = h.antigravity.sessions.get(uid)
            if sess2 is not None:
                tracked.append(sess2)
                await h.antigravity.close(
                    execution_id=exec_id, generation=2, stop_grace_s=2.0, kill_grace_s=1.0
                )
                try:
                    await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
                except Exception:
                    pass
        finally:
            busy.release()
            for task in list(pending):
                if not task.done():
                    task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)
            await _cleanup_sessions(h, cgroup_root, tracked)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


# ---------------------------------------------------------------------------------------------------------
# P3a — Claude: host.stopping mid-retry exits cleanly without writing record_drained; successor
# adoption.adopt_all + adoption.start drains the gone row at boot.
# ---------------------------------------------------------------------------------------------------------
def test_p3a_claude_host_stopping_exits_retry_cleanly_and_successor_adoption_drains(tmp_path, monkeypatch):
    _live_resume_fixtures._bind_f1_x1(tmp_path, monkeypatch, "_f1_p3a_claude_stop")
    monkeypatch.setattr(
        close_task.census, "by_binding", lambda *a, **k: {"processes": [], "unknown_proc_entries": []}
    )
    real_record_drained = session_writers.record_drained
    busy = _BusyRecordDrained(real_record_drained)
    monkeypatch.setattr(session_writers, "record_drained", busy)
    eng = _live_resume_fixtures._open_engine(tmp_path)
    ready = tmp_path / "claude_stop.ready"
    script = _claude_sigterm_frame_script(tmp_path, "claude_p3a_stop")
    root = tmp_path / "host"
    h1 = host_mod.Host(
        root=root,
        socket_path=tmp_path / "h1.sock",
        engine_store=eng,
        auth_reader=_live_resume_fixtures._fake_auth_reader,
        bound_usage_reader=_live_resume_fixtures._fake_bound_usage_reader,
        launch_builder=lambda gen_dir, **kw: {
            "argv": [sys.executable, "-u", str(script), str(ready)],
            "env": dict(os.environ),
        },
    )
    state = {"uid": None, "exec_id": None, "sess": None, "witness": None}
    tracked = []

    async def stage1():
        tail_task = asyncio.create_task(channels.tail_tick(h1))
        try:
            uid = str(uuid.uuid4())
            res = await h1.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=False,
            )
            exec_id = res["execution_id"]
            state.update(uid=uid, exec_id=exec_id, witness=res["process_witness"])
            sess = h1.sessions[uid]
            state["sess"] = sess
            tracked.append(sess)
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")
            await _wait_for(ready.exists, timeout=5.0)

            busy.block(exec_id)
            os.kill(res["pid"], signal.SIGTERM)
            exited_task = sess.tasks[3]
            await _wait_for(
                lambda: busy.attempts.get(exec_id, 0) >= 1 or exited_task.done(), timeout=10.0
            )
            h1.stopping = True
            c_done, n_done = (None, None)
            results = await asyncio.wait_for(
                asyncio.gather(exited_task, return_exceptions=True), timeout=8.0
            )
            assert results[0] is None, f"Claude exited() did not exit cleanly on host.stopping: {results[0]!r}"
            row = eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["drained_generation"] is None, "host.stopping retry wrote record_drained instead of exiting"
            assert sess.drained_event.is_set() and uid not in h1.sessions
            assert busy.attempts[exec_id] >= 1
        finally:
            busy.release()
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)
            await _cleanup_sessions(h1, tmp_path / "cgroup", tracked)

    h2 = None
    try:
        try:
            asyncio.run(stage1())
        finally:
            h1.close_stores()

        h2 = host_mod.Host(
            root=root,
            socket_path=tmp_path / "h2.sock",
            engine_store=eng,
            auth_reader=_live_resume_fixtures._fake_auth_reader,
            bound_usage_reader=_live_resume_fixtures._fake_bound_usage_reader,
            launch_builder=lambda gen_dir, **kw: {
                "argv": [sys.executable, "-u", str(script), str(ready)],
                "env": dict(os.environ),
            },
        )
        exec_id = state["exec_id"]
        uid = state["uid"]
        assert exec_id in h2.warm["ended"], h2.warm

        async def stage2():
            await adoption.start(h2)
            await _wait_for(
                lambda: eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (exec_id,))[0][
                    "drained_generation"
                ] == 1
                and uid not in h2.sessions,
                timeout=6.0,
            )

        asyncio.run(stage2())
        row = eng.read("SELECT drained_generation, context_tokens FROM sessions WHERE id = ?", (exec_id,))[0]
        assert row["drained_generation"] == 1 and row["context_tokens"] == 512, dict(row)
        assert proc_mod.read_process(
            state["witness"]["pid"], state["witness"]["pid_start"], state["witness"]["boot_id"]
        ) == "gone"
    finally:
        if h2 is not None:
            h2.close_stores()
        eng.close()


# ---------------------------------------------------------------------------------------------------------
# P3a — Neon: host.stopping mid-retry exits cleanly without writing record_drained; successor adoption
# drains the gone row (pgrp + scope emptied proof at boot).
# ---------------------------------------------------------------------------------------------------------
def test_p3a_neon_host_stopping_exits_retry_cleanly_and_successor_adoption_drains(tmp_path, monkeypatch):
    real_record_drained = session_writers.record_drained
    busy = _BusyRecordDrained(real_record_drained)
    monkeypatch.setattr(session_writers, "record_drained", busy)
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    script = _neon_sigterm_frame_script(tmp_path, "neon_p3a_stop", used=444)
    root = tmp_path / "host"

    def host_kwargs():
        return dict(
            root=root,
            engine_store=eng,
            agy_launch_builder=_neon_builder(tmp_path, cgroup_root, script),
            agy_scope_spawner=_neon_prompt_fixtures._plain_spawner,
        )

    h1 = host_mod.Host(socket_path=tmp_path / "h1.sock", **host_kwargs())
    state = {"uid": None, "exec_id": None, "witness": None}
    tracked = []

    async def stage1():
        tail_task = asyncio.create_task(channels.tail_tick(h1))
        try:
            uid = str(uuid.uuid4())
            res = await h1.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=False,
            )
            exec_id = res["execution_id"]
            state.update(uid=uid, exec_id=exec_id, witness=res["process_witness"])
            sess = h1.antigravity.sessions[uid]
            tracked.append(sess)
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="antigravity/gemini-4-neon")
            await _wait_for((tmp_path / "neon_g1.ready").exists, timeout=5.0)

            busy.block(exec_id)
            os.kill(res["pid"], signal.SIGTERM)
            exited_task = sess.tasks[3]
            await _wait_for(
                lambda: busy.attempts.get(exec_id, 0) >= 1 or exited_task.done(), timeout=10.0
            )
            h1.stopping = True
            results = await asyncio.wait_for(
                asyncio.gather(exited_task, return_exceptions=True), timeout=8.0
            )
            assert results[0] is None, f"Neon exited() did not exit cleanly on host.stopping: {results[0]!r}"
            row = eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["drained_generation"] is None, "host.stopping retry wrote record_drained instead of exiting"
            assert sess.drained_event.is_set() and uid not in h1.antigravity.sessions
            assert busy.attempts[exec_id] >= 1
        finally:
            busy.release()
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)
            await _cleanup_sessions(h1, cgroup_root, tracked)

    h2 = None
    try:
        try:
            asyncio.run(stage1())
        finally:
            h1.close_stores()

        h2 = host_mod.Host(socket_path=tmp_path / "h2.sock", **host_kwargs())
        exec_id = state["exec_id"]
        uid = state["uid"]
        assert exec_id in h2.warm["ended"], h2.warm

        async def stage2():
            await adoption.start(h2)
            await _wait_for(
                lambda: eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (exec_id,))[0][
                    "drained_generation"
                ] == 1
                and uid not in h2.antigravity.sessions,
                timeout=6.0,
            )

        asyncio.run(stage2())
        row = eng.read("SELECT drained_generation, context_tokens FROM sessions WHERE id = ?", (exec_id,))[0]
        assert row["drained_generation"] == 1 and row["context_tokens"] == 444, dict(row)
        assert proc_mod.read_process(
            state["witness"]["pid"], state["witness"]["pid_start"], state["witness"]["boot_id"]
        ) == "gone"
    finally:
        if h2 is not None:
            h2.close_stores()
        eng.close()


# =========================================================================================================
# P3b — Neon non-resident live_replacement Runtime._attach seam (g_state == "alive", old_session is None)
# =========================================================================================================
def _make_p3b_host(tmp_path: Path, eng: EngineStore, cgroup_root: Path, built: list[int]):
    g2_script = tmp_path / "neon_p3b_g2.py"
    g2_script.write_text(
        "import pathlib, signal, sys, time\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "def on_term(signum, frame):\n"
        "    if cg_events.exists():\n"
        "        cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )

    def builder(*, execution_id, generation, run_dir, host_socket, binding):
        built.append(int(generation))
        unit = antigravity.neon_scope_unit_name(execution_id[4:], generation)
        ev = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        return {
            "argv": [sys.executable, "-u", str(g2_script), str(ev)],
            "env": dict(os.environ),
            "mcp_servers": [],
        }

    return host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=builder,
        agy_scope_spawner=_neon_attach_fixtures._fake_scope_spawner(cgroup_root),
        cgroup_root=cgroup_root,
    )


def _seed_and_spawn_live_neon(
    tmp_path: Path,
    eng: EngineStore,
    cgroup_root: Path,
    *,
    script: Path,
    script_args,
    scope: bool = True,
    spool_rel: str | None = None,
    read_offset: int = 0,
):
    """Seed one live generation-1 Neon row with a real child process but no resident Native."""
    uid = str(uuid.uuid4())
    exec_id = f"agy-{uid}"
    session_dir = tmp_path / "host" / "antigravity" / uid
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "system-prompt.txt").write_text("", encoding="utf-8")
    gen_dir = session_dir / "g000001"
    gen_dir.mkdir(mode=0o700, exist_ok=True)
    scope_events = _scope_events_path(cgroup_root, uid, 1)
    spawner = None
    if scope:
        base = _neon_attach_fixtures._fake_scope_spawner(cgroup_root)
        scope_unit = antigravity.neon_scope_unit_name(uid, 1)

        def spawner(argv, **kw):  # type: ignore[no-redef]
            return base(argv, scope_unit=scope_unit, **kw)

    args = script_args(scope_events)
    process = channels.spawn(
        [sys.executable, "-u", str(script), *args],
        run_dir=gen_dir,
        cwd=str(tmp_path),
        env=dict(os.environ),
        spawner=spawner,
    )
    proof = process.proof
    spool_path = str(session_dir / spool_rel) if spool_rel is not None else str(gen_dir / "stdout.bin")
    with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
        session_writers.start(
            tx,
            core_row={
                "id": exec_id,
                "engine": "antigravity",
                "program": None,
                "socket": None,
                "parent": None,
                "role": "worker",
                "model": None,
                "requested_model": "antigravity/gemini-4-neon",
                "generation": 1,
                "pid": None,
                "pid_start": None,
                "boot_id": proof["boot_id"],
                "binding_sha256": "a" * 64,
                "spool": None,
                "read_offset": None,
                "seat": None,
                "holds_seat": 0,
                "covered_seq": 0,
                "program_kind": "freestanding",
                "run_dir": str(session_dir),
                "cwd": str(tmp_path),
                "effort": "xhigh",
                "close_on_done": 0,
            },
        )
        session_writers.record_process(
            tx,
            session=exec_id,
            generation=1,
            pid=proof["pid"],
            pid_start=proof["pid_start"],
            spool=spool_path,
            run_scope=process.run_scope,
        )
    with eng.write("state") as tx:
        session_writers.confirm_model(tx, session=exec_id, generation=1, model="antigravity/gemini-4-neon")
        if read_offset:
            tx.execute("UPDATE sessions SET read_offset = ? WHERE id = ?", (read_offset, exec_id))
    process.start()
    return {
        "uid": uid,
        "exec_id": exec_id,
        "session_dir": session_dir,
        "gen_dir": gen_dir,
        "process": process,
        "spool": spool_path,
        "run_scope": process.run_scope,
        "proof": proof,
    }


async def _shutdown_p3b(h, cgroup_root: Path, g1, *, extra_pids=()) -> None:
    for sess in list(h.antigravity.sessions.values()):
        scope = getattr(sess, "run_scope", None)
        try:
            rows = h.engine_store.read("SELECT run_scope FROM sessions WHERE id = ?", (sess.execution_id,))
            if rows:
                scope = rows[0]["run_scope"] or scope
        except Exception:
            pass
        if scope:
            ev = Path(cgroup_root) / str(scope).lstrip("/") / "cgroup.events"
            try:
                ev.write_text("populated 0\nfrozen 0\n", encoding="utf-8")
            except OSError:
                pass
        try:
            await asyncio.wait_for(
                h.antigravity.close(
                    execution_id=sess.execution_id,
                    generation=sess.generation,
                    stop_grace_s=0.4,
                    kill_grace_s=0.4,
                ),
                timeout=4.0,
            )
        except Exception:
            try:
                sess.process.terminate()
            except Exception:
                pass
        try:
            await asyncio.wait_for(sess.drained_event.wait(), timeout=2.0)
        except Exception:
            pass
        tasks = getattr(sess, "tasks", []) or []
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=4.0)
            except Exception:
                pass
        try:
            sess.process.close_readers()
        except Exception:
            pass
    proc1 = None if g1 is None else g1.get("process")
    if proc1 is not None:
        if proc1.returncode is None:
            try:
                proc1.terminate()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc1.wait(), timeout=2.0)
            except Exception:
                pass
        if proc1.pid:
            try:
                os.killpg(proc1.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            proc1.close_readers()
        except Exception:
            pass
    for pid in extra_pids:
        if pid:
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError:
                pass


def test_p3b_neon_nonresident_live_replacement_replays_spool_frames_without_activity(tmp_path, monkeypatch):
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    built: list[int] = []
    h = _make_p3b_host(tmp_path, eng, cgroup_root, built)

    drain_calls: list[dict] = []
    real_record_drained = session_writers.record_drained

    def spy_drain(tx, **kwargs):
        drain_calls.append(dict(kwargs))
        return real_record_drained(tx, **kwargs)

    monkeypatch.setattr(session_writers, "record_drained", spy_drain)
    output_calls: list[dict] = []
    real_record_output = session_writers.record_output

    def spy_output(tx, **kwargs):
        rec = dict(kwargs)
        result = real_record_output(tx, **kwargs)
        output_calls.append(rec)
        return result

    monkeypatch.setattr(session_writers, "record_output", spy_output)

    ready = tmp_path / "p3b_replay.ready"
    script = tmp_path / "neon_p3b_replay.py"
    script.write_text(
        "import json, pathlib, signal, sys, time\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "ready = pathlib.Path(sys.argv[2])\n"
        "def on_term(signum, frame):\n"
        "    print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'update':{'sessionUpdate':'usage_update','size':1048576,'used':333}}}), flush=True)\n"
        "    print(json.dumps({'jsonrpc':'2.0','id':'rpc-nonresident','result':{'stopReason':'end_turn'}}), flush=True)\n"
        "    sys.stdout.write(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':'tail'}}}}))\n"
        "    sys.stdout.flush()\n"
        "    if cg_events.exists():\n"
        "        cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "ready.write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    state = {"g1": None}

    async def scenario():
        try:
            g1 = _seed_and_spawn_live_neon(
                tmp_path,
                eng,
                cgroup_root,
                script=script,
                script_args=lambda ev: (str(ev), str(ready)),
            )
            state["g1"] = g1
            mid = _neon_prompt_fixtures._seed_passing(
                eng,
                session_id=g1["exec_id"],
                generation=1,
                native_id="rpc-nonresident",
                witness={"pid": os.getpid(), "pid_start": 1, "boot_id": "p3b-claim"},
                key=f"p3b-replay:{g1['uid']}",
            )
            with eng.write("state") as tx:
                tx.execute(
                    "UPDATE messages SET state='passed', passed_seq=1, passed_at=? WHERE id=?",
                    (time.time(), mid),
                )
            await _wait_for(ready.exists, timeout=5.0)

            real_stop = close_task.stop_generation
            pre_retire_spool: dict[str, int] = {}

            async def stop_and_reap(owner, session_id, generation, **kwargs):
                result = await real_stop(owner, session_id, generation, **kwargs)
                if session_id == g1["exec_id"] and generation == 1:
                    # The positive pgrp proof needs our private child reaped, not
                    # merely a readable pidfd whose callback is still queued.
                    await g1["process"].wait()
                    pre_retire_spool["size"] = Path(g1["spool"]).stat().st_size
                return result

            monkeypatch.setattr(close_task, "stop_generation", stop_and_reap)
            res = await h.antigravity.resume(
                execution_id=g1["exec_id"],
                expect_generation=1,
                live_replacement=True,
                model="antigravity/gemini-4-neon",
                auto_setup=False,
                stop_grace_s=2.0,
                kill_grace_s=1.0,
            )
            spool_size = pre_retire_spool.get("size", 0)
            assert spool_size > 0, "real child wrote no spool bytes"
            assert Path(g1["spool"]).stat().st_size == 0
            assert res["generation"] == 2 and res["pid"] != g1["proof"]["pid"]

            assert output_calls, "process=None replay performed no record_output commit (skip-only replay)"
            assert all(call.get("activity_at") is None for call in output_calls), (
                f"process=None replay fabricated activity_at: {output_calls!r}"
            )
            offsets = [call["read_offset"] for call in output_calls]
            assert offsets == sorted(offsets) and len(set(offsets)) == len(offsets), offsets
            assert offsets[-1] == spool_size, (offsets, spool_size)
            usage = [
                c for c in output_calls if c.get("context_tokens") == 333 and c.get("context_window") == 1048576
            ]
            assert usage, f"replay did not project usage_update: {output_calls!r}"
            reply_calls = [c for c in output_calls if c.get("neon_replies")]
            assert len(reply_calls) == 1 and len(reply_calls[0]["neon_replies"]) == 1, reply_calls
            rpc_id, replied_at, reply_error = reply_calls[0]["neon_replies"][0]
            assert (rpc_id, reply_error) == ("rpc-nonresident", None), reply_calls
            assert isinstance(replied_at, float) and replied_at > 0

            row = eng.read(
                "SELECT generation, drained_generation, pid, read_offset, context_tokens, context_window "
                "FROM sessions WHERE id = ?",
                (g1["exec_id"],),
            )[0]
            assert row["generation"] == 2 and row["drained_generation"] == 1 and row["pid"] == res["pid"], dict(row)
            assert row["read_offset"] == 0, dict(row)
            assert row["context_tokens"] == 333 and row["context_window"] == 1048576, dict(row)
            msg = eng.read("SELECT state, replied_at, reply_error FROM messages WHERE id = ?", (mid,))[0]
            assert msg["state"] == "passed" and msg["replied_at"] == replied_at and msg["reply_error"] is None, dict(msg)
            turn = Room(eng).neon_input_turn(mid)
            assert turn["ok"], turn
            data = turn["data"]
            assert (data["state"], data["source"], data["outcome"]) == (
                "turn_ended", "neon_reply", "succeeded",
            ), data
            assert data["replied_at"] == replied_at and data["error"] is None, data
            assert [(c["session"], c["generation"]) for c in drain_calls] == [(g1["exec_id"], 1)], drain_calls

            # Shared _prove_neon_drain: looked up at runtime strictly AFTER the seam was exercised.
            prove = getattr(antigravity, "_prove_neon_drain", None)
            assert callable(prove), "antigravity._prove_neon_drain shared drain-proof helper is missing"
            boot_path = Path(proc_mod.BOOT_ID_PATH)
            boot_id = g1["proof"]["boot_id"]
            assert prove(g1["proof"]["pid"], g1["run_scope"], boot_id, boot_id_path=boot_path, cgroup_root=cgroup_root) == (True, None)
            assert prove(g1["proof"]["pid"], None, boot_id, boot_id_path=boot_path, cgroup_root=cgroup_root) == (True, None)
            probe_name = "oc-neon-p3b-populated.scope"
            probe_dir = cgroup_root / "engine-room.slice" / probe_name
            probe_dir.mkdir(parents=True, exist_ok=True)
            (probe_dir / "cgroup.events").write_text("populated 1\nfrozen 0\n", encoding="utf-8")
            assert prove(
                g1["proof"]["pid"],
                f"/engine-room.slice/{probe_name}",
                boot_id,
                boot_id_path=boot_path,
                cgroup_root=cgroup_root,
            ) == (False, "scope_populated")
            dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
            try:
                assert prove(
                    dummy.pid, None, boot_id, boot_id_path=boot_path, cgroup_root=cgroup_root
                ) == (False, "pgrp_not_empty")
            finally:
                dummy.terminate()
                dummy.wait(timeout=5)
        finally:
            await _shutdown_p3b(h, cgroup_root, state["g1"])

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_p3b_neon_nonresident_live_replacement_missing_spool_withholds_drain(tmp_path, monkeypatch):
    monkeypatch.setattr(
        close_task.census, "by_binding", lambda *a, **k: {"processes": [], "unknown_proc_entries": []}
    )
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    built: list[int] = []
    h = _make_p3b_host(tmp_path, eng, cgroup_root, built)
    drain_calls: list[dict] = []
    real_record_drained = session_writers.record_drained

    def spy_drain(tx, **kwargs):
        drain_calls.append(dict(kwargs))
        return real_record_drained(tx, **kwargs)

    monkeypatch.setattr(session_writers, "record_drained", spy_drain)
    ready = tmp_path / "p3b_missing.ready"
    script = tmp_path / "neon_p3b_plain.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "ready = pathlib.Path(sys.argv[1])\n"
        "ready.write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    state = {"g1": None}

    async def scenario():
        try:
            g1 = _seed_and_spawn_live_neon(
                tmp_path,
                eng,
                cgroup_root,
                script=script,
                script_args=lambda _ev: (str(ready),),
                scope=False,
                spool_rel="g000001/missing-stdout.bin",
            )
            state["g1"] = g1
            await _wait_for(ready.exists, timeout=5.0)
            with pytest.raises(FileNotFoundError):
                await h.antigravity.resume(
                    execution_id=g1["exec_id"],
                    expect_generation=1,
                    live_replacement=True,
                    model="antigravity/gemini-4-neon",
                    auto_setup=False,
                    stop_grace_s=1.0,
                    kill_grace_s=0.5,
                )
            assert built == [], f"successor generation spawned despite missing spool: {built}"
            assert drain_calls == [], f"record_drained called despite missing spool: {drain_calls}"
            row = eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (g1["exec_id"],))[0]
            assert row["drained_generation"] is None
        finally:
            await _shutdown_p3b(h, cgroup_root, state["g1"])

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_p3b_neon_nonresident_live_replacement_short_spool_withholds_drain(tmp_path, monkeypatch):
    monkeypatch.setattr(
        close_task.census, "by_binding", lambda *a, **k: {"processes": [], "unknown_proc_entries": []}
    )
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    built: list[int] = []
    h = _make_p3b_host(tmp_path, eng, cgroup_root, built)
    drain_calls: list[dict] = []
    real_record_drained = session_writers.record_drained

    def spy_drain(tx, **kwargs):
        drain_calls.append(dict(kwargs))
        return real_record_drained(tx, **kwargs)

    monkeypatch.setattr(session_writers, "record_drained", spy_drain)
    ready = tmp_path / "p3b_short.ready"
    script = tmp_path / "neon_p3b_plain_short.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "ready = pathlib.Path(sys.argv[1])\n"
        "ready.write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    state = {"g1": None}

    async def scenario():
        try:
            g1 = _seed_and_spawn_live_neon(
                tmp_path,
                eng,
                cgroup_root,
                script=script,
                script_args=lambda _ev: (str(ready),),
                scope=False,
                spool_rel="g000001/short-stdout.bin",
                read_offset=999,
            )
            state["g1"] = g1
            (g1["gen_dir"] / "short-stdout.bin").write_bytes(b"0123456789")
            await _wait_for(ready.exists, timeout=5.0)
            with pytest.raises(channels.ShortFile):
                await h.antigravity.resume(
                    execution_id=g1["exec_id"],
                    expect_generation=1,
                    live_replacement=True,
                    model="antigravity/gemini-4-neon",
                    auto_setup=False,
                    stop_grace_s=1.0,
                    kill_grace_s=0.5,
                )
            assert built == [], f"successor generation spawned despite ShortFile: {built}"
            assert drain_calls == [], f"record_drained called despite ShortFile: {drain_calls}"
            row = eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (g1["exec_id"],))[0]
            assert row["drained_generation"] is None
        finally:
            await _shutdown_p3b(h, cgroup_root, state["g1"])

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_p3b_neon_nonresident_live_replacement_populated_scope_withholds_drain(tmp_path, monkeypatch):
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    built: list[int] = []
    h = _make_p3b_host(tmp_path, eng, cgroup_root, built)
    drain_calls: list[dict] = []
    real_record_drained = session_writers.record_drained

    def spy_drain(tx, **kwargs):
        drain_calls.append(dict(kwargs))
        return real_record_drained(tx, **kwargs)

    monkeypatch.setattr(session_writers, "record_drained", spy_drain)
    ready = tmp_path / "p3b_pop.ready"
    script = tmp_path / "neon_p3b_populated_scope.py"
    script.write_text(
        "import pathlib, signal, sys, time\n"
        "ready = pathlib.Path(sys.argv[2])\n"
        "def on_term(signum, frame):\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "ready.write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    state = {"g1": None}

    async def scenario():
        try:
            g1 = _seed_and_spawn_live_neon(
                tmp_path,
                eng,
                cgroup_root,
                script=script,
                script_args=lambda ev: (str(ev), str(ready)),
                scope=True,
            )
            state["g1"] = g1
            await _wait_for(ready.exists, timeout=5.0)
            with pytest.raises(host_mod.SendBusy) as excinfo:
                await h.antigravity.resume(
                    execution_id=g1["exec_id"],
                    expect_generation=1,
                    live_replacement=True,
                    model="antigravity/gemini-4-neon",
                    auto_setup=False,
                    stop_grace_s=1.0,
                    kill_grace_s=0.5,
                )
            assert excinfo.value.code == "scope_not_emptied", excinfo.value
            assert built == [], f"successor generation spawned despite populated scope: {built}"
            assert drain_calls == [], f"record_drained called despite populated scope: {drain_calls}"
            row = eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (g1["exec_id"],))[0]
            assert row["drained_generation"] is None
            # Shared _prove_neon_drain (runtime lookup only after exercising the seam).
            prove = getattr(antigravity, "_prove_neon_drain", None)
            assert callable(prove), "antigravity._prove_neon_drain shared drain-proof helper is missing"
            assert prove(
                g1["proof"]["pid"],
                g1["run_scope"],
                g1["proof"]["boot_id"],
                boot_id_path=Path(proc_mod.BOOT_ID_PATH),
                cgroup_root=cgroup_root,
            ) == (False, "scope_populated")
        finally:
            await _shutdown_p3b(h, cgroup_root, state["g1"])

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_p3b_neon_nonresident_live_replacement_nonempty_pgrp_withholds_drain(tmp_path, monkeypatch):
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    built: list[int] = []
    h = _make_p3b_host(tmp_path, eng, cgroup_root, built)
    drain_calls: list[dict] = []
    real_record_drained = session_writers.record_drained

    def spy_drain(tx, **kwargs):
        drain_calls.append(dict(kwargs))
        return real_record_drained(tx, **kwargs)

    monkeypatch.setattr(session_writers, "record_drained", spy_drain)
    ready = tmp_path / "p3b_pgrp.ready"
    grand_pid_file = tmp_path / "p3b_pgrp_grandchild.pid"
    script = tmp_path / "neon_p3b_pgrp.py"
    script.write_text(
        "import json, pathlib, signal, subprocess, sys, time\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "ready = pathlib.Path(sys.argv[2])\n"
        "pid_file = pathlib.Path(sys.argv[3])\n"
        "grand = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "pid_file.write_text(str(grand.pid), encoding='utf-8')\n"
        "def on_term(signum, frame):\n"
        "    if cg_events.exists():\n"
        "        cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "ready.write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    state = {"g1": None}

    async def scenario():
        try:
            g1 = _seed_and_spawn_live_neon(
                tmp_path,
                eng,
                cgroup_root,
                script=script,
                script_args=lambda ev: (str(ev), str(ready), str(grand_pid_file)),
                scope=True,
            )
            state["g1"] = g1
            await _wait_for(ready.exists, timeout=5.0)
            with pytest.raises(host_mod.SendBusy) as excinfo:
                await h.antigravity.resume(
                    execution_id=g1["exec_id"],
                    expect_generation=1,
                    live_replacement=True,
                    model="antigravity/gemini-4-neon",
                    auto_setup=False,
                    stop_grace_s=1.0,
                    kill_grace_s=0.5,
                )
            assert excinfo.value.code in ("generation_end_not_known", "scope_not_emptied"), excinfo.value
            assert built == [], f"successor generation spawned despite non-empty pgrp: {built}"
            assert drain_calls == [], f"record_drained called despite non-empty pgrp: {drain_calls}"
            row = eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (g1["exec_id"],))[0]
            assert row["drained_generation"] is None
            # Shared _prove_neon_drain: scope emptied, but the process group still holds a live member.
            prove = getattr(antigravity, "_prove_neon_drain", None)
            assert callable(prove), "antigravity._prove_neon_drain shared drain-proof helper is missing"
            assert prove(
                g1["proof"]["pid"],
                g1["run_scope"],
                g1["proof"]["boot_id"],
                boot_id_path=Path(proc_mod.BOOT_ID_PATH),
                cgroup_root=cgroup_root,
            ) == (False, "pgrp_not_empty")
        finally:
            grand_pid = None
            try:
                if grand_pid_file.exists():
                    grand_pid = int(grand_pid_file.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                grand_pid = None
            await _shutdown_p3b(h, cgroup_root, state["g1"], extra_pids=(grand_pid,) if grand_pid else ())

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_operator_replace_live_refuses_a_fatal_undrained_claude_spool(tmp_path, monkeypatch):
    """Pin the operator-clear deviation ruled on in M-31232; never invent a drain receipt."""
    _live_resume_fixtures._bind_f1_x1(tmp_path, monkeypatch, "_f1_fatal_operator_replace")
    monkeypatch.setattr(
        close_task.census, "by_binding", lambda *a, **k: {"processes": [], "unknown_proc_entries": []},
    )
    eng = _live_resume_fixtures._open_engine(tmp_path)
    built = []

    def builder(gen_dir, **kwargs):
        built.append(kwargs["generation"])
        return {
            "argv": [sys.executable, "-u", "-c",
                     "import time; print('corrupt native frame', flush=True); time.sleep(120)"],
            "env": dict(os.environ),
        }

    h = host_mod.Host(
        root=tmp_path / "host", socket_path=tmp_path / "h.sock", engine_store=eng,
        auth_reader=_live_resume_fixtures._fake_auth_reader,
        bound_usage_reader=_live_resume_fixtures._fake_bound_usage_reader,
        launch_builder=builder,
    )
    tracked = []

    async def scenario():
        tail = asyncio.create_task(channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            launched = await h.launch(
                native_uuid=uid, cwd=str(tmp_path), model="anthropic/claude-opus-4-6",
                effort="high", system_prompt="", auto_initialize=False,
            )
            execution_id = launched["execution_id"]
            session = h.sessions[uid]
            tracked.append(session)
            with eng.write("state") as tx:
                session_writers.confirm_model(
                    tx, session=execution_id, generation=1, model="anthropic/claude-opus-4-6",
                )
            await _wait_for(lambda: session.tasks[1].done())
            assert isinstance(session.tasks[1].exception(), json.JSONDecodeError)
            assert session.reader_error is not None
            assert session.process.returncode is None
            with pytest.raises(host_mod.SendBusy) as refused:
                await h.resume(
                    execution_id=execution_id, expect_generation=1, live_replacement=True,
                    model="anthropic/claude-opus-4-6", auto_initialize=False,
                    stop_grace_s=1.0, kill_grace_s=0.5,
                )
            assert refused.value.code == "generation_end_not_known"
            assert session.process.returncode is not None
            assert session.drained_event.is_set()
            row = eng.read("SELECT * FROM sessions WHERE id = ?", (execution_id,))[0]
            assert row["drained_generation"] is None
            assert row["generation"] == 2 and row["pid"] is None
            assert built == [1], "Admission must not spawn a successor without the required end proof."
            with pytest.raises(json.JSONDecodeError):
                host_mod._drain_spool_file_to_eof(
                    h, execution_id, 1, launched["spool"], 0,
                    applied_model="anthropic/claude-opus-4-6",
                )
            assert eng.read(
                "SELECT drained_generation FROM sessions WHERE id = ?", (execution_id,),
            )[0]["drained_generation"] is None
        finally:
            await _cleanup_sessions(h, tmp_path / "cgroup", tracked)
            tail.cancel()
            await asyncio.gather(tail, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
