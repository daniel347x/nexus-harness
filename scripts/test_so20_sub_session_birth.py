"""so-r20 item 3 producer tests (LOCK [ap:UUSVSN] Amendment A1).

Covers, on a private tmp_path Store with fake hosts, private App attestation, and faked Workflowy:
1. `oc_seat.launch_manager_sub_session` across Claude, Neon (Antigravity), and OpenCode:
   - births `role='manager_sub'`, `parent` = primary N's session, `seat=None`, `holds_seat=0`,
     `program=None`, `program_kind='freestanding'`, `socket=None`, `label=None`;
   - `session_supervision.auto_resume_on_mail == 0` from existing defaults and `check_in_s.manager_sub == 7200`;
   - M1 is keyed (`app:new-manager:...`) and deduped on retry;
   - live primary stays seated while multiple sub-sessions birth under it;
   - closed primary is still a valid parent (no refusal);
   - unknown primary number N refuses `not_found`, loopback door refuses `dan_door_required`.
2. `sessions.declare_label` and `oc_session.cmd_sub`:
   - `cmd_sub` records `label = f"{nnn}-{letter}"` and `socket = page_ap` in one `Store.write("state")`
     and prints `recorded : label <sid> · socket <page_ap> on <self>`;
   - a second open `manager_sub` with the same label refuses `label_in_use` (non-zero exit, pages stay,
     atomic rollback leaves neither label nor socket written);
   - closing the first `manager_sub` frees the label under open-label uniqueness (`idx_sessions_open_label`);
   - calling `declare_label` a second time on the same `manager_sub` returns `False` without overwriting;
   - a non-`manager_sub` caller refuses `no_authority` in `declare_label` and prints `not recorded:` +
     exits 0 in `cmd_sub`; another session targeting a `manager_sub` refuses `no_authority`;
     an unattested caller prints `not recorded:` + exits 0 in `cmd_sub`.
3. `--sub` deletion proof: `oc.sh seat quick --fork-self --sub a` is refused by the CLI parser,
   and `oc_seat._start_self_fork` has no `sub` parameter.
4. `manager_sub` self-fork (`--fork-self` -> `manager_fork`) across Claude, Neon, and OpenCode,
   with child `role == 'manager_fork'` and `parent == sub_session`.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import inspect
import json
from pathlib import Path
from typing import Any

import pytest

import oc_backend
import oc_client
import oc_seat
import oc_session
import seat_roles
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.login import schema as login_schema
from engine.neon_gate import schema as neon_gate_schema
from engine.neon_gate import store as neon_gate_store
from engine.operations import schema as ops_schema
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
from engine.state import StateRefused, schema as state_schema, sessions as state_sessions
from engine.store import Store
from engine.supervision import deadlines as sup_deadlines, schema as sup_schema

INIT_CGROUP_NS = "cgroup:[4026531835]"
DAN_DOOR = "cloudflare_access:dan@example.test"

_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
        "openai/gpt-6-sol": {"family": "openai"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


def _setup_env_and_ownership(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    with_f1: bool = True,
    with_f5: bool = True,
    with_f3: bool = True,
) -> tuple[Path, Path]:
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    ns_link = tmp_path / "ns_oc-manager-app"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / "cg_oc-manager-app"
    cg.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)

    oc_cfg = tmp_path / "oc_config.json"
    oc_cfg.write_text(
        json.dumps(
            {
                "max_live_manager_forks": 12,
                "fork_context_limit": 0.70,
                "claude_max_seats": 50,
                "claude_quota_seven_day": 0.90,
                "openrouter_min_remaining_usd": 5.0,
            }
        ),
        encoding="utf-8",
    )

    blocks = [
        '[[message_key_families]]\npiece = "F5"\nprefixes = ["deadline:", "base-gone:"]\n',
        '[[message_key_families]]\npiece = "F1"\nprefixes = ["login-expiring:", "signin-age:", "login-config-missing:", "login-recover:", "claude-refusal:"]\n',
        '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\ninterfaces = ["X14"]\nstore_modules = []\n',
    ]
    if with_f5:
        # [ap:40QKKD] rev 5 §5.5: F5 retires X6 and fills X7 beside X22.
        blocks.append(
            '[[extension_fillers]]\npiece = "F5"\nfactory = "engine.supervision.hooks:build_f5_fillers"\n'
            'interfaces = ["X1", "X2", "X3", "X5", "X7", "X13", "X19", "X20", "X22"]\nstore_modules = ["supervision"]\n'
        )
    if with_f1:
        blocks.append(
            '[[extension_fillers]]\npiece = "F1"\nfactory = "engine.login.fillers:build_fillers"\n'
            'interfaces = ["X1", "X3", "X4", "X13", "X15"]\nstore_modules = []\n'
        )
    if with_f3:
        blocks.append(
            '[[extension_fillers]]\npiece = "F3"\nfactory = "engine.alloc.fillers:build_f3_fillers"\n'
            'interfaces = ["X1", "X7"]\nstore_modules = ["alloc"]\n'
        )
    blocks.append(
        '[[non_session_actors]]\nid = "app:oc-manager-app"\nkind = "app"\nunit = "oc-manager-app.service"\n'
        'acts = ["own_failure", "mail", "close", "seal", "reopen", "pause", "pairing", "new_manager", "resume"]\n'
    )

    cfg = tmp_path / "ownership.toml"
    cfg.write_text("\n".join(blocks), encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    return cfg, oc_cfg


def _open_store(tmp_path: Path) -> tuple[Store, Room]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    app_schema.ensure(store)
    sup_schema.ensure(store)
    login_schema.ensure(store)
    neon_gate_schema.ensure(store)
    ops_schema.ensure(store)
    purge_schema.ensure(store)
    refusals_schema.ensure(store)
    # Open Neon gate for Antigravity tests.
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, program_kind, close_on_done, covered_seq, started_at) "
            "VALUES ('ses_gate_admin', 'opencode', 'allocator', 'role:allocator', 1, 1, 'freestanding', 0, 0, 100.0)"
        )
    neon_gate_store.set_gate(
        store,
        state="open",
        expected_version=0,
        caller="ses_gate_admin",
        env={"OPENCODE_SESSION_ID": "ses_gate_admin"},
        now=100.0,
    )
    return store, Room.over(store)


def _seed_primary(
    store: Store,
    *,
    sid: str,
    seat_number: int,
    engine: str = "claude",
    holds_seat: int = 1,
    closed: bool = False,
) -> None:
    close_at = 200.0 if closed else None
    close_by = "app:oc-manager-app" if closed else None
    b_hash = hashlib.sha256(b"primary-bind").hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, requested_model, generation, boot_id, binding_sha256,
                run_dir, cwd, effort, seat, seat_number, holds_seat, covered_seq,
                program_kind, close_on_done, started_at, close_requested_at, close_requested_by
            ) VALUES (?, ?, 'manager', ?, ?, ?, ?, ?, ?, ?, ?, 'role:primary', ?, ?, 0,
                      'freestanding', 0, 150.0, ?, ?)""",
            (
                sid,
                engine,
                "anthropic/claude-opus-5-5" if engine == "claude" else ("antigravity/gemini-4-neon" if engine == "antigravity" else None),
                "anthropic/claude-opus-5-5" if engine == "claude" else ("antigravity/gemini-4-neon" if engine == "antigravity" else "openai/gpt-6-sol"),
                1 if engine in ("claude", "antigravity") else None,
                "boot-1" if engine in ("claude", "antigravity") else None,
                b_hash if engine in ("claude", "antigravity") else None,
                "/tmp/r" if engine in ("claude", "antigravity") else None,
                "/tmp/cwd" if engine in ("claude", "antigravity") else None,
                "high" if engine in ("claude", "antigravity") else None,
                seat_number,
                holds_seat,
                close_at,
                close_by,
            ),
        )


