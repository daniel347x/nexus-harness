"""Unit 3 3c (U3-P3, Design §5.2 & §11.3 leg 2) tests: protected Claude write readback + synchronous writer guard."""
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

from claude_headless import host as host_mod
from engine import identity
from engine.state import messages, programs, schema as state_schema, sessions as session_writers
from engine.store import Store as EngineStore

TEST_CATALOG = {
    "models": {
        "anthropic/claude-opus-4-6": {"family": "claude"},
        "deepseek/deepseek-v4": {"family": "deepseek"},
    },
    "rules": {
        "no_chinese": ["deepseek", "glm"],
    },
}


def _bind_f1_x1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "_test_u3_prot_f1") -> None:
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
    return store


def _seed_protected_world(eng: EngineStore, *, prog_id: str = "[ap:P90001]") -> None:
    with eng.write("state") as tx:
        if tx.execute("SELECT 1 FROM sessions WHERE id = 'ses_mgr'").fetchone() is None:
            session_writers.start(
                tx,
                core_row={
                    "id": "ses_mgr",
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
                    "seat": "role:primary",
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": None,
                    "close_on_done": 0,
                },
            )
        if tx.execute("SELECT 1 FROM programs WHERE id = ?", (prog_id,)).fetchone() is None:
            programs.birth(
                tx,
                id=prog_id,
                kind="full",
                started_by="ses_mgr",
                excluded_families=["rule:no_chinese"],
                env={},
                now=100.0,
            )


def _seed_passing(eng: EngineStore, *, session_id: str, generation: int, native_id: str, witness: dict, key: str) -> int:
    with eng.write("state") as tx:
        msg, _ = messages.insert_message(
            tx, key=key, kind="steer", sender="ses_mgr", to=session_id, body="protected", delivery="steer"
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


@pytest.mark.parametrize(
    "label,readback,expected_code",
    [
        ("ineligible_true", {"status": "success", "response": {"response": {"ineligible": True, "applied": {"model": "claude-opus-4-6"}, "errors": [], "withheld": False}}}, "readback_ineligible"),
        ("missing_applied", {"status": "success", "response": {"response": {"errors": [], "withheld": False}}}, "readback_missing_field"),
        ("missing_model", {"status": "success", "response": {"response": {"applied": {"effort": "high"}, "errors": [], "withheld": False}}}, "readback_missing_field"),
        ("errors_null", {"status": "success", "response": {"response": {"applied": {"model": "claude-opus-4-6"}, "errors": None, "withheld": False}}}, "readback_errors"),
        ("errors_nonlist", {"status": "success", "response": {"response": {"applied": {"model": "claude-opus-4-6"}, "errors": "bad", "withheld": False}}}, "readback_errors"),
        ("errors_nonempty", {"status": "success", "response": {"response": {"applied": {"model": "claude-opus-4-6"}, "errors": ["err1"], "withheld": False}}}, "readback_errors"),
        ("withheld_true", {"status": "success", "response": {"response": {"applied": {"model": "claude-opus-4-6"}, "errors": [], "withheld": True}}}, "readback_withheld"),
        ("withheld_null", {"status": "success", "response": {"response": {"applied": {"model": "claude-opus-4-6"}, "errors": [], "withheld": None}}}, "readback_withheld"),
        ("api_provider_other", {"status": "success", "response": {"response": {"applied": {"model": "claude-opus-4-6"}, "errors": [], "withheld": False, "apiProvider": "bedrock"}}}, "readback_ineligible"),
        ("api_key_set", {"status": "success", "response": {"response": {"applied": {"model": "claude-opus-4-6"}, "errors": [], "withheld": False, "apiKeySource": "env"}}}, "readback_ineligible"),
        ("excluded_family", {"status": "success", "response": {"response": {"applied": {"model": "deepseek-v4"}, "errors": [], "withheld": False}}}, "not_proved"),
    ],
)
def test_protected_write_readback_failures_clear_model_and_refuse(tmp_path, monkeypatch, label, readback, expected_code):
    _bind_f1_x1(tmp_path, monkeypatch, f"_f1_prot_{label}")
    eng = _open_engine(tmp_path)
    _seed_protected_world(eng)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        model_catalog=TEST_CATALOG,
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
            program="[ap:P90001]",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")

        sess._readback_override = lambda: readback
        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-pr"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id=f"nid-{label}", witness=w, key=f"k-{label}")
        ans = await sess.send(generation=1, message_id=mid, native_id=f"nid-{label}", witness=w, text="secret", delivery="steer")
        assert ans["status"] == "refused"
        assert ans["code"] == expected_code
        # §5.2 rev 15: failing protected readback clears sessions.model to NULL by CAS!
        assert eng.read("SELECT model FROM sessions WHERE id = ?", (exec_id,))[0]["model"] is None

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_protected_write_succeeds_and_catches_race_between_readback_and_writer_guard(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_prot_race")
    eng = _open_engine(tmp_path)
    _seed_protected_world(eng)
    out_file = tmp_path / "prot_out.jsonl"
    script = tmp_path / "prot_reader.py"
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
        model_catalog=TEST_CATALOG,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
    )

    good_readback = {
        "status": "success",
        "response": {
            "response": {
                "applied": {"model": "claude-opus-4-6", "effort": "high"},
                "errors": [],
                "withheld": False,
                "apiProvider": "firstParty",
            }
        },
    }

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            program="[ap:P90001]",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")

        sess._readback_override = lambda: good_readback
        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-pr2"}

        # Case 1: Model cleared / launch-race committed BETWEEN readback and NativeSession.writer's synchronous guard!
        def inject_clear_between_readback_and_write():
            with eng.write("state") as tx:
                session_writers.clear_model(tx, session=exec_id, generation=1)

        sess._before_protected_write_hook = inject_clear_between_readback_and_write
        m_race = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-race", witness=w, key="k-race")
        ans_race = await sess.send(generation=1, message_id=m_race, native_id="nid-race", witness=w, text="must-not-write", delivery="steer")
        assert ans_race["status"] == "refused"
        assert ans_race["code"] == "model_not_confirmed"
        assert not out_file.exists() or not out_file.read_text(encoding="utf-8").strip()

        # Case 2: Re-confirm model and clear race hook -> clean protected write succeeds!
        sess._before_protected_write_hook = None
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")
        ans_ok = await sess.send(generation=1, message_id=m_race, native_id="nid-race", witness=w, text="allowed-protected", delivery="steer")
        assert ans_ok["status"] == "written"

        deadline = time.monotonic() + 3.0
        while not out_file.exists() or not out_file.read_text(encoding="utf-8").strip():
            if time.monotonic() >= deadline:
                raise AssertionError("protected write did not reach child")
            await asyncio.sleep(0.02)
        assert json.loads(out_file.read_text(encoding="utf-8").splitlines()[0])["message"]["content"] == "allowed-protected"

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
