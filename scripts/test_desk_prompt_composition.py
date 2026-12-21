"""Real-boundary regression suite for Desk prompt composition & source provenance ([ap:9MIKSE] rev 1).

Exercises the real owners end-to-end on private tmp_path stores (zero live DB, zero live host,
zero spawned native/OpenCode processes, zero HOME mutation):
- real Store + Room + Desk + Mail + F1/F3/F6 fillers + background_seat_policy
- real oc_seat.prepare_launch_inputs + _validate_engine_launch_choice + _compose_system_prompt
  + dispatch_two_tx + _start_engine_session + _resolve_prompt_source
- real prompt_composer.compose + config/prompt_slots.toml + agents/memory/{desk,proxy}.md + overlays
- real claude_headless.antigravity.Runtime.launch (real workspace, .agents/hooks.json, system-prompt.txt,
  neon_gate.require_open, sessions.start)
- real claude_headless.host.Host.launch + launch.build_launch + launch.role_policy + launch.collector_envelope
  (real config/claude-headless-roles.json, prompt.md, launch.json, settings.json, mcp.json, sessions.start)
- real OpenCode _start_engine_session + sessions.start (stubbing only oc_client.oc_create_session)
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from typing import Any

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from claude_headless import accounts, antigravity, channels, host as host_mod, launch as launch_mod
from claude_headless.errors import failure_envelope
from engine import identity
from engine.desk import Desk
from engine.login import fillers as f1_fillers
from engine.neon_gate import set_gate as set_neon_gate
from engine.room import Room
from engine.state import StateRefused, cutover, programs as state_programs, VALID_EXTENSION_INTERFACES
from engine.store import Store
import oc_backend
import oc_client
import oc_desk
import oc_seat
import prompt_composer
import published_source
import workflowy_endpoint


@pytest.fixture(autouse=True)
def instruction_entries(monkeypatch):
    """Replace the native PUT leaf; preparation and private birth stay real."""
    entries = {}

    def put(sid, key, text):
        entries[sid] = (key, text)
        return 204, None

    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", put)
    return entries


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "antigravity/gemini-4-neon": {"family": "neon"},
        "openai/gpt-6.1-sol": {"family": "openai"},
        "openai/gpt-6-sol": {"family": "openai"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}

_CLAUDE_EMAIL = "desk-fixture@example.invalid"
_CLAUDE_IDENTITY = accounts.email_identity(_CLAUDE_EMAIL)
_CLAUDE_SCOPE = "acct-desk-1111/org-desk-9999"


def _env(sid: str) -> dict[str, str]:
    return {"OPENCODE_SESSION_ID": sid}


def _stage_workflowy_config(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tok_path = root / "wf-broker-token"
    tok_path.write_text("desk-test-wf-token\n", encoding="utf-8")
    cfg_path = root / "wf-opencode.json"
    cfg_path.write_text(
        json.dumps(
            {
                "mcp": {
                    "servers": {
                        "workflowy": {
                            "url": "http://127.0.0.1:8766/mcp",
                            "headers": {"Authorization": f"Bearer {{file:{tok_path}}}"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    return cfg_path


def _open_world(tmp_path: Path) -> tuple[Store, Room, Desk, dict[str, Any]]:
    store_path = tmp_path / "engine.sqlite3"
    store = Store.open(store_path, create=True)
    exts = identity.load_extension_fillers()
    required_schemas = {"state", "desk", "login", "neon_gate", "operations", "alloc"}
    for iface in VALID_EXTENSION_INTERFACES:
        for piece, _hook in exts.hooks_for(iface):
            required_schemas.update(exts.store_modules_for(piece, iface))
    for schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        if schema_name in required_schemas:
            ensure_fn(store)
    with store.write("state") as tx:
        for sid, role, seat, holds, row, prog in (
            ("ses_primary", "manager", "role:primary", 1, "MANAGER", None),
            ("ses_inbox", "inbox", "role:inbox", 1, "MGR_TOOL.inbox", None),
            ("ses_desk", "desk", "role:desk", 1, "MGR_TOOL.desk", None),
            ("ses_asker", "conductor", None, 0, "CONDUCTOR", None),
            ("ses_prog_open", "conductor", "program:[ap:PRGOPN]", 1, "CONDUCTOR", "[ap:PRGOPN]"),
        ):
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, row, program, program_kind, seat, holds_seat,
                    close_on_done, covered_seq, started_at)
                   VALUES (?, 'opencode', ?, ?, ?, ?, ?, ?, 0, 0, 100.0)""",
                (sid, role, row, prog, "program" if prog else "freestanding", seat, holds),
            )
        state_programs.birth(
            tx,
            id="[ap:PRGOPN]",
            kind="full",
            title="Open target program",
            started_by="ses_primary",
            excluded_families=[],
            env=_env("ses_primary"),
            now=100.0,
        )
    set_neon_gate(
        store,
        state="open",
        expected_version=0,
        caller="ses_primary",
        env=_env("ses_primary"),
        now=100.0,
    )
    claude_cfg_dir = tmp_path / "claude-login-dir"
    claude_cfg_dir.mkdir(parents=True, exist_ok=True)
    with store.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection "
            "(engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', 'max1', ?, ?, ?, 1, '2026-12-18T00:00:00Z')",
            (str(claude_cfg_dir), _CLAUDE_IDENTITY, _CLAUDE_SCOPE),
        )
    room = Room.over(store)
    desk = Desk(store, ensure_schema=False)
    desk.set_mode(
        "default",
        bar=[1, 2],
        grill_mode="auto",
        caller="ses_primary",
        env=_env("ses_primary"),
        now_ms=100_000,
    )
    cfg: dict[str, Any] = {
        "engine_store_path": str(store_path),
        "state_dir": str(tmp_path / "mem-state"),
        "cache_dir": str(tmp_path / "mem-cache"),
        "index_path": str(tmp_path / "mem-cache" / "index.sqlite3"),
        "nexus_data": str(tmp_path / "nexus-data"),
        "fresh_days": 30,
        "workflowy": {
            "permission_page": "[ap:9CZAZP]",
            "desk_page": "[ap:DGIFE2]",
            "working_parent": "[ap:U3KYEY]",
        },
        "desk_reports": {
            "dock": "[ap:S1GYXQ]",
            "writer": "quick-sol61-xhigh",
            "for": ["to-dan"],
        },
        "seats": {
            "desk": {
                "agent": "quick-neon-xhigh",
                "model": "antigravity/gemini-4-neon",
                "effort": "xhigh",
                "context_target": 0.6,
            },
            "proxy": {
                "agent": "quick-sol61-xhigh",
                "model": "openai/gpt-6.1-sol",
                "effort": "xhigh",
                "context_target": 0.6,
            },
        },
    }
    return store, room, desk, cfg


