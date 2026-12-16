"""Unit 3 checkpoint 3f (U3-P12 / U3-P13) tests: oc_neon_switch.py on Room + I-3.

Per Conductor ruling [ap:FBE5IN]: live imports of untouched pre-3b/3d/3e `claude_headless.antigravity`
and `claude_headless.client`/`host` fail on `ModuleNotFoundError: seat_turn` until 3b/3d/3e remove
`agy_reads.py` and `oc_agy.py`'s `seat_turn` import. These tests substitute those modules strictly
test-side via pytest `monkeypatch` on `sys.modules` + package attributes to prove `oc_neon_switch`'s
own Room, I-3, CLI, display, drain, and gate contract with zero extra production parameters.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
import sys
import types
from typing import Any

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import claude_headless  # noqa: E402
from claude_headless import census  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.state.schema import ensure as ensure_state  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_neon_switch  # noqa: E402


def _insert_session(store: Store, sid: str, **cols: Any) -> None:
    row: dict[str, Any] = {
        "id": sid,
        "engine": "antigravity",
        "role": "worker",
        "generation": 1,
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        **cols,
    }
    names = list(row.keys())
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            tuple(row[k] for k in names),
        )


def _insert_passing_prompt(store: Store, sid: str) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO messages (
                   key, kind, sender, "to", body, wake, delivery, created_at, state,
                   passed_to, generation, claims
               ) VALUES (
                   ?, 'steer', 'cc-mgr', ?, 'hi', 'now', 'steer', 100.0, 'passing',
                   ?, 1, 1
               )""",
            (f"k:{sid}", sid, sid),
        )


class _StubHostNotSent(OSError):
    pass


class _StubHostError(RuntimeError):
    def __init__(self, code: str, message: str, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.error = {"code": code, "message": message, "extra": extra or {}}
        self.extra = extra or {}


def _install_host_client_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    default_socket: Path,
    log: list[dict[str, Any]],
    reply: dict[str, Any] | None = None,
    raise_on: dict[str, Exception] | None = None,
) -> None:
    host_mod = types.ModuleType("claude_headless.host")
    host_mod.SOCKET_PATH = default_socket  # type: ignore[attr-defined]

    class _StubClient:
        def __init__(self, socket_path: str):
            self.socket_path = str(socket_path)

        def request(self, method: str, **kwargs: Any) -> dict[str, Any]:
            log.append({"socket": self.socket_path, "method": method, "kwargs": dict(kwargs)})
            if raise_on and method in raise_on:
                raise raise_on[method]
            if method == "health":
                return {
                    "antigravity_operations": ["neon_gate"],
                    "implemented": ["drain", "antigravity"],
                }
            return dict(reply or {})

    client_mod = types.ModuleType("claude_headless.client")
    client_mod.Client = _StubClient  # type: ignore[attr-defined]
    client_mod.HostNotSent = _StubHostNotSent  # type: ignore[attr-defined]
    client_mod.HostError = _StubHostError  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "claude_headless.host", host_mod)
    monkeypatch.setitem(sys.modules, "claude_headless.client", client_mod)
    monkeypatch.setattr(claude_headless, "host", host_mod, raising=False)
    monkeypatch.setattr(claude_headless, "client", client_mod, raising=False)