class _RealStartFakeHost:
    """Fake Claude/Neon host that commits real core `sessions.start` rows (running real F1/F3/F5 X1 fillers)."""

    def __init__(self, store: Store, tmp_path: Path, oc_cfg: Path) -> None:
        self.store = store
        self.tmp_path = tmp_path
        self.oc_cfg = oc_cfg
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.bindings: dict[str, str] = {}
        self._n = 0

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        from engine.state import start_write_modules

        self.calls.append((method, dict(params)))
        if method in ("launch", "fork"):
            engine = "claude"
            is_fork = method == "fork"
            prefix = "cc-sub"
        elif method == "antigravity" and params.get("operation") in ("launch", "fork"):
            engine = "antigravity"
            is_fork = params.get("operation") == "fork"
            prefix = "agy-sub"
        else:
            return {"ok": True}

        self._n += 1
        sid = f"{prefix}-{self._n:04d}"
        bind = f"bind-{sid}"
        self.bindings[sid] = bind
        run_dir = str(self.tmp_path / "runs" / sid)
        cwd = params.get("cwd") or str(self.tmp_path)
        effort = params.get("effort") or "high"
        model = params.get("model") or (
            "anthropic/claude-opus-5-5" if engine == "claude" else "antigravity/gemini-4-neon"
        )
        start_args = dict(params.get("start_args") or {})
        start_args.setdefault("config_path", str(self.oc_cfg))
        preflight: dict[str, Any] = {"config_path": str(self.oc_cfg)}
        if engine == "claude":
            email_hash = hashlib.sha256(b"dan@example.test").hexdigest()
            preflight.update(
                {
                    "login": email_hash,
                    "login_dir": "/tmp/claude-login",
                    "login_scope": "acct-1/org-1",
                }
            )
            if is_fork:
                # Non-manager fork uses D5 admission preflight in F1.
                preflight.update(
                    {
                        "label": "personal",
                        "profile_ok": True,
                        "auth_refused": False,
                        "observed_scope": "acct-1/org-1",
                        "engine_auth": {
                            "loggedIn": True,
                            "authMethod": "claude.ai",
                            "apiProvider": "firstParty",
                            "subscriptionType": "max",
                            "email": "dan@example.test",
                        },
                        "usage": {"seven_day": {"utilization": 10.0}},
                        "bound": {
                            "profile_ok": True,
                            "scope": "acct-1/org-1",
                            "usage": {"seven_day": {"utilization": 10.0}},
                            "auth_refused": False,
                        },
                    }
                )
        core_row: dict[str, Any] = {
            "id": sid,
            "engine": engine,
            "program": params.get("program"),
            "program_kind": params.get("program_kind") or ("program" if params.get("program") else "freestanding"),
            "socket": params.get("socket_handle"),
            "parent": params.get("parent"),
            "role": params["role"],
            "requested_model": model,
            "requested_ladder": params.get("requested_ladder"),
            "requested_rung": params.get("requested_rung"),
            "generation": 1,
            "boot_id": "boot-1",
            "binding_sha256": hashlib.sha256(bind.encode("utf-8")).hexdigest(),
            "seat": params.get("seat"),
            "run_dir": run_dir,
            "cwd": cwd,
            "effort": effort,
            "close_on_done": params.get("close_on_done", 0),
        }
        try:
            with self.store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=core_row,
                    caller_check=None,
                    preflight=preflight,
                    start_args=start_args,
                    catalog=_CATALOG,
                    now=500.0,
                )
        except StateRefused as exc:
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
        return {"session": sid}