def _insert_passed_message(
    store: Store,
    *,
    key: str,
    kind: str,
    sender: str,
    to: str,
    passed_to: str,
    passed_seq: int,
    body: str = "Question body",
    created_at: float = 150.0,
) -> int:
    with store.write("state") as tx:
        cur = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                wake, delivery, created_at, state,
                passed_to, native_id, generation, claim_pid, claim_start, claim_boot,
                claims, rang_on, marked_at, passed_at, passed_seq,
                replied_at, reply_error, refused_at, refused_why, returned_why, body_dropped_at
            ) VALUES (
                ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL,
                'now', 'queue', ?, 'passed',
                ?, 'nat-1', 1, NULL, NULL, NULL,
                1, NULL, ?, ?, ?,
                NULL, NULL, NULL, NULL, NULL, NULL
            )""",
            (key, kind, sender, to, body, created_at, passed_to, created_at, created_at, passed_seq),
        )
        return int(cur.lastrowid)


class _StubProcess:
    """In-memory stub replacing ONLY true OS subprocess spawn in channels.spawn."""

    def __init__(self, pid: int, run_scope: str | None = None) -> None:
        self.proof = {"pid": pid, "pid_start": 424242 + pid}
        self.run_scope = run_scope
        self.returncode: int | None = None
        self.child = None

    def close_readers(self) -> None:
        return None

    def terminate(self) -> None:
        self.returncode = 0


class _InProcessHostBridge:
    """Calls real Host.dispatch (Host.launch / Runtime.launch) synchronously, translating errors like HostConnection."""

    def __init__(self, host: host_mod.Host) -> None:
        self.host = host
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self.calls.append((method, dict(params)))

        async def _invoke() -> dict[str, Any]:
            return await self.host.dispatch({"method": method, "params": params})

        try:
            return asyncio.run(_invoke())
        except Exception as err:  # noqa: BLE001 — match Host.connection + HostConnection error translation
            if isinstance(err, StateRefused):
                raise oc_backend.SeatError(
                    f"❌ {err.code}: {err.message}",
                    oc_backend.EXIT_ERROR,
                    code=err.code,
                ) from None
            if isinstance(err, oc_backend.SeatError):
                raise
            env = failure_envelope(err)
            code = (env.get("error_object") or {}).get("code") or env.get("code") or "operation_failed"
            msg = env.get("message") or str(err)
            raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code) from None


def _make_real_native_host(
    tmp_path: Path,
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[host_mod.Host, _InProcessHostBridge, list[dict[str, Any]]]:
    """Construct a real Host + Antigravity Runtime, stubbing ONLY true process/ACP/OAuth leaves."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    oc_cfg = tmp_path / "oc_config.json"
    oc_cfg.write_text(
        json.dumps({"claude_max_seats": 50, "claude_quota_seven_day": 0.97}),
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host-root",
        socket_path=tmp_path / "h.sock",
        engine_store=store,
        f1_config_path=oc_cfg,
    )
    claude_cfg_dir = str(tmp_path / "claude-login-dir")
    fake_preflight = {
        "label": "max1",
        "login": _CLAUDE_IDENTITY,
        "login_dir": claude_cfg_dir,
        "login_scope": _CLAUDE_SCOPE,
        "observed_scope": _CLAUDE_SCOPE,
        "profile_ok": True,
        "usage": {
            "seven_day": {"utilization": 20.0},
            "five_hour": {"utilization": 5.0},
            "extra_usage": {
                "is_enabled": True,
                "monthly_limit": 50000,
                "used_credits": 1000,
                "spend_limit_reached": False,
                "disabled_reason": None,
                "user_disabled": False,
            },
        },
        "config_path": str(oc_cfg),
    }
    fake_account = {
        "label": "max1",
        "config_dir": claude_cfg_dir,
        "identity": _CLAUDE_IDENTITY,
        "epoch": 1,
    }

    async def _stub_claude_preflight(**_kw: Any) -> tuple[dict[str, Any], dict[str, Any], None]:
        return dict(fake_preflight), dict(fake_account), None

    monkeypatch.setattr(h, "_resolve_claude_preflight", _stub_claude_preflight)

    def _stub_agy_builder(**_kw: Any) -> dict[str, Any]:
        return {"argv": ["/bin/true"], "env": {}, "mcp_servers": []}

    h.antigravity.builder = _stub_agy_builder

    spawned: list[dict[str, Any]] = []
    pid_seq = {"n": 70000}

    def _stub_spawn(argv: list[str], *, run_dir: Path, cwd: str, env: dict[str, str], **kw: Any) -> _StubProcess:
        pid_seq["n"] += 1
        spawned.append({"argv": list(argv), "run_dir": str(run_dir), "cwd": cwd, "env": dict(env)})
        scope = f"/engine-room.slice/test-scope-{pid_seq['n']}.scope" if "spawner" in kw else None
        return _StubProcess(pid_seq["n"], run_scope=scope)

    monkeypatch.setattr(channels, "spawn", _stub_spawn)
    monkeypatch.setattr(host_mod.NativeSession, "start", lambda self: None)

    async def _noop_init(self: Any, session: Any, **_kw: Any) -> None:
        return None

    async def _noop_agy_io(self: Any) -> None:
        return None

    async def _noop_agy_setup(self: Any, **_kw: Any) -> None:
        self.engine_session_id = f"acp-{self.sid}"
        self.setup_complete = True

    monkeypatch.setattr(host_mod.Host, "_initialize_session", _noop_init)
    monkeypatch.setattr(antigravity.Native, "start_io", _noop_agy_io)
    monkeypatch.setattr(antigravity.Native, "setup_acp", _noop_agy_setup)
    return h, _InProcessHostBridge(h), spawned