def _install_antigravity_stub(
    monkeypatch: pytest.MonkeyPatch,
    *,
    enrolled_by_email: dict[str, str],
    calls: list[tuple[str, dict[str, Any]]],
) -> None:
    def _login_account(*, login_path=None, retry_delay: float = 0.0) -> dict[str, Any]:
        calls.append(("login_account", {"login_path": login_path, "retry_delay": retry_delay}))
        path = census.neon_login_path(login_path)
        data = json.loads(path.read_text(encoding="utf-8"))
        email = data.get("id_token_email", "").strip().lower()
        label = enrolled_by_email.get(email)
        if not label:
            return {"identity": None, "label": "neon:unknown", "reason": "unenrolled_account"}
        ident = hashlib.sha256(email.encode("utf-8")).hexdigest()[:16]
        return {"identity": ident, "label": label}

    def _check_login_structure(*, login_path=None, agy_version=None, binary_path=None) -> dict[str, Any]:
        calls.append(
            (
                "check_login_structure",
                {"login_path": login_path, "agy_version": agy_version, "binary_path": binary_path},
            )
        )
        path = census.neon_login_path(login_path)
        data = json.loads(path.read_text(encoding="utf-8"))
        acct = _login_account(login_path=path, retry_delay=0)
        bin_path = Path(binary_path) if binary_path is not None else Path("/nonexistent/agy")
        is_elf = bin_path.is_file() and bin_path.read_bytes()[:4] == b"\x7fELF"
        ok = bool(acct["identity"]) and is_elf and bin_path.name == "agy"
        return {
            "ok": ok,
            "agy_version": agy_version,
            "structure": {k: type(v).__name__ for k, v in data.items()},
            "expected_key": "id_token_email",
            "has_expected_key": "id_token_email" in data,
            "binary": {
                "ok": is_elf and bin_path.name == "agy",
                "program_name": bin_path.name,
                "expected": "agy",
                "is_elf": is_elf,
            },
            "account": {"identity": acct["identity"], "label": acct["label"]},
            "reason": None if ok else "check_failed",
            "fix": None,
        }

    agy_mod = types.ModuleType("claude_headless.antigravity")
    agy_mod.login_account = _login_account  # type: ignore[attr-defined]
    agy_mod.check_login_structure = _check_login_structure  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "claude_headless.antigravity", agy_mod)
    monkeypatch.setattr(claude_headless, "antigravity", agy_mod, raising=False)


def _write_fake_elf(tmp_path: Path) -> Path:
    binary = tmp_path / "agy"
    binary.write_bytes(b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 16)
    binary.chmod(0o755)
    return binary


def test_no_prompt_refusal_and_no_enumeration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    source = inspect.getsource(oc_neon_switch)
    for forbidden in (
        "session_card", "make_decider", "nearest_runtime", "_resolve_decider_args",
        "agy_processes", "neon_quiet", "OC_CLAUDE_HOST_SOCKET",
        "HOST_QUIET_TIMEOUT_S", "HOST_HEALTH_TIMEOUT_S",
        "--decider-kind", "--decider-ref", "--timeout", "--account",
        "login_reader", "check_reader", "client_factory", "default_socket_path",
    ):
        assert forbidden not in source, f"forbidden reference in oc_neon_switch.py: {forbidden}"

    calls: list[dict[str, Any]] = []
    default_sock = tmp_path / "default-host.sock"
    _install_host_client_stubs(
        monkeypatch,
        default_socket=default_sock,
        log=calls,
        reply={
            "ok": True,
            "action": "open",
            "recorded": True,
            "gate": {
                "state": "open",
                "set_at": "2026-12-15T12:00:00Z",
                "set_by": "cc-mgr",
                "version": 2,
            },
            "closed": [],
            "not_settled": [],
        },
    )

    # Ambient host socket env override is ignored; blank explicit socket refuses.
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(tmp_path / "ignored.sock"))
    assert oc_neon_switch._socket_path(None) == str(default_sock)
    with pytest.raises(ValueError):
        oc_neon_switch._socket_path("   ")

    store = Store.memory()
    try:
        ensure_state(store)

        # quiet without --session or --program-seats refuses loudly (never enumerates).
        rc = oc_neon_switch.main(["quiet", "--json"], store=store)
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "invalid_argument"

        # Blank --session refuses loudly.
        rc_blank = oc_neon_switch.main(["quiet", "--session", "   ", "--json"], store=store)
        assert rc_blank == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

        # drain without --session refuses loudly with ZERO host calls.
        rc_drain_empty = oc_neon_switch.main(
            ["drain", "--json"],
            env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr", "CC_CONTEXT_BINDING": "tok-1"},
        )
        assert rc_drain_empty == 2
        assert calls == []
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

        # drain and gate open execute with zero prompt-open refusal even with a live Neon prompt.
        _insert_session(store, "agy-live", seat="program:[ap:NS0010]", holds_seat=1, program="[ap:NS0010]")
        _insert_passing_prompt(store, "agy-live")

        env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "tok-1",
            "UNRELATED_SECRET": "must-not-forward",
        }
        rc_drain = oc_neon_switch.main(["drain", "--session", "agy-live", "--json"], env=env)
        assert rc_drain == 0
        capsys.readouterr()
        drain_call = [c for c in calls if c["method"] == "drain"][0]
        assert drain_call["socket"] == str(default_sock)
        assert drain_call["kwargs"]["sessions"] == ["agy-live"]
        assert drain_call["kwargs"]["caller"] == "cc-mgr"
        assert drain_call["kwargs"]["binding"] == "tok-1"
        assert "timeout" not in drain_call["kwargs"]
        assert "decider" not in drain_call["kwargs"]

        calls.clear()
        rc_open = oc_neon_switch.main(["gate", "open", "--expected-version", "1", "--json"], env=env)
        assert rc_open == 0
        capsys.readouterr()
        open_call = [c for c in calls if c["method"] == "antigravity"][0]
        assert open_call["kwargs"] == {
            "connect_wait": False,
            "operation": "neon_gate",
            "action": "open",
            "caller": "cc-mgr",
            "env": {
                "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
                "CC_CONTEXT_GENERATION": "1",
                "CC_CONTEXT_BINDING": "tok-1",
            },
            "expected_version": 1,
        }
        assert "account" not in open_call["kwargs"]
        assert "UNRELATED_SECRET" not in open_call["kwargs"]["env"]
        health_call = [c for c in calls if c["method"] == "health"][0]
        assert "deadline" not in health_call["kwargs"]

        # Negative --expected-version refuses loudly with exit 2 and ZERO host calls.
        calls.clear()
        rc_neg = oc_neon_switch.main(["gate", "close", "--expected-version", "-1", "--json"], env=env)
        assert rc_neg == 2
        assert calls == []
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

        # Plain text formatting follows §3.11 fields (zero legacy epoch/reason) and shows not recorded when absent.
        assert oc_neon_switch._format_gate({"ok": True, "recorded": False, "gate": None}) == "gate: not recorded"
        fmt = oc_neon_switch._format_gate({
            "ok": True,
            "recorded": True,
            "gate": {
                "state": "closed",
                "set_at": "2026-12-15T12:00:00Z",
                "set_by": "cc-mgr",
                "version": 3,
            },
        })
        assert "gate: closed (version=3)" in fmt
        assert "set_at: 2026-12-15T12:00:00Z · set_by: cc-mgr" in fmt
        assert "epoch=" not in fmt and "reason:" not in fmt

        # Removed legacy CLI flags are rejected by argparse (exit 2).
        for bad_argv in (
            ["quiet", "--session", "agy-live", "--timeout", "5"],
            ["drain", "--session", "agy-live", "--timeout", "5"],
            ["drain", "--session", "agy-live", "--decider-kind", "dan"],
            ["drain", "--session", "agy-live", "--decider-ref", "dan"],
            ["gate", "close", "--decider-kind", "dan"],
            ["gate", "open", "--account", "neon:primary"],
            ["gate", "open", "--decider-kind", "dan"],
        ):
            with pytest.raises(SystemExit) as sysexit:
                oc_neon_switch.main(bad_argv, store=store, env=env)
            assert sysexit.value.code == 2
    finally:
        store.close()