def _row(store: Store, sid: str) -> dict[str, Any]:
    rows = store.read("SELECT * FROM sessions WHERE id = ?", (sid,))
    assert len(rows) == 1
    return dict(rows[0])


def _sup_row(store: Store, sid: str) -> dict[str, Any]:
    rows = store.read("SELECT * FROM session_supervision WHERE session = ?", (sid,))
    assert len(rows) == 1
    return dict(rows[0])


def test_seat_roles_config_manager_sub() -> None:
    assert "manager_sub" in seat_roles.all_seat_roles()
    assert "manager_sub" not in seat_roles.launchable_roles()
    assert "manager_sub" not in seat_roles.concurrency_capped_roles()
    doc = seat_roles.load_seat_roles()
    assert "manager_sub" not in doc["roles"]["manager_only"]
    assert sup_deadlines.check_in_seconds("manager_sub") == 7200
    for engine in ("claude", "antigravity", "opencode"):
        assert oc_seat.auto_resume_default("manager_sub", engine=engine) == 0


def test_launch_manager_sub_session_all_three_engines_dedupe_and_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cfg, oc_cfg = _setup_env_and_ownership(tmp_path, monkeypatch)
    store, room = _open_store(tmp_path)
    try:
        _seed_primary(store, sid="cc-prim-417", seat_number=417, engine="claude", holds_seat=1, closed=False)
        _seed_primary(store, sid="cc-prim-416", seat_number=416, engine="claude", holds_seat=0, closed=True)

        host = _RealStartFakeHost(store, tmp_path, oc_cfg)
        oc_calls: list[dict[str, Any]] = []

        def fake_oc_create(**kw: Any) -> dict[str, Any]:
            oc_calls.append(dict(kw))
            return {"id": f"ses_sub_{len(oc_calls):04d}"}

        monkeypatch.setattr(oc_client, "oc_create_session", fake_oc_create)
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: (200, {}))

        # Loopback refused dan_door_required.
        with pytest.raises(oc_backend.SeatError) as exc_lb:
            oc_seat.launch_manager_sub_session(
                store=store,
                room=room,
                engine="claude",
                parent_number=417,
                body="sub hello",
                m1_key="app:new-manager:op-lb",
                model="anthropic/claude-opus-5-5",
                variant="high",
                cwd=str(tmp_path),
                no_wait=True,
                door="loopback",
                env={},
                catalog=_CATALOG,
                host=host,
                now=500.0,
            )
        assert exc_lb.value.code == "dan_door_required"

        # Unknown primary number N -> not_found.
        with pytest.raises(oc_backend.SeatError) as exc_nf:
            oc_seat.launch_manager_sub_session(
                store=store,
                room=room,
                engine="claude",
                parent_number=999,
                body="sub hello",
                m1_key="app:new-manager:op-999",
                model="anthropic/claude-opus-5-5",
                variant="high",
                cwd=str(tmp_path),
                no_wait=True,
                door=DAN_DOOR,
                env={},
                catalog=_CATALOG,
                host=host,
                now=500.0,
            )
        assert exc_nf.value.code == "not_found"

        # Claude sub-session under LIVE primary 417.
        r_cc = oc_seat.launch_manager_sub_session(
            store=store,
            room=room,
            engine="claude",
            parent_number=417,
            body="Sub 417-a opening",
            m1_key="app:new-manager:op-cc-1",
            model="anthropic/claude-opus-5-5",
            variant="xhigh",
            title="Manager-Session-417-a",
            cwd=str(tmp_path),
            no_wait=True,
            door=DAN_DOOR,
            env={},
            catalog=_CATALOG,
            host=host,
            now=500.0,
        )
        assert r_cc["role"] == "manager_sub"
        assert r_cc["parent"] == "cc-prim-417"
        assert r_cc["engine"] == "claude"
        assert r_cc["key"] == "app:new-manager:op-cc-1"
        assert r_cc["deduped"] is False
        cc_row = _row(store, r_cc["session"])
        assert cc_row["role"] == "manager_sub"
        assert cc_row["parent"] == "cc-prim-417"
        assert cc_row["seat"] is None and cc_row["holds_seat"] == 0 and cc_row["seat_number"] is None
        assert cc_row["program"] is None and cc_row["program_kind"] == "freestanding"
        assert cc_row["socket"] is None and cc_row["label"] is None
        assert _sup_row(store, r_cc["session"])["auto_resume_on_mail"] == 0
        # Live primary 417 stays seated untouched.
        assert room.seat("role:primary")["data"]["holder"] == "cc-prim-417"

        # Retry same key dedupes without launching another session.
        calls_before = len(host.calls)
        r_cc_dup = oc_seat.launch_manager_sub_session(
            store=store,
            room=room,
            engine="claude",
            parent_number=417,
            body="Sub 417-a opening",
            m1_key="app:new-manager:op-cc-1",
            model="anthropic/claude-opus-5-5",
            variant="xhigh",
            cwd=str(tmp_path),
            no_wait=True,
            door=DAN_DOOR,
            env={},
            catalog=_CATALOG,
            host=host,
            now=505.0,
        )
        assert len(host.calls) == calls_before
        assert r_cc_dup == {
            "session": r_cc["session"],
            "parent": "cc-prim-417",
            "role": "manager_sub",
            "message_id": r_cc["message_id"],
            "key": "app:new-manager:op-cc-1",
            "engine": "claude",
            "deduped": True,
        }

        # Neon (Antigravity) sub-session under LIVE primary 417.
        r_agy = oc_seat.launch_manager_sub_session(
            store=store,
            room=room,
            engine="antigravity",
            parent_number=417,
            body="Sub 417-b opening",
            m1_key="app:new-manager:op-agy-1",
            model="antigravity/gemini-4-neon",
            variant="high",
            title="Manager-Session-417-b",
            cwd=str(tmp_path),
            no_wait=True,
            door=DAN_DOOR,
            env={},
            catalog=_CATALOG,
            host=host,
            now=510.0,
        )
        assert r_agy["role"] == "manager_sub" and r_agy["parent"] == "cc-prim-417" and r_agy["engine"] == "antigravity"
        assert _sup_row(store, r_agy["session"])["auto_resume_on_mail"] == 0

        # OpenCode sub-session under CLOSED primary 416 (closed primary still allowed; top-level oc_create_session).
        r_oc = oc_seat.launch_manager_sub_session(
            store=store,
            room=room,
            engine="opencode",
            parent_number=416,
            body="Sub 416-a opening",
            m1_key="app:new-manager:op-oc-1",
            model="openai/gpt-6-sol",
            title="Manager-Session-416-a",
            no_wait=True,
            door=DAN_DOOR,
            env={},
            catalog=_CATALOG,
            host=host,
            now=520.0,
        )
        assert r_oc["role"] == "manager_sub" and r_oc["parent"] == "cc-prim-416" and r_oc["engine"] == "opencode"
        oc_row = _row(store, r_oc["session"])
        assert oc_row["role"] == "manager_sub" and oc_row["parent"] == "cc-prim-416"
        assert oc_row["seat"] is None and oc_row["label"] is None and oc_row["socket"] is None
        assert _sup_row(store, r_oc["session"])["auto_resume_on_mail"] == 0
        # OpenCode session created as top-level conversation (no cross-engine parentID sent to OpenCode).
        assert oc_calls[0]["parent"] is None
        # M1 message stored with exact key and body.
        m1 = room.message(r_oc["message_id"])["data"]
        assert m1["key"] == "app:new-manager:op-oc-1" and m1["to"] == r_oc["session"] and m1["body"] == "Sub 416-a opening"
    finally:
        store.close()


