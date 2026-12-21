"""Neon native steering, explicit queued delivery, exact replies and fixed login ownership."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import antigravity, census, channels, host as host_mod
from engine.room import Room
from engine.state import park_write_modules, messages, sessions as session_writers
from engine.store import Store as EngineStore


def _open_engine(tmp_path: Path) -> EngineStore:
    return _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")


def _plain_spawner(argv, *, scope_unit, cwd, env, stdin, stdout, stderr, pass_fds=()):
    child = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
        close_fds=True,
        pass_fds=pass_fds,
    )
    return (child, None)


def _seed_sender(tx) -> None:
    if tx.execute("SELECT 1 FROM sessions WHERE id = 'ses_sender'").fetchone() is None:
        session_writers.start(
            tx,
            core_row={
                "id": "ses_sender",
                "engine": "opencode",
                "program": None,
                "socket": None,
                "parent": None,
                "role": "manager",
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


def _seed_passing(
    eng: EngineStore,
    *,
    session_id: str,
    generation: int,
    native_id: str,
    witness: dict,
    key: str,
    body: str = "hello",
    delivery: str = "steer",
) -> int:
    with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
        _seed_sender(tx)
        msg, _ = messages.insert_message(
            tx,
            key=key,
            kind="steer",
            sender="ses_sender",
            to=session_id,
            body=body,
            delivery=delivery,
        )
        tx.execute(
            """UPDATE messages
               SET state = 'passing', passed_to = ?, native_id = ?, generation = ?,
                   marked_at = ?, claim_pid = ?, claim_start = ?, claim_boot = ?, claims = 1
               WHERE id = ?""",
            (
                session_id,
                native_id,
                generation,
                time.time(),
                witness["pid"],
                witness["pid_start"],
                witness["boot_id"],
                msg["id"],
            ),
        )
        return int(msg["id"])


async def _wait_until(predicate, *, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition timed out")
        await asyncio.sleep(0.02)


def test_reply_recorded_on_row_by_native_id_and_generation(tmp_path):
    eng = _open_engine(tmp_path)
    script = tmp_path / "agy_reply.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('method') == 'session/prompt':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':{'stopReason':'end_turn'}}), flush=True)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ), "mcp_servers": []},
        agy_scope_spawner=_plain_spawner,
    )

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
            sess = h.antigravity.sessions[uid]
            sess.engine_session_id = "conv-r1"
            sess.setup_complete = True
            sess.ready.set()

            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-r1"}
            # Seed an unrelated row in generation=2 with the same native_id to verify generation pinning!
            with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
                _seed_sender(tx)
                m_other, _ = messages.insert_message(
                    tx, key="other-gen", kind="steer", sender="ses_sender", to=exec_id, body="old", delivery="steer"
                )
                tx.execute(
                    "UPDATE messages SET state='passed', passed_to=?, native_id='rpc-1', generation=2, replied_at=NULL WHERE id=?",
                    (exec_id, m_other["id"]),
                )

            m1 = _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-1", witness=w, key="k-r1")
            ans = await sess.send(generation=1, message_id=m1, native_id="rpc-1", witness=w, text="ping", delivery="steer")
            assert ans["status"] == "written"

            await _wait_until(lambda: eng.read("SELECT replied_at FROM messages WHERE id = ?", (m1,))[0]["replied_at"] is not None)
            row1 = eng.read("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m1,))[0]
            assert row1["replied_at"] is not None
            assert row1["reply_error"] is None
            # Generation 2 row with same native_id MUST remain untouched!
            row_other = eng.read("SELECT replied_at FROM messages WHERE id = ?", (m_other["id"],))[0]
            assert row_other["replied_at"] is None
            assert not hasattr(sess, "active_prompt_rpc")

            await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_error_reply_sends_one_notice(tmp_path):
    eng = _open_engine(tmp_path)
    script = tmp_path / "agy_err.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('method') == 'session/prompt':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'error':{'code':-32000,'message':'quota_exceeded'}}), flush=True)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ), "mcp_servers": []},
        agy_scope_spawner=_plain_spawner,
    )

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
            sess = h.antigravity.sessions[uid]
            sess.engine_session_id = "conv-err"
            sess.setup_complete = True
            sess.ready.set()

            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-e1"}
            m1 = _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-err-1", witness=w, key="k-e1")
            ans = await sess.send(generation=1, message_id=m1, native_id="rpc-err-1", witness=w, text="boom", delivery="steer")
            assert ans["status"] == "written"

            await _wait_until(lambda: eng.read("SELECT reply_error FROM messages WHERE id = ?", (m1,))[0]["reply_error"] is not None)
            row1 = eng.read("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m1,))[0]
            assert row1["replied_at"] is not None
            assert "quota_exceeded" in row1["reply_error"]

            notices = eng.read("SELECT key, kind, sender, \"to\", body FROM messages WHERE kind = 'notice'")
            assert len(notices) == 1
            assert notices[0]["sender"] == "claude-host"
            assert notices[0]["key"] == f"neon-reply-error:{m1}:role:primary"
            assert notices[0]["to"] == "role:primary"

            await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_committed_close_error_reply_leaves_passed_row_clean_and_emits_no_notice(tmp_path):
    """Representative Host/Runtime production path: committed close + SIGTERM error reply suppresses false crash/notice."""
    eng = _open_engine(tmp_path)
    prompt_open_marker = tmp_path / "prompt_open.txt"
    script = tmp_path / "agy_close_err.py"
    script.write_text(
        "import json, pathlib, signal, sys, time\n"
        f"marker = pathlib.Path({str(prompt_open_marker)!r})\n"
        "open_id = None\n"
        "def _on_term(_signum, _frame):\n"
        "    if open_id is not None:\n"
        "        print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'update':{'sessionUpdate':'usage_update','used':3210,'size':200000}}}), flush=True)\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':open_id,'error':{'code':-32603,'message':'The Antigravity process exited unexpectedly'}}), flush=True)\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, _on_term)\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('method') == 'session/prompt':\n"
        "        open_id = msg['id']\n"
        "        marker.write_text(str(open_id), encoding='utf-8')\n"
        "        while True:\n"
        "            time.sleep(0.05)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ), "mcp_servers": []},
        agy_scope_spawner=_plain_spawner,
    )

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
            sess = h.antigravity.sessions[uid]
            sess.engine_session_id = "conv-close-err"
            sess.setup_complete = True
            sess.ready.set()

            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-ce1"}
            m1 = _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-close-err-1", witness=w, key="k-ce1")
            ans = await sess.send(generation=1, message_id=m1, native_id="rpc-close-err-1", witness=w, text="work", delivery="steer")
            assert ans["status"] == "written"
            await _wait_until(lambda: prompt_open_marker.exists())

            # Lifecycle §§4.1 and 5.3: commit the act cause before I-8 sends SIGTERM.
            with eng.write(park_write_modules()) as tx:
                tx.execute("UPDATE messages SET state = 'passed', passed_seq = 1 WHERE id = ?", (m1,))
                session_writers.mark_stopped(tx, session=exec_id, cause="act", by="ses_sender", env={}, now=time.time())

            offset_before = int(eng.read("SELECT read_offset FROM sessions WHERE id = ?", (exec_id,))[0]["read_offset"] or 0)

            await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=2.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

            s_after = eng.read(
                "SELECT live_state, stop_act_generation, drained_generation, read_offset, context_tokens, context_window "
                "FROM sessions WHERE id = ?",
                (exec_id,),
            )[0]
            assert (s_after["live_state"], s_after["stop_act_generation"]) == ("stopped", 1)
            assert s_after["drained_generation"] == 1
            assert s_after["read_offset"] > offset_before
            assert s_after["context_tokens"] == 3210
            assert s_after["context_window"] == 200000

            row1 = eng.read("SELECT state, replied_at, reply_error FROM messages WHERE id = ?", (m1,))[0]
            assert row1["state"] == "passed"
            assert row1["replied_at"] is None
            assert row1["reply_error"] is None

            notices = eng.read("SELECT key, kind, sender, \"to\", body FROM messages WHERE key LIKE 'neon-reply-error:%'")
            assert notices == []
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_steer_overlaps_open_prompt_but_queue_waits_for_every_reply(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ), "mcp_servers": []},
        agy_scope_spawner=_plain_spawner,
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.antigravity.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            auto_setup=False,
        )
        exec_id = res["execution_id"]
        sess = h.antigravity.sessions[uid]
        sess.engine_session_id = "conv-one"
        sess.setup_complete = True
        sess.ready.set()

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-o1"}
        m1 = _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-open-1", witness=w, key="k-o1")
        ans1 = await sess.send(generation=1, message_id=m1, native_id="rpc-open-1", witness=w, text="first", delivery="steer")
        assert ans1["status"] == "written"

        # The queue row waits, but a later steer must use native overlapping session/prompt.
        with eng.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed', passed_seq = 1 WHERE id = ?", (m1,))
        m2 = _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-open-2", witness=w, key="k-o2", delivery="queue")
        ans2_q = await sess.send(generation=1, message_id=m2, native_id="rpc-open-2", witness=w, text="second-q", delivery="queue")
        assert ans2_q["status"] == "refused" and ans2_q["code"] == "prompt_open"
        mismatched = await sess.send(generation=1, message_id=m2, native_id="rpc-open-2", witness=w, text="second-q", delivery="steer")
        assert mismatched["status"] == "refused" and mismatched["code"] == "prompt_open"
        with eng.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'waiting', passed_to = NULL WHERE id = ?", (m2,))
        m3 = _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-open-3", witness=w, key="k-o3", delivery="steer")
        ans3 = await sess.send(generation=1, message_id=m3, native_id="rpc-open-3", witness=w, text="third-s", delivery="steer")
        assert ans3["status"] == "written"
        with eng.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed', passed_seq = 2 WHERE id = ?", (m3,))

        # Native steering may resolve the predecessor RPC before the running turn finishes.
        offset = int(eng.read("SELECT read_offset FROM sessions WHERE id = ?", (exec_id,))[0]["read_offset"] or 0)
        sess._project_frame({"jsonrpc": "2.0", "id": "rpc-open-1", "result": {"stopReason": "end_turn"}}, offset + 100)
        assert eng.read("SELECT replied_at FROM messages WHERE id = ?", (m1,))[0]["replied_at"] is not None
        assert eng.read("SELECT replied_at FROM messages WHERE id = ?", (m3,))[0]["replied_at"] is None
        assert Room.over(eng).session(exec_id, live=True)["data"]["turn"] == "prompt open"
        _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-open-2", witness=w, key="k-o2", delivery="queue")
        still_held = await sess.send(generation=1, message_id=m2, native_id="rpc-open-2", witness=w, text="second-q", delivery="queue")
        assert still_held["status"] == "refused" and still_held["code"] == "prompt_open"

        sess._project_frame({"jsonrpc": "2.0", "id": "rpc-open-3", "result": {"stopReason": "end_turn"}}, offset + 200)
        released = await sess.send(generation=1, message_id=m2, native_id="rpc-open-2", witness=w, text="second-q", delivery="queue")
        assert released["status"] == "written"
        assert not hasattr(sess, "active_prompt_rpc")

        await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_no_verify_send_account_or_subscriptions_read(tmp_path):
    assert not hasattr(antigravity.Runtime, "verify_send_account")
    assert not hasattr(antigravity, "_load_neon_enrollments")
    assert not hasattr(antigravity, "enrolled_neon_account")
    login_file = tmp_path / "token.json"
    login_file.write_text(json.dumps({"id_token_email": "dan@example.com"}), encoding="utf-8")
    # login_account reads ONLY the login file directly, zero subscriptions.json!
    res = antigravity.login_account(login_path=login_file)
    assert res["status"] == "known"
    assert isinstance(res["identity"], str) and len(res["identity"]) == 16


def test_no_session_account_stamp_gate_or_login_sleep_retry(tmp_path, monkeypatch):
    assert not hasattr(antigravity, "_session_account_stamp")
    sleep_calls: list[float] = []
    monkeypatch.setattr(antigravity.time, "sleep", lambda s: sleep_calls.append(s))

    # Missing file and invalid JSON MUST return 'not known' immediately with ZERO time.sleep retries!
    res_missing = antigravity.login_account(login_path=tmp_path / "does-not-exist.json")
    assert res_missing["status"] == "not known"
    assert res_missing["reason"] == "login_file_missing"

    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{not-valid-json", encoding="utf-8")
    res_bad = antigravity.login_account(login_path=bad_file)
    assert res_bad["status"] == "not known"
    assert res_bad["reason"] == "login_json_invalid"
    assert sleep_calls == []


def test_neon_login_path_ignores_env_override(tmp_path, monkeypatch):
    fixed_path = tmp_path / "fixed-oauth-token"
    fixed_path.write_text(json.dumps({"id_token_email": "real@example.com"}), encoding="utf-8")
    override_path = tmp_path / "evil-override-token"
    override_path.write_text(json.dumps({"id_token_email": "override@example.com"}), encoding="utf-8")

    monkeypatch.setattr(census, "NEON_LOGIN_PATH", fixed_path)
    monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(override_path))

    assert census.neon_login_path() == fixed_path
    acct = antigravity.login_account()
    assert acct["identity"] == antigravity._account_identity("real@example.com")
    assert acct["identity"] != antigravity._account_identity("override@example.com")


def test_explicit_queue_uses_store_reply_facts_without_resident_prompt_shadow(tmp_path):
    eng = _open_engine(tmp_path)
    gate = tmp_path / "release_reply.flag"
    script = tmp_path / "agy_gated_reply.py"
    script.write_text(
        "import json, pathlib, sys, time\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('method') == 'session/prompt':\n"
        "        if msg['id'] == 'rpc-hold-1':\n"
        "            while not gate.exists():\n"
        "                time.sleep(0.02)\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':{'stopReason':'end_turn'}}), flush=True)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ), "mcp_servers": []},
        agy_scope_spawner=_plain_spawner,
    )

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
            sess = h.antigravity.sessions[uid]
            sess.engine_session_id = "conv-hold"
            sess.setup_complete = True
            sess.ready.set()

            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-hd"}
            m1 = _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-hold-1", witness=w, key="k-hd1")
            ans1 = await sess.send(generation=1, message_id=m1, native_id="rpc-hold-1", witness=w, text="m1", delivery="steer")
            assert ans1["status"] == "written"

            # Queue admission uses Store facts, including on a warm-adopted Native with no prompt shadow.
            with eng.write("state") as tx:
                tx.execute("UPDATE messages SET state = 'passed', passed_seq = 1 WHERE id = ?", (m1,))

            # An explicit queue MUST be held until m1's replied_at is committed.
            m2 = _seed_passing(eng, session_id=exec_id, generation=1, native_id="rpc-hold-2", witness=w, key="k-hd2", delivery="queue")
            held = await sess.send(generation=1, message_id=m2, native_id="rpc-hold-2", witness=w, text="m2", delivery="queue")
            assert held["status"] == "refused" and held["code"] == "prompt_open"

            # Release reply for m1 -> replied_at commits -> now m2 writes cleanly!
            gate.write_text("go", encoding="utf-8")
            await _wait_until(lambda: eng.read("SELECT replied_at FROM messages WHERE id = ?", (m1,))[0]["replied_at"] is not None)
            ans2 = await sess.send(generation=1, message_id=m2, native_id="rpc-hold-2", witness=w, text="m2", delivery="queue")
            assert ans2["status"] == "written"
            await _wait_until(lambda: eng.read("SELECT replied_at FROM messages WHERE id = ?", (m2,))[0]["replied_at"] is not None)

            await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