def test_caller_by_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    # Single I-3 identities for Claude, Neon, and OpenCode.
    assert oc_neon_switch._caller_binding(
        {"CC_CONTEXT_EXECUTION_ID": "cc-1", "CC_CONTEXT_BINDING": "b-cc"}
    ) == ("cc-1", "b-cc")
    assert oc_neon_switch._caller_binding(
        {"AGY_CONTEXT_EXECUTION_ID": "agy-1", "AGY_CONTEXT_BINDING": "b-agy"}
    ) == ("agy-1", "b-agy")
    assert oc_neon_switch._caller_binding({"OPENCODE_SESSION_ID": "ses_1"}) == ("ses_1", None)

    # Zero fallback on missing or ambiguous identity.
    with pytest.raises(IdentityRefused) as no_id:
        oc_neon_switch._caller_binding({"USER": "dan"})
    assert no_id.value.code == "no_identity"

    with pytest.raises(IdentityRefused) as sev_id:
        oc_neon_switch._caller_binding({
            "AGY_CONTEXT_EXECUTION_ID": "agy-1",
            "CC_CONTEXT_EXECUTION_ID": "cc-1",
        })
    assert sev_id.value.code == "several_identities"

    calls: list[dict[str, Any]] = []
    _install_host_client_stubs(
        monkeypatch,
        default_socket=tmp_path / "host.sock",
        log=calls,
        reply={
            "ok": True,
            "action": "status",
            "recorded": True,
            "gate": {
                "state": "open",
                "set_at": "2026-12-15T12:00:00Z",
                "set_by": "cc-1",
                "version": 3,
            },
        },
    )

    # Mutating CLI commands refuse missing/multiple identity BEFORE contacting the host.
    for argv in (
        ["drain", "--session", "agy-1", "--json"],
        ["gate", "close", "--json"],
        ["gate", "open", "--json"],
    ):
        for bad_env, expected_code in (
            ({"USER": "dan"}, "no_identity"),
            ({"AGY_CONTEXT_EXECUTION_ID": "agy-1", "OPENCODE_SESSION_ID": "ses_1"}, "several_identities"),
        ):
            calls.clear()
            rc = oc_neon_switch.main(argv, env=bad_env)
            assert rc == 1
            assert calls == []
            payload = json.loads(capsys.readouterr().out)
            assert payload["ok"] is False
            assert payload["error"]["code"] == expected_code

    # Read-only gate status needs no session caller identity.
    calls.clear()
    rc_status = oc_neon_switch.main(["gate", "status", "--json"], env={})
    assert rc_status == 0
    assert json.loads(capsys.readouterr().out)["gate"]["state"] == "open"
    assert [c["method"] for c in calls] == ["health", "antigravity"]

    # HostNotSent and HostError surface cleanly with non-zero exits.
    _install_host_client_stubs(
        monkeypatch,
        default_socket=tmp_path / "host.sock",
        log=calls,
        raise_on={"health": _StubHostNotSent("connection refused")},
    )
    assert oc_neon_switch.main(["gate", "status", "--json"], env={}) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "host_unavailable"

    _install_host_client_stubs(
        monkeypatch,
        default_socket=tmp_path / "host.sock",
        log=calls,
        raise_on={"antigravity": _StubHostError("gate_denied", "denied by host")},
    )
    assert oc_neon_switch.main(
        ["gate", "close", "--json"],
        env={"OPENCODE_SESSION_ID": "ses_1"},
    ) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "gate_denied"