def test_declare_label_and_cmd_sub_recording_and_uniqueness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _setup_env_and_ownership(tmp_path, monkeypatch)
    store, room = _open_store(tmp_path)
    try:
        _seed_primary(store, sid="ses_prim_417", seat_number=417, engine="opencode", holds_seat=1)
        # [ap:40QKKD] rev 5 §2.1: label uniqueness covers running rows only.
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, parent, program_kind, close_on_done, holds_seat, covered_seq, started_at, live_state) "
                "VALUES "
                "('ses_sub_1', 'opencode', 'manager_sub', 'ses_prim_417', 'freestanding', 0, 0, 0, 200.0, 'running'),"
                "('ses_sub_2', 'opencode', 'manager_sub', 'ses_prim_417', 'freestanding', 0, 0, 0, 201.0, 'running'),"
                "('ses_worker_1', 'opencode', 'worker', 'ses_prim_417', 'freestanding', 0, 0, 0, 202.0, 'running')"
            )

        # Direct declare_label checks: non-self refused, non-manager_sub refused, empty refused.
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc_other:
                state_sessions.declare_label(
                    tx,
                    session="ses_sub_1",
                    label="417-a",
                    env={"OPENCODE_SESSION_ID": "ses_sub_2"},
                )
            assert exc_other.value.code == "no_authority"

            with pytest.raises(StateRefused) as exc_role:
                state_sessions.declare_label(
                    tx,
                    session="ses_prim_417",
                    label="417-a",
                    env={"OPENCODE_SESSION_ID": "ses_prim_417"},
                )
            assert exc_role.value.code == "no_authority"

            with pytest.raises(StateRefused) as exc_blank:
                state_sessions.declare_label(
                    tx,
                    session="ses_sub_1",
                    label="   ",
                    env={"OPENCODE_SESSION_ID": "ses_sub_1"},
                )
            assert exc_blank.value.code == "invalid_argument"

        # Fake Workflowy backend for cmd_sub (zero live NEXUS calls).
        created_pages: list[dict[str, Any]] = []
        wf_counter = [0]

        class _FakeWF:
            async def __aenter__(self) -> "_FakeWF":
                return self

            async def __aexit__(self, *exc: Any) -> None:
                pass

            async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
                if family == "anchor" and verb == "dock.peek":
                    dock = params["dock_handle"]
                    if dock == "root-uuid":
                        return json.dumps(
                            {
                                "success": True,
                                "rows": [
                                    {"uuid": "container-uuid", "name": f"{oc_session.CONTAINER_MARK}"},
                                    {"uuid": "dock-417-uuid", "name": "Manager-Session-417"},
                                ],
                            }
                        )
                    return json.dumps({"success": True, "rows": []})
                if family == "anchor" and verb == "dock.create":
                    wf_counter[0] += 1
                    return json.dumps(
                        {"success": True, "detail": {"uuid": f"11111111-2222-3333-4444-{wf_counter[0]:012d}"}}
                    )
                if family == "anchor" and verb == "point.capture":
                    wf_counter[0] += 1
                    ap = f"[ap:SUB{wf_counter[0]:03d}]"
                    uid = f"aaaaaaaa-bbbb-cccc-dddd-{wf_counter[0]:012d}"
                    created_pages.append({"ap": ap, "uuid": uid, "name": params["name"]})
                    return json.dumps({"success": True, "detail": {"ap_id": ap, "uuid": uid}})
                raise AssertionError(f"unexpected fake WF call {family}.{verb}")

        monkeypatch.setattr(oc_session, "_open_wf", lambda: _FakeWF())

        def _make_ctx_and_args(*, parent: str = "417", letter: str = "a") -> tuple[oc_session.Ctx, argparse.Namespace]:
            a = argparse.Namespace(
                root="root-uuid",
                primary_family="curated",
                sub_family="subcurated",
                group=None,
                container="container-uuid",
                parent=parent,
                parent_dock=None,
                letter=letter,
                topic="check",
                kind=None,
                dry_run=False,
            )
            return oc_session.Ctx(a), a

        # 1. manager_sub caller records label + socket once and prints the recorded line.
        ctx, args = _make_ctx_and_args(parent="417", letter="a")
        rc = asyncio.run(oc_session.cmd_sub(ctx, args, store=store, environ={"OPENCODE_SESSION_ID": "ses_sub_1"}))
        out = capsys.readouterr().out
        assert rc == 0
        page1_ap = created_pages[-1]["ap"]
        assert f"recorded : label 417-a · socket {page1_ap} on ses_sub_1" in out
        r1 = _row(store, "ses_sub_1")
        assert r1["label"] == "417-a" and r1["socket"] == page1_ap

        # Calling declare_label again on the same session returns False (CAS WHERE label IS NULL) and keeps label.
        with store.write("state") as tx:
            wrote_again = state_sessions.declare_label(
                tx,
                session="ses_sub_1",
                label="417-z",
                env={"OPENCODE_SESSION_ID": "ses_sub_1"},
            )
        assert wrote_again is False
        assert _row(store, "ses_sub_1")["label"] == "417-a"

        # 2. Second open manager_sub requesting the same label refuses label_in_use (non-zero exit; pages stay; atomic rollback).
        pages_before = len(created_pages)
        ctx2, args2 = _make_ctx_and_args(parent="417", letter="a")
        rc2 = asyncio.run(oc_session.cmd_sub(ctx2, args2, store=store, environ={"OPENCODE_SESSION_ID": "ses_sub_2"}))
        out2 = capsys.readouterr().out
        assert rc2 != 0
        assert "label_in_use" in out2
        assert len(created_pages) == pages_before + 1  # page created and stayed (no rollback)
        r2 = _row(store, "ses_sub_2")
        assert r2["label"] is None and r2["socket"] is None  # one Store.write rolled back cleanly

        # [ap:40QKKD] rev 5 §2.1: stopping ses_sub_1 frees its label for running ses_sub_2.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'stopped' WHERE id = 'ses_sub_1'"
            )
            wrote_after_close = state_sessions.declare_label(
                tx,
                session="ses_sub_2",
                label="417-a",
                env={"OPENCODE_SESSION_ID": "ses_sub_2"},
            )
        assert wrote_after_close is True
        assert _row(store, "ses_sub_2")["label"] == "417-a"

        # 3. Non-manager_sub caller records nothing and exits 0.
        ctx3, args3 = _make_ctx_and_args(parent="417", letter="b")
        rc3 = asyncio.run(oc_session.cmd_sub(ctx3, args3, store=store, environ={"OPENCODE_SESSION_ID": "ses_prim_417"}))
        out3 = capsys.readouterr().out
        assert rc3 == 0
        assert "not recorded: this conversation's row is role 'manager'" in out3
        assert _row(store, "ses_prim_417")["label"] is None

        # 4. Unattested caller records nothing and exits 0.
        ctx4, args4 = _make_ctx_and_args(parent="417", letter="c")
        rc4 = asyncio.run(oc_session.cmd_sub(ctx4, args4, store=store, environ={}))
        out4 = capsys.readouterr().out
        assert rc4 == 0
        assert "not recorded:" in out4
    finally:
        store.close()