def _cleanup_host(h: host_mod.Host) -> None:
    h.antigravity._hook_executor.shutdown(wait=True)
    h.close_stores()


def _pin_published_source(monkeypatch: pytest.MonkeyPatch, commit: str | None) -> None:
    if commit is None:
        monkeypatch.setattr(published_source, "identity_from_file", lambda _path: None)
    else:
        monkeypatch.setattr(
            published_source,
            "identity_from_file",
            lambda _path: {"commit": commit, "root": str(oc_seat.REPO)},
        )


def _write_round_file(tmp_path: Path, name: str = "round-1.yaml") -> Path:
    path = tmp_path / name
    path.write_text(
        yaml.safe_dump(
            {
                "round": 1,
                "bar": [1, 2],
                "program": "[ap:PRGOPN]",
                "context": "Verify Grill Me prompt composition.",
                "questions": [{"n": 1, "q": "Does Grill Me receive proxy.md?", "recommended": "Yes"}],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# 1. Neon desk-run: real cmd_run -> Desk.start_run -> Runtime.launch
# ---------------------------------------------------------------------------


def test_neon_desk_start_run_composes_desk_doctrine_and_records_prompt_source(tmp_path, monkeypatch, capsys):
    store, room, desk, cfg = _open_world(tmp_path)
    host, bridge, _spawned = _make_real_native_host(tmp_path, store, monkeypatch)
    try:
        mid1 = _insert_passed_message(
            store, key="ask:neon:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        mid2 = _insert_passed_message(
            store, key="ask:neon:2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )

        # (a) Published snapshot: records exact prompt_source + full agy_desk_run + private workspace/hooks.
        _pin_published_source(monkeypatch, "a" * 40)
        rc = oc_desk.cmd_run(
            argparse.Namespace(from_messages=[f"M-{mid1}"], run_id="DK-20261218-090001", dry_run=False, json=True),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "## Standing Desk Instructions\nKeep architecture clean.",
            conversation=lambda _c, _p: "",
            host=bridge,
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=300.0,
            desk=desk,
        )
        assert rc == 0, capsys.readouterr()
        out = json.loads(capsys.readouterr().out)
        sid = out["desk_session"]
        sess = room.session(sid, live=False)["data"]

        assert sess["engine"] == "antigravity"
        assert sess["role"] == "desk-run"
        assert sess["prompt_source"] == "a" * 40

        run_dir = Path(sess["run_dir"])
        prompt_text = (run_dir / "system-prompt.txt").read_text(encoding="utf-8")
        assert prompt_text.strip(), "Neon desk-run system-prompt.txt must not be 0 bytes"
        assert prompt_text.startswith("# RUNTIME OVERRIDE — YOU ARE DAN'S DESK")
        for clause in (
            "root_message_id",
            "Write no claims, nothing in Dan's name",
            "oc.sh card --done --covers",
            "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh",
            "# Runtime: native Antigravity, not OpenCode or Claude Code",
        ):
            assert clause in prompt_text, f"missing clause {clause!r} in Neon desk-run prompt"
        assert "Quick Worker Instructions" not in prompt_text
        assert "You are Dan's stand-in in a Grill Me interview" not in prompt_text

        # Private workspace and delete-guard hook MUST stay intact (cwd=None preserved on Neon).
        assert sess["cwd"] == str(run_dir / "workspace")
        assert (run_dir / "workspace" / ".agents" / "hooks.json").is_file()

        # (b) Unpublished checkout: system-prompt.txt STILL composed & non-empty; prompt_source is honestly None.
        _pin_published_source(monkeypatch, None)
        rc2 = oc_desk.cmd_run(
            argparse.Namespace(from_messages=[f"M-{mid2}"], run_id="DK-20261218-090002", dry_run=False, json=True),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "## Standing Desk Instructions\nKeep architecture clean.",
            conversation=lambda _c, _p: "",
            host=bridge,
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=310.0,
            desk=desk,
        )
        assert rc2 == 0, capsys.readouterr()
        out2 = json.loads(capsys.readouterr().out)
        sess2 = room.session(out2["desk_session"], live=False)["data"]
        assert sess2["prompt_source"] is None
        prompt_text2 = (Path(sess2["run_dir"]) / "system-prompt.txt").read_text(encoding="utf-8")
        assert prompt_text2.startswith("# RUNTIME OVERRIDE — YOU ARE DAN'S DESK")
        assert "Write no claims, nothing in Dan's name" in prompt_text2
    finally:
        _cleanup_host(host)
        store.close()


# ---------------------------------------------------------------------------
# 2. Claude desk-run: real Desk.start_run -> Host.launch -> build_launch
# ---------------------------------------------------------------------------


def test_claude_desk_start_run_composes_desk_doctrine_cwd_role_policy_and_prompt_source(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    host, bridge, _spawned = _make_real_native_host(tmp_path, store, monkeypatch)
    try:
        mid = _insert_passed_message(
            store, key="ask:cc:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        _pin_published_source(monkeypatch, "b" * 40)
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261218-090101",
            engine="claude",
            socket="[ap:DGIFE2]",
            requested_model="anthropic/claude-opus-5-5",
            variant="xhigh",
            agent="quick-opus55-xhigh",
            host=bridge,
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=300.0,
        )
        sid = res["desk_session"]
        sess = room.session(sid, live=False)["data"]
        assert sess["engine"] == "claude"
        assert sess["role"] == "desk-run"
        assert sess["prompt_source"] == "b" * 40
        assert sess["cwd"] == str(oc_seat.REPO)

        run_dir = Path(sess["run_dir"])
        prompt_text = (run_dir / "prompt.md").read_text(encoding="utf-8")
        for clause in (
            "# You are the Desk",
            "Write no claims, nothing in Dan's name",
            "# RUNTIME: TOP-LEVEL CLAUDE CODE SEAT",
            "## Native context binding",
        ):
            assert clause in prompt_text, f"missing clause {clause!r} in Claude desk-run prompt"
        assert "Quick Worker Instructions" not in prompt_text
        assert "You are Dan's stand-in in a Grill Me interview" not in prompt_text

        safe = json.loads((run_dir / "launch.json").read_text(encoding="utf-8"))
        assert safe["role_policy"]["system_prompt_mode"] == "append"
        assert safe["role_policy"]["disable_skills"] is True
        assert safe["role_policy"]["tools"] == launch_mod.role_policy("worker")["tools"]
        assert safe["collector_envelope"]["eligible"] is True
        assert safe["collector_envelope"]["reasons"] == []
    finally:
        _cleanup_host(host)
        store.close()


# ---------------------------------------------------------------------------
# 3. Claude desk-grill: real cmd_ask_proxy -> Host.launch -> build_launch
# ---------------------------------------------------------------------------


def test_claude_desk_grill_composes_proxy_doctrine_not_desk_doctrine(tmp_path, monkeypatch, capsys):
    store, room, desk, cfg = _open_world(tmp_path)
    host, bridge, _spawned = _make_real_native_host(tmp_path, store, monkeypatch)
    try:
        mid = _insert_passed_message(
            store, key="ask:grill:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "ses_desk_w1"})
        run = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261218-090201",
            engine="opencode",
            requested_model="openai/gpt-6.1-sol",
            variant="xhigh",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = run["desk_session"]

        round_file = _write_round_file(tmp_path)
        claude_proxy_cfg = {
            **cfg,
            "seats": {
                **cfg["seats"],
                "proxy": {
                    "agent": "quick-opus55-xhigh",
                    "model": "anthropic/claude-opus-5-5",
                    "effort": "xhigh",
                    "context_target": 0.6,
                },
            },
        }
        _pin_published_source(monkeypatch, "c" * 40)
        rc = oc_desk.cmd_ask_proxy(
            argparse.Namespace(
                run="DK-20261218-090201",
                round_file=str(round_file),
                collect=False,
                round=None,
                proxy_session=None,
                json=True,
            ),
            claude_proxy_cfg,
            caller=w_sid,
            host=bridge,
            catalog=_CATALOG,
            env=_env(w_sid),
            now=310.0,
            desk=desk,
        )
        assert rc == 0, capsys.readouterr()
        out = json.loads(capsys.readouterr().out)
        proxy_sid = out["proxy_session"]
        sess = room.session(proxy_sid, live=False)["data"]
        assert sess["engine"] == "claude"
        assert sess["role"] == "desk-grill"
        assert sess["prompt_source"] == "c" * 40
        assert sess["cwd"] == str(oc_seat.REPO)

        run_dir = Path(sess["run_dir"])
        prompt_text = (run_dir / "prompt.md").read_text(encoding="utf-8")
        for clause in (
            "You are Dan's stand-in in a Grill Me interview",
            "Do not read program pages or Workflowy",
            "# RUNTIME: TOP-LEVEL CLAUDE CODE SEAT",
            "## Native context binding",
        ):
            assert clause in prompt_text, f"missing clause {clause!r} in Claude desk-grill prompt"
        assert "# You are the Desk" not in prompt_text
        assert "Quick Worker Instructions" not in prompt_text

        safe = json.loads((run_dir / "launch.json").read_text(encoding="utf-8"))
        assert safe["role_policy"]["disable_skills"] is True
        assert safe["role_policy"]["tools"] == launch_mod.role_policy("worker")["tools"]
        assert safe["collector_envelope"]["eligible"] is True
    finally:
        _cleanup_host(host)
        store.close()


# ---------------------------------------------------------------------------
# 4. Claude desk-explain (bare string writer): real cmd_explain -> Host.launch
# ---------------------------------------------------------------------------


def test_claude_desk_explain_bare_string_writer_composes_quick_worker_not_desk_doctrine(
    tmp_path, monkeypatch, capsys
):
    store, room, desk, cfg = _open_world(tmp_path)
    host, bridge, _spawned = _make_real_native_host(tmp_path, store, monkeypatch)
    try:
        mid = _insert_passed_message(
            store, key="notice:exp:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "ses_desk_w2"})
        run = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261218-090301",
            engine="opencode",
            requested_model="openai/gpt-6.1-sol",
            variant="xhigh",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = run["desk_session"]
        ruling, _, _ = desk.commit_ruling(
            "DK-20261218-090301",
            mid,
            {
                "item": f"M-{mid}",
                "root_message_id": mid,
                "outcome": "to-dan",
                "title": "Needs Dan's ruling",
                "question": "Proceed?",
                "waiting": {"what": "decision", "critical": True},
                "gate1": {
                    "hard_to_reverse": True,
                    "surprising_without_context": True,
                    "real_tradeoff": True,
                    "why": "major trade-off",
                },
                "undoable": False,
                "ruling": "Needs Dan's call.",
                "recommend": "Proceed.",
                "program": "[ap:PRGOPN]",
                "notes": [
                    {
                        "n": 1,
                        "basis": "fact",
                        "load_bearing": True,
                        "q": "Checked?",
                        "a": "Yes.",
                        "pointer": "room:program:[ap:PRGOPN]",
                    }
                ],
            },
            deliver="recorded",
            caller=w_sid,
            env=_env(w_sid),
            now=305.0,
        )
        rid = ruling["id"]

        claude_explain_cfg = {
            **cfg,
            "desk_reports": {**cfg["desk_reports"], "writer": "quick-opus55-xhigh"},
        }
        _pin_published_source(monkeypatch, "d" * 40)
        rc = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[rid], write_report=True, start=False, owed=False, again=False, json=True),
            claude_explain_cfg,
            capture_page=lambda *_a: "[ap:EXPCL1]",
            host=bridge,
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=315.0,
            desk=desk,
        )
        assert rc == 0, capsys.readouterr()
        out = json.loads(capsys.readouterr().out)
        row = out["results"][0]
        assert row["result"] == "started" and row["report_ap"] == "[ap:EXPCL1]"
        writer_sid = row["session"]
        sess = room.session(writer_sid, live=False)["data"]
        assert sess["engine"] == "claude"
        assert sess["role"] == "desk-explain"
        assert sess["prompt_source"] == "d" * 40
        assert sess["cwd"] == str(oc_seat.REPO)

        run_dir = Path(sess["run_dir"])
        prompt_text = (run_dir / "prompt.md").read_text(encoding="utf-8")
        assert "# Quick Worker Instructions" in prompt_text
        assert "# RUNTIME: TOP-LEVEL CLAUDE CODE SEAT" in prompt_text
        assert "## Native context binding" in prompt_text
        assert "# You are the Desk" not in prompt_text
        assert "You are Dan's stand-in in a Grill Me interview" not in prompt_text

        safe = json.loads((run_dir / "launch.json").read_text(encoding="utf-8"))
        assert safe["role_policy"]["disable_skills"] is True
        assert safe["role_policy"]["tools"] == launch_mod.role_policy("worker")["tools"]
        assert safe["collector_envelope"]["eligible"] is True
    finally:
        _cleanup_host(host)
        store.close()


# ---------------------------------------------------------------------------
# 5. OpenCode all three routes: honest NULL prompt_source, bare writer model/effort, published paths
# ---------------------------------------------------------------------------


def test_opencode_three_desk_routes_preserve_opencode_contract_and_resolve_bare_writer(
    tmp_path, monkeypatch, capsys, instruction_entries
):
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        mid = _insert_passed_message(
            store, key="notice:oc:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        _pin_published_source(monkeypatch, "e" * 40)

        oc_calls: list[dict[str, Any]] = []

        def _stub_create(**kw: Any) -> dict[str, Any]:
            oc_calls.append(dict(kw))
            return {"id": f"ses_oc_{len(oc_calls)}"}

        monkeypatch.setattr(oc_client, "oc_create_session", _stub_create)

        # (a) OpenCode desk-run carries the exact role doctrine as a native entry.
        oc_cfg = {
            **cfg,
            "seats": {
                "desk": {
                    "agent": "quick-sol61-xhigh",
                    "model": "openai/gpt-6.1-sol",
                    "effort": "xhigh",
                    "context_target": 0.6,
                },
                "proxy": {
                    "agent": "quick-sol61-xhigh",
                    "model": "openai/gpt-6.1-sol",
                    "effort": "xhigh",
                    "context_target": 0.6,
                },
            },
            "desk_reports": {**cfg["desk_reports"], "writer": "quick-sol61-xhigh"},
        }
        rc_run = oc_desk.cmd_run(
            argparse.Namespace(from_messages=[f"M-{mid}"], run_id="DK-20261218-090401", dry_run=False, json=True),
            oc_cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "## Standing Desk Instructions\nBe concise.",
            conversation=lambda _c, _p: "",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=300.0,
            desk=desk,
        )
        assert rc_run == 0, capsys.readouterr()
        run_out = json.loads(capsys.readouterr().out)
        run_sid = run_out["desk_session"]
        assert room.session(run_sid, live=False)["data"]["prompt_source"] is None

        m1_body = room.message(run_out["m1_message_id"])["data"]["body"]
        m1_lines = m1_body.splitlines()
        perm_idx = m1_lines.index("Permission page: [ap:9CZAZP]")
        assert m1_lines[perm_idx + 1].startswith("Desk page: [ap:DGIFE2] ")
        expected_desk_doc = f"Loaded Desk doctrine source: {oc_desk.REPO / 'agents/memory/desk.md'}"
        assert expected_desk_doc in m1_lines
        assert m1_lines.index(expected_desk_doc) > perm_idx + 1
        assert instruction_entries[run_sid] == (
            "launch-doctrine", prompt_composer.compose("opencode_desk_run")["text"],
        )

        # (b) Grill receives Proxy doctrine, not a second file-read carrier in M1.
        round_file = _write_round_file(tmp_path, "oc-round-1.yaml")
        rc_grill = oc_desk.cmd_ask_proxy(
            argparse.Namespace(
                run="DK-20261218-090401",
                round_file=str(round_file),
                collect=False,
                round=None,
                proxy_session=None,
                json=True,
            ),
            oc_cfg,
            caller=run_sid,
            catalog=_CATALOG,
            env=_env(run_sid),
            now=310.0,
            desk=desk,
        )
        assert rc_grill == 0, capsys.readouterr()
        grill_out = json.loads(capsys.readouterr().out)
        proxy_sid = grill_out["proxy_session"]
        assert room.session(proxy_sid, live=False)["data"]["prompt_source"] is None
        grill_m1 = room.message_by_key("desk-grill:DK-20261218-090401")["data"]["body"]
        assert str(oc_desk.REPO / "agents/memory/proxy.md") not in grill_m1
        assert instruction_entries[proxy_sid] == (
            "launch-doctrine", prompt_composer.compose("opencode_desk_grill")["text"],
        )

        # (c) OpenCode desk-explain with bare-string writer="quick-sol61-xhigh" resolves model + variant xhigh!
        ruling, _, _ = desk.commit_ruling(
            "DK-20261218-090401",
            mid,
            {
                "item": f"M-{mid}",
                "root_message_id": mid,
                "outcome": "to-dan",
                "title": "Explain test",
                "question": "Explain?",
                "waiting": {"what": "answer", "critical": False},
                "gate1": {
                    "hard_to_reverse": True,
                    "surprising_without_context": True,
                    "real_tradeoff": True,
                    "why": "trade-off",
                },
                "undoable": False,
                "ruling": "Escalate.",
                "recommend": "Escalate.",
                "program": "[ap:PRGOPN]",
                "notes": [
                    {
                        "n": 1,
                        "basis": "fact",
                        "load_bearing": True,
                        "q": "Real?",
                        "a": "Yes.",
                        "pointer": "room:program:[ap:PRGOPN]",
                    }
                ],
            },
            deliver="recorded",
            caller=run_sid,
            env=_env(run_sid),
            now=315.0,
        )
        rid = ruling["id"]

        rc_exp = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[rid], write_report=True, start=False, owed=False, again=False, json=True),
            oc_cfg,
            capture_page=lambda *_a: "[ap:EXPOC1]",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=320.0,
            desk=desk,
        )
        assert rc_exp == 0, capsys.readouterr()
        exp_out = json.loads(capsys.readouterr().out)
        exp_sid = exp_out["results"][0]["session"]
        assert room.session(exp_sid, live=False)["data"]["prompt_source"] is None
        exp_create = oc_calls[-1]
        assert exp_create["agent"] == "quick-sol61-xhigh"
        assert exp_create["model"] == {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"}
        assert instruction_entries[exp_sid] == (
            "launch-doctrine", prompt_composer.compose("opencode_quick_doctrine")["text"],
        )

        # (d) Unknown bare OpenCode writer refuses BEFORE _capture_explain_page (zero orphan Workflowy page).
        captures = {"n": 0}
        bad_writer_cfg = {**oc_cfg, "desk_reports": {**oc_cfg["desk_reports"], "writer": "quick-does-not-exist-xhigh"}}
        rc_bad = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[rid], write_report=True, start=False, owed=False, again=False, json=True),
            bad_writer_cfg,
            capture_page=lambda *_a: (captures.__setitem__("n", captures["n"] + 1), "[ap:ORPHAN]")[1],
            engine="opencode",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=325.0,
            desk=desk,
        )
        assert rc_bad == 1
        assert captures["n"] == 0
        capsys.readouterr()
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. Existing mode checks, all 19 profiles strict-clean, Neon grill/explain admitted
# ---------------------------------------------------------------------------


def test_compose_system_prompt_refuses_unknown_mode_and_all_19_profiles_strict_clean(
    tmp_path, monkeypatch, capsys
):
    for eng in ("opencode", "claude", "antigravity"):
        with pytest.raises(oc_backend.SeatError) as exc_info:
            oc_seat._compose_system_prompt(eng, mode="desk", agent=None)
        assert exc_info.value.code == "invalid_argument"

    manifest = prompt_composer.load_manifest()
    assert len(manifest.profiles) == 19
    for pid in (
        "claude_desk_run", "agy_desk_run", "claude_desk_grill", "agy_desk_grill",
        "opencode_desk_run", "opencode_desk_grill", "agy_cast_worker",
    ):
        assert pid in manifest.profiles
    assert prompt_composer.check_all_profiles() == []

    agy_grill = oc_seat._compose_system_prompt("antigravity", mode="desk-grill", agent="quick-neon-xhigh")
    assert isinstance(agy_grill, str) and agy_grill.strip()
    assert "You are Dan's stand-in in a Grill Me interview" in agy_grill
    assert "# Runtime: native Antigravity, not OpenCode or Claude Code" in agy_grill
    assert "# You are the Desk" not in agy_grill
    assert "Quick Worker Instructions" not in agy_grill

    # Empty composed text refuses loudly.
    monkeypatch.setattr(
        prompt_composer,
        "compose",
        lambda *_a, **_kw: {"text": "   \n", "drift": ["PROMPT SLOT DRIFT: synthetic"]},
    )
    with pytest.raises(oc_backend.SeatError):
        oc_seat._compose_system_prompt("antigravity", mode="desk-run", agent="quick-neon-xhigh")
    assert "PROMPT SLOT DRIFT: synthetic" in capsys.readouterr().err
    monkeypatch.undo()
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))

    # The declared background policy admits Desk explain and grill seats on Neon.
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        mid = _insert_passed_message(
            store, key="notice:pol:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "ses_pol_w"})
        run = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261218-090501",
            engine="opencode",
            requested_model="openai/gpt-6.1-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = run["desk_session"]
        ruling, _, _ = desk.commit_ruling(
            "DK-20261218-090501",
            mid,
            {
                "item": f"M-{mid}",
                "root_message_id": mid,
                "outcome": "to-dan",
                "title": "Policy check",
                "question": "Check?",
                "waiting": {"what": "check", "critical": False},
                "gate1": {
                    "hard_to_reverse": True,
                    "surprising_without_context": True,
                    "real_tradeoff": True,
                    "why": "trade-off",
                },
                "undoable": False,
                "ruling": "Escalate.",
                "recommend": "Escalate.",
                "program": "[ap:PRGOPN]",
                "notes": [
                    {
                        "n": 1,
                        "basis": "fact",
                        "load_bearing": True,
                        "q": "Q?",
                        "a": "A.",
                        "pointer": "room:program:[ap:PRGOPN]",
                    }
                ],
            },
            deliver="recorded",
            caller=w_sid,
            env=_env(w_sid),
            now=305.0,
        )
        side_effects = {"captured": 0, "dispatched": 0}
        neon_explain_cfg = {**cfg, "desk_reports": {**cfg["desk_reports"], "writer": "quick-neon-xhigh"}}
        explain_dispatches: list[dict[str, Any]] = []

        def _neon_explain_capture(*_a: Any) -> str:
            side_effects["captured"] += 1
            return "[ap:NEONEXP]"

        def _neon_explain_dispatch(**kw: Any) -> dict[str, Any]:
            side_effects["dispatched"] += 1
            explain_dispatches.append(kw)
            return {"session": "agy-exp-pol", "message_id": 801, "deduped": False}

        rc_exp = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[ruling["id"]], write_report=True, start=False, owed=False, again=False, json=True),
            neon_explain_cfg,
            capture_page=_neon_explain_capture,
            dispatch_fn=_neon_explain_dispatch,
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=310.0,
            desk=desk,
        )
        assert rc_exp == 0, capsys.readouterr()
        exp_out = json.loads(capsys.readouterr().out)
        assert exp_out["results"][0]["session"] == "agy-exp-pol"
        assert side_effects == {"captured": 1, "dispatched": 1}
        assert explain_dispatches[0]["engine"] == "antigravity"
        assert explain_dispatches[0]["row"] == "MGR_TOOL.desk_report"
        assert explain_dispatches[0]["agent"] == "quick-neon-xhigh"

        round_file = _write_round_file(tmp_path, "pol-round-1.yaml")
        neon_grill_cfg = {
            **cfg,
            "seats": {
                **cfg["seats"],
                "proxy": {
                    "agent": "quick-neon-xhigh",
                    "model": "antigravity/gemini-4-neon",
                    "effort": "xhigh",
                    "context_target": 0.6,
                },
            },
        }
        grill_dispatches: list[dict[str, Any]] = []

        def _fake_neon_grill_dispatch(**kw: Any) -> dict[str, Any]:
            grill_dispatches.append(kw)
            with store.write("state") as tx:
                tx.execute(
                    """INSERT INTO sessions
                       (id, engine, role, row, program, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
                       VALUES ('agy-grill-pol', 'antigravity', 'desk-grill', 'MGR_TOOL.desk', NULL, 'freestanding', NULL, 0, 0, 0, 100.0)"""
                )
            return {"session": "agy-grill-pol", "message_id": 802}

        rc_grill = oc_desk.cmd_ask_proxy(
            argparse.Namespace(
                run="DK-20261218-090501",
                round_file=str(round_file),
                collect=False,
                round=None,
                proxy_session=None,
                json=True,
            ),
            neon_grill_cfg,
            caller=w_sid,
            dispatch_fn=_fake_neon_grill_dispatch,
            catalog=_CATALOG,
            env=_env(w_sid),
            now=315.0,
            desk=desk,
        )
        assert rc_grill == 0, capsys.readouterr()
        grill_out = json.loads(capsys.readouterr().out)
        assert grill_out["proxy_session"] == "agy-grill-pol"
        assert len(grill_dispatches) == 1
        assert grill_dispatches[0]["engine"] == "antigravity"
        assert grill_dispatches[0]["row"] == "MGR_TOOL.desk"
        assert grill_dispatches[0]["agent"] == "quick-neon-xhigh"
    finally:
        store.close()