def test_quiet_check_named_or_program_seats_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    login_file = tmp_path / "neon-oauth-token.json"
    login_file.write_text(json.dumps({"id_token_email": "dan@example.com"}), encoding="utf-8")
    fake_agy = _write_fake_elf(tmp_path)
    agy_calls: list[tuple[str, dict[str, Any]]] = []
    _install_antigravity_stub(
        monkeypatch,
        enrolled_by_email={"dan@example.com": "neon:primary"},
        calls=agy_calls,
    )

    store = Store.memory()
    try:
        ensure_state(store)
        _insert_session(
            store,
            "agy-lead",
            engine="antigravity",
            role="conductor",
            program="[ap:NS0001]",
            seat="program:[ap:NS0001]",
            seat_number=1,
            holds_seat=1,
        )
        _insert_passing_prompt(store, "agy-lead")
        _insert_session(
            store,
            "cc-lead",
            engine="claude",
            role="conductor",
            program="[ap:NS0002]",
            seat="program:[ap:NS0002]",
            seat_number=1,
            holds_seat=1,
        )
        _insert_session(
            store,
            "agy-unseated",
            engine="antigravity",
            role="worker",
            program="[ap:NS0001]",
            holds_seat=0,
        )

        # (1) quiet --program-seats: strictly program seat holders only, never unseated workers.
        rc = oc_neon_switch.main(["quiet", "--program-seats", "--json"], store=store, login_path=login_file)
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert out["scope"] == "program seat holders only"
        assert "verdict" not in out
        assert out["prompt_refusal"] is False
        assert out["non_neon_program_seats"] == 1
        assert [s["id"] for s in out["sessions"]] == ["agy-lead"]
        assert out["sessions"][0]["engine"] == "antigravity"
        assert out["sessions"][0]["seat"] == "program:[ap:NS0001]"
        assert "turn" in out["sessions"][0]
        assert out["login_account"]["label"] == "neon:primary"
        assert out["login_account"]["identity"] is not None
        assert agy_calls[-1] == ("login_account", {"login_path": login_file, "retry_delay": 0})

        # (2) quiet --session: strictly the operator-named sessions, reporting not_found without crashing.
        rc2 = oc_neon_switch.main(
            ["quiet", "--session", "agy-unseated", "--session", "agy-missing", "--json"],
            store=store,
            login_path=login_file,
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["scope"] == "named sessions only"
        assert [s["id"] for s in out2["sessions"]] == ["agy-unseated", "agy-missing"]
        assert out2["sessions"][0]["error"] is None
        assert out2["sessions"][1]["error"]["code"] == "not_found"

        # (3) check with --program-seats reads fixed login file + binary + Room with ZERO host call.
        rc3 = oc_neon_switch.main(
            [
                "check",
                "--login-path", str(login_file),
                "--binary-path", str(fake_agy),
                "--agy-version", "1.5.29",
                "--program-seats",
                "--json",
            ],
            store=store,
        )
        assert rc3 == 0
        out3 = json.loads(capsys.readouterr().out)
        assert out3["ok"] is True
        assert out3["account"]["label"] == "neon:primary"
        assert out3["binary"]["ok"] is True
        assert out3["scope"] == "program seat holders only"
        assert [s["id"] for s in out3["sessions"]] == ["agy-lead"]
        assert out3["prompt_refusal"] is False

        # (4) check without session flags needs no store at all.
        rc4 = oc_neon_switch.main(
            ["check", "--login-path", str(login_file), "--binary-path", str(fake_agy), "--json"],
        )
        assert rc4 == 0
        out4 = json.loads(capsys.readouterr().out)
        assert out4["ok"] is True
        assert "scope" not in out4
    finally:
        store.close()


def test_gate_real_host_round_trip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Real Host + engine.sqlite3 Unix-socket round-trip for oc_neon_switch gate status/open/close."""
    import asyncio
    import threading
    import tempfile
    import shutil

    from claude_headless import host as real_host_mod
    from engine.neon_gate import schema as neon_gate_schema

    short_dir = Path(tempfile.mkdtemp(prefix="ns-", dir="/tmp"))
    eng = Store.open(tmp_path / "engine.sqlite3", create=True)
    ensure_state(eng)
    neon_gate_schema.ensure(eng)
    token = "tok-real-rt"
    _insert_session(
        eng,
        "cc-mgr-rt",
        engine="claude",
        role="manager",
        seat="role:primary",
        holds_seat=1,
        generation=1,
        binding_sha256=hashlib.sha256(token.encode("utf-8")).hexdigest(),
    )
    sock = short_dir / "h.sock"
    ready = threading.Event()
    stop_holder: dict[str, Any] = {}
    h = real_host_mod.Host(root=short_dir / "host", socket_path=sock, engine_store=eng)

    def _serve() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        stop_holder["loop"] = loop

        async def _run() -> None:
            server = await asyncio.start_unix_server(h.connection, path=str(sock))
            stop_holder["server"] = server
            ready.set()
            async with server:
                try:
                    await server.serve_forever()
                except asyncio.CancelledError:
                    pass

        task = loop.create_task(_run())
        stop_holder["task"] = task
        try:
            loop.run_until_complete(task)
        finally:
            loop.close()

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    ready.wait()
    try:
        mgr_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr-rt",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": token,
        }
        # Empty table -> status prints "gate: not recorded".
        assert oc_neon_switch.main(["gate", "status", "--socket", str(sock)], env={}) == 0
        assert capsys.readouterr().out.strip() == "gate: not recorded"

        # Open with CAS expected_version=0 -> v1 open.
        assert oc_neon_switch.main(
            ["gate", "open", "--expected-version", "0", "--socket", str(sock), "--json"],
            env=mgr_env,
        ) == 0
        opened = json.loads(capsys.readouterr().out)
        assert opened["ok"] is True
        assert opened["gate"]["state"] == "open"
        assert opened["gate"]["version"] == 1
        assert opened["gate"]["set_by"] == "cc-mgr-rt"

        # Stale CAS expected_version=0 refuses gate_version_mismatch.
        assert oc_neon_switch.main(
            ["gate", "close", "--expected-version", "0", "--socket", str(sock), "--json"],
            env=mgr_env,
        ) == 1
        err = json.loads(capsys.readouterr().out)
        assert err["ok"] is False
        assert err["error"]["code"] == "gate_version_mismatch"

        # Close with CAS expected_version=1 -> v2 closed, plain text displays §3.11 fields.
        assert oc_neon_switch.main(
            ["gate", "close", "--expected-version", "1", "--socket", str(sock)],
            env=mgr_env,
        ) == 0
        text_out = capsys.readouterr().out
        assert "gate: closed (version=2)" in text_out
        assert "set_by: cc-mgr-rt" in text_out
    finally:
        loop = stop_holder.get("loop")
        task = stop_holder.get("task")
        if loop is not None and task is not None:
            loop.call_soon_threadsafe(task.cancel)
        thread.join()
        h.close_stores()
        eng.close()
        shutil.rmtree(short_dir, ignore_errors=True)