def test_sub_flag_absent_from_self_fork() -> None:
    parser = oc_seat.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["quick", "--fork-self", "--sub", "a", "--title", "no-sub"])
    assert exc.value.code != 0
    sig = inspect.signature(oc_seat._start_self_fork)
    assert "sub" not in sig.parameters


def test_manager_sub_may_fork_self_across_all_three_engines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cfg, oc_cfg = _setup_env_and_ownership(tmp_path, monkeypatch)
    store, room = _open_store(tmp_path)
    try:
        _seed_primary(store, sid="cc-prim-420", seat_number=420, engine="claude", holds_seat=1)
        host = _RealStartFakeHost(store, tmp_path, oc_cfg)

        # Seed one manager_sub per engine with context room (< 70%).
        b_cc = hashlib.sha256(b"sub-cc-bind").hexdigest()
        b_agy = hashlib.sha256(b"sub-agy-bind").hexdigest()
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, parent, model, requested_model, generation, boot_id, binding_sha256,
                    run_dir, cwd, effort, context_tokens, context_window, context_at,
                    program_kind, close_on_done, holds_seat, covered_seq, started_at
                ) VALUES
                    ('cc-sub-parent', 'claude', 'manager_sub', 'cc-prim-420', 'anthropic/claude-opus-5-5', 'anthropic/claude-opus-5-5',
                     1, 'boot-1', ?, '/tmp/r1', ?, 'high', 20000, 100000, 500.0, 'freestanding', 0, 0, 0, 400.0),
                    ('agy-sub-parent', 'antigravity', 'manager_sub', 'cc-prim-420', 'antigravity/gemini-4-neon', 'antigravity/gemini-4-neon',
                     1, 'boot-1', ?, '/tmp/r2', ?, 'high', 20000, 100000, 500.0, 'freestanding', 0, 0, 0, 400.0)""",
                (b_cc, str(tmp_path), b_agy, str(tmp_path)),
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, parent, requested_model, program_kind, close_on_done, holds_seat, covered_seq, started_at
                ) VALUES ('ses_sub_parent', 'opencode', 'manager_sub', 'cc-prim-420', 'openai/gpt-6-sol', 'freestanding', 0, 0, 0, 400.0)"""
            )

        # 1. Claude manager_sub -> manager_fork.
        res_cc = oc_seat.start_manager_fork(
            title="sub-cc-fork",
            no_wait=True,
            environ={
                "CC_CONTEXT_EXECUTION_ID": "cc-sub-parent",
                "CC_CONTEXT_GENERATION": "1",
                "CC_CONTEXT_BINDING": "sub-cc-bind",
            },
            store=store,
            room=room,
            host=host,
            config_path=oc_cfg,
            catalog=_CATALOG,
        )
        cc_fork_row = _row(store, res_cc["session"])
        assert cc_fork_row["role"] == "manager_fork"
        assert cc_fork_row["parent"] == "cc-sub-parent"

        # 2. Neon manager_sub -> manager_fork.
        res_agy = oc_seat.start_manager_fork(
            title="sub-agy-fork",
            no_wait=True,
            environ={
                "AGY_CONTEXT_EXECUTION_ID": "agy-sub-parent",
                "AGY_CONTEXT_GENERATION": "1",
                "AGY_CONTEXT_BINDING": "sub-agy-bind",
            },
            store=store,
            room=room,
            host=host,
            config_path=oc_cfg,
            catalog=_CATALOG,
        )
        agy_fork_row = _row(store, res_agy["session"])
        assert agy_fork_row["role"] == "manager_fork"
        assert agy_fork_row["parent"] == "agy-sub-parent"

        # 3. OpenCode manager_sub -> manager_fork.
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, n=20, type=None: [
                {
                    "id": "msg_prev",
                    "time": {"completed": 1000},
                    "model": {"providerID": "openai", "id": "gpt-6-sol"},
                    "tokens": {"input": 10000, "output": 0, "reasoning": 0, "cache": {"read": 10000, "write": 0}},
                }
            ],
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6-sol", "limit": {"context": 200000, "input": 100000}}],
        )
        monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
            "id": sid, "location": {"directory": "/native/sub-session-context"},
        })
        monkeypatch.setattr(oc_client, "oc_fork", lambda _sid, before=None: {"id": "ses_sub_fork_1"})
        res_oc = oc_seat.start_manager_fork(
            title="sub-oc-fork",
            before="msg-cut-1",
            no_wait=True,
            environ={"OPENCODE_SESSION_ID": "ses_sub_parent"},
            store=store,
            room=room,
            config_path=oc_cfg,
            catalog=_CATALOG,
        )
        oc_fork_row = _row(store, res_oc["session"])
        assert oc_fork_row["role"] == "manager_fork"
        assert oc_fork_row["parent"] == "ses_sub_parent"
    finally:
        store.close()


def test_app_style_launch_without_cwd_or_prompt_gets_the_manager_launch_spec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The App's New Manager form sends no cwd, systemPrompt or agent (the root cause of its silent 502):
    every engine's launch inputs must come from the one builder, manager_launch_spec."""
    from claude_headless import manager as manager_mod

    monkeypatch.setattr(manager_mod, "latest_prompt_path", lambda: tmp_path / "manager-prompt-latest.md")
    _cfg, oc_cfg = _setup_env_and_ownership(tmp_path, monkeypatch)
    store, room = _open_store(tmp_path)
    try:
        _seed_primary(store, sid="cc-prim-417", seat_number=417, engine="claude", holds_seat=1, closed=False)
        from host_contract import ContractHost

        fake = _RealStartFakeHost(store, tmp_path, oc_cfg)
        # Every host call first passes the REAL Host.dispatch parameter checks, then the fake commits the row.
        host = ContractHost(replies={
            "launch": lambda p: fake.call("launch", **p),
            "antigravity:launch": lambda p: fake.call("antigravity", operation="launch", **p),
        })
        oc_calls: list[dict[str, Any]] = []

        def fake_oc_create(**kw: Any) -> dict[str, Any]:
            oc_calls.append(dict(kw))
            return {"id": f"ses_spec_{len(oc_calls):04d}"}

        monkeypatch.setattr(oc_client, "oc_create_session", fake_oc_create)
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: (200, {}))
        app_style = dict(store=store, room=room, parent_number=417, body="opening", no_wait=True,
                         door=DAN_DOOR, env={}, catalog=_CATALOG, host=host, now=500.0)

        oc_seat.launch_manager_sub_session(engine="claude", m1_key="app:new-manager:spec-cc",
                                           model="anthropic/claude-opus-5-5", variant="xhigh", **app_style)
        launch = fake.calls[-1][1]
        assert launch["cwd"] == manager_mod.MANAGER_CWD
        assert launch["system_prompt"] == manager_mod.compose_manager_prompt()["text"]

        oc_seat.launch_manager_sub_session(engine="antigravity", m1_key="app:new-manager:spec-agy",
                                           model="antigravity/gemini-4-neon", variant="high", **app_style)
        agy = fake.calls[-1][1]
        assert agy["system_prompt"] == manager_mod.compose_agy_manager_prompt()["text"]
        assert agy["system_prompt"].strip()

        oc_seat.launch_manager_sub_session(engine="opencode", m1_key="app:new-manager:spec-oc",
                                           model="openai/gpt-6.1-sol", **app_style)
        oc_seat.launch_manager_sub_session(engine="opencode", m1_key="app:new-manager:spec-oc2",
                                           model="moonshot/kimi-3.1", **app_style)
        assert [c["agent"] for c in oc_calls] == ["manager-gpt", "manager"]
    finally:
        store.close()


def test_manager_launch_spec_defaults_and_explicit_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import model_catalog
    from claude_headless import manager as manager_mod

    monkeypatch.setattr(manager_mod, "latest_prompt_path", lambda: tmp_path / "manager-prompt-latest.md")
    default = model_catalog.claude_launch_descriptor()["launch_default"]
    spec = manager_mod.manager_launch_spec("claude")
    assert (spec["model"], spec["effort"], spec["cwd"]) == (default["model"], default["effort"], manager_mod.MANAGER_CWD)
    assert spec["system_prompt"] == manager_mod.compose_manager_prompt()["text"]
    assert (tmp_path / "manager-prompt-latest.md").read_text(encoding="utf-8") == spec["system_prompt"]
    given = manager_mod.manager_launch_spec("claude", model="m", effort="low", cwd="/tmp", system_prompt="P")
    assert (given["model"], given["effort"], given["cwd"], given["system_prompt"], given["prompt"]) == ("m", "low", "/tmp", "P", None)
    assert manager_mod.manager_launch_spec("opencode", agent="mine")["agent"] == "mine"
    with pytest.raises(ValueError):
        manager_mod.manager_launch_spec("telnet")
