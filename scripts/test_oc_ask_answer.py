"""Unit 4 checkpoint 4a tests for oc_ask.py (U4-P1 + U4-P7 + CQ-1)."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import sys
import time
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_ask
from engine import identity
from engine.msg.store import Mail
from engine.room import Room
from engine.state import StateRefused, VALID_EXTENSION_INTERFACES, cutover
from engine.store import Store


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "u4_4a_ask.sqlite3", create=True)
    exts = identity.load_extension_fillers()
    required_schemas = {"state"}
    for iface in VALID_EXTENSION_INTERFACES:
        for piece, _hook in exts.hooks_for(iface):
            required_schemas.update(exts.store_modules_for(piece, iface))
    for schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        if schema_name in required_schemas:
            ensure_fn(store)
    return store


def _seed_program(store: Store, prog_id: str, *, lifecycle: str = "open") -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle)
               VALUES (?, 'full', 'Ask Test Program', 1000.0, 'ses_seed', '[]', ?)""",
            (prog_id, lifecycle),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    socket: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    close_requested_at: float | None = None,
    model: str | None = None,
    requested_model: str | None = None,
    context_tokens: int | None = None,
    context_window: int | None = None,
    context_at: float | None = None,
    context_target: float | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
) -> dict[str, str]:
    gen = 1 if engine in ("claude", "antigravity") else None
    secret = f"sec-{sid}" if engine in ("claude", "antigravity") else None
    bhash = _sha256(secret) if secret else None
    eff_boot_id = boot_id if boot_id is not None else ("boot-ask-1" if engine in ("claude", "antigravity") else None)
    run_dir = "/tmp/run-ask" if engine in ("claude", "antigravity") else None

    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model,
                generation, pid, pid_start, boot_id, binding_sha256, run_dir,
                seat, seat_number, holds_seat, covered_seq,
                context_tokens, context_window, context_at, context_target,
                started_at, close_requested_at, program_kind, close_on_done
            ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 1000.0, ?, ?, 0)""",
            (
                sid,
                engine,
                program,
                socket,
                role,
                model,
                requested_model,
                gen,
                pid,
                pid_start,
                eff_boot_id,
                bhash,
                run_dir,
                seat,
                seat_number,
                holds_seat,
                context_tokens,
                context_window,
                context_at,
                context_target,
                close_requested_at,
                "program" if program else "freestanding",
            ),
        )

    if engine == "claude":
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": secret or "",
        }
    if engine == "antigravity":
        return {
            "AGY_CONTEXT_EXECUTION_ID": sid,
            "AGY_CONTEXT_GENERATION": "1",
            "AGY_CONTEXT_BINDING": secret or "",
        }
    return {"OPENCODE_SESSION_ID": sid}


def _write_q(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_ask_is_one_mail_send(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_asker_one", socket="[ap:ASK001]")
        _seed_session(store, "cc-target-one", engine="claude")
        qf = _write_q(tmp_path, "q1.md", "What is the current status?")
        lines: list[str] = []

        args = oc_ask.build_parser().parse_args(
            ["cc-target-one", "--file", str(qf), "--key", "one-send", "--no-record"]
        )
        rc = oc_ask.ask(args, store=store, env=asker_env, out=lines.append)
        assert rc == 0
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
        row = Room.over(store).message_by_key("ask:ses_asker_one:one-send")["data"]
        assert row["kind"] == "ask"
        assert row["sender"] == "ses_asker_one"
        assert row["to"] == "cc-target-one"
        assert row["delivery"] == "steer"
        assert row["state"] == "waiting"
        assert row["body"] == "What is the current status?"
        assert any(f"M-{row['id']}" in line for line in lines)
    finally:
        store.close()


def test_ask_defaults_to_steer_and_preserves_explicit_queue_on_every_engine(
    tmp_path: Path,
) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_asker_all")
        _seed_session(store, "cc-busy-1", engine="claude")
        _seed_session(store, "ses_busy_1", engine="opencode")
        _seed_session(store, "agy-busy-1", engine="antigravity")
        _seed_program(store, "[ap:PRGA01]")
        qf = _write_q(tmp_path, "q.md", "Answer at the next supported pause.")

        targets = [
            ("cc-def", ["cc-busy-1", "--file", str(qf), "--no-record", "--key", "cc-def"], "cc-busy-1"),
            ("cc-q", ["cc-busy-1", "--queue", "--file", str(qf), "--no-record", "--key", "cc-q"], "cc-busy-1"),
            ("oc-def", ["ses_busy_1", "--file", str(qf), "--no-record", "--key", "oc-def"], "ses_busy_1"),
            ("oc-q", ["ses_busy_1", "--queue", "--file", str(qf), "--no-record", "--key", "oc-q"], "ses_busy_1"),
            ("agy-def", ["agy-busy-1", "--file", str(qf), "--no-record", "--key", "agy-def"], "agy-busy-1"),
            ("agy-q", ["agy-busy-1", "--queue", "--file", str(qf), "--no-record", "--key", "agy-q"], "agy-busy-1"),
            ("seat-def", ["--manager", "inbox", "--file", str(qf), "--no-record", "--key", "seat-def"], "role:inbox"),
            ("seat-q", ["--manager", "primary", "--queue", "--file", str(qf), "--no-record", "--key", "seat-q"], "role:primary"),
            ("prog-def", ["[ap:PRGA01]", "--file", str(qf), "--no-record", "--key", "prog-def"], "program:[ap:PRGA01]"),
            ("prog-q", ["[ap:PRGA01]", "--queue", "--file", str(qf), "--no-record", "--key", "prog-q"], "program:[ap:PRGA01]"),
        ]
        for key, cli, expected_to in targets:
            args = oc_ask.build_parser().parse_args(cli)
            rc = oc_ask.ask(args, store=store, env=asker_env, out=lambda _s: None)
            assert rc == 0
            row = Room.over(store).message_by_key(f"ask:ses_asker_all:{key}")["data"]
            assert row["kind"] == "ask"
            assert row["to"] == expected_to
            assert row["delivery"] == ("queue" if "--queue" in cli else "steer")
    finally:
        store.close()


def test_ask_accepts_standing_seats_and_socket_target(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_addr_caller")
        _seed_program(store, "[ap:PRG200]")
        _seed_session(store, "cc-sock-unique", engine="claude", socket="[ap:SOCK01]")
        _seed_session(store, "ses_sock_dup1", engine="opencode", socket="[ap:SOCK02]")
        _seed_session(store, "ses_sock_dup2", engine="opencode", socket="[ap:SOCK02]")
        _seed_session(store, "ses_sock_closed", engine="opencode", socket="[ap:SOCK03]", close_requested_at=1050.0)
        qf = _write_q(tmp_path, "addr.md", "Routing test.")

        for key, cli, expected_to in (
            ("t-sid", ["cc-sock-unique", "--file", str(qf), "--no-record", "--key", "t-sid"], "cc-sock-unique"),
            ("t-prog", ["[ap:PRG200]", "--file", str(qf), "--no-record", "--key", "t-prog"], "program:[ap:PRG200]"),
            ("t-inb", ["--manager", "inbox", "--file", str(qf), "--no-record", "--key", "t-inb"], "role:inbox"),
            ("t-dsk", ["--manager", "desk", "--file", str(qf), "--no-record", "--key", "t-dsk"], "role:desk"),
            ("t-pri", ["--manager", "primary", "--file", str(qf), "--no-record", "--key", "t-pri"], "role:primary"),
            ("t-alc", ["role:allocator", "--file", str(qf), "--no-record", "--key", "t-alc"], "role:allocator"),
            ("t-sck", ["[ap:SOCK01]", "--file", str(qf), "--no-record", "--key", "t-sck"], "cc-sock-unique"),
        ):
            assert oc_ask.ask(oc_ask.build_parser().parse_args(cli), store=store, env=asker_env, out=lambda _s: None) == 0
            row = Room.over(store).message_by_key(f"ask:ses_addr_caller:{key}")["data"]
            assert row["to"] == expected_to

        # Closed or unknown socket refuses no_session_for_socket
        with pytest.raises(oc_ask.Refused, match="no_session_for_socket"):
            oc_ask.ask(
                oc_ask.build_parser().parse_args(["[ap:SOCK03]", "--file", str(qf), "--no-record"]),
                store=store,
                env=asker_env,
            )

        # Multiple open sessions on one socket refuses ambiguous_socket
        with pytest.raises(oc_ask.Refused, match="ambiguous_socket"):
            oc_ask.ask(
                oc_ask.build_parser().parse_args(["[ap:SOCK02]", "--file", str(qf), "--no-record"]),
                store=store,
                env=asker_env,
            )

        # Unknown bare session id refuses no_session_row
        with pytest.raises(oc_ask.Refused, match="no_session_row"):
            oc_ask.ask(
                oc_ask.build_parser().parse_args(["cc-does-not-exist", "--file", str(qf), "--no-record"]),
                store=store,
                env=asker_env,
            )
    finally:
        store.close()


def test_ask_key_deduplicates_retries_and_skips_window_b_capture(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_key_ask", socket="[ap:ASK900]")
        _seed_session(store, "ses_target_k")
        qf = _write_q(tmp_path, "qk.md", "Dedup question.")
        captures: list[tuple[str, str]] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            return "[ap:QAREC1]"

        cli = ["ses_target_k", "--file", str(qf), "--key", "retry-ask"]
        rc1 = oc_ask.ask(oc_ask.build_parser().parse_args(cli), store=store, env=asker_env, capture=fake_capture, out=lambda _s: None)
        rc2 = oc_ask.ask(oc_ask.build_parser().parse_args(cli), store=store, env=asker_env, capture=fake_capture, out=lambda _s: None)
        assert rc1 == 0
        assert rc2 == 0
        assert len(captures) == 1
        assert captures[0][0] == "[ap:ASK900]"
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
        row = Room.over(store).message_by_key("ask:ses_key_ask:retry-ask")["data"]
        assert row["record"] == "[ap:QAREC1]"
    finally:
        store.close()


def test_ask_defaults_to_caller_socket_or_refuses_no_fallback(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with_sock_env = _seed_session(store, "ses_with_sock", socket="[ap:HOME01]")
        no_sock_env = _seed_session(store, "ses_no_sock", socket=None)
        _seed_session(store, "ses_target_s", socket="[ap:TARG01]")
        qf = _write_q(tmp_path, "qs.md", "Placement question.")
        captured_parents: list[str] = []

        def fake_capture(parent: str, title: str, body: str) -> str:
            captured_parents.append(parent)
            return f"[ap:QA00{len(captured_parents)}]"

        # 1. Explicit --socket wins over caller socket
        rc = oc_ask.ask(
            oc_ask.build_parser().parse_args(
                ["ses_target_s", "--socket", "[ap:EXPL01]", "--key", "s1", "--file", str(qf)]
            ),
            store=store,
            env=with_sock_env,
            capture=fake_capture,
            out=lambda _s: None,
        )
        assert rc == 0
        assert captured_parents == ["[ap:EXPL01]"]
        assert Room.over(store).message_by_key("ask:ses_with_sock:s1")["data"]["record"] == "[ap:QA001]"

        # 2. Default uses caller's launch-recorded socket (never target's)
        rc = oc_ask.ask(
            oc_ask.build_parser().parse_args(["ses_target_s", "--key", "s2", "--file", str(qf)]),
            store=store,
            env=with_sock_env,
            capture=fake_capture,
            out=lambda _s: None,
        )
        assert rc == 0
        assert captured_parents == ["[ap:EXPL01]", "[ap:HOME01]"]

        # 3. --no-record skips capture
        rc = oc_ask.ask(
            oc_ask.build_parser().parse_args(["ses_target_s", "--no-record", "--key", "s3", "--file", str(qf)]),
            store=store,
            env=no_sock_env,
            capture=fake_capture,
            out=lambda _s: None,
        )
        assert rc == 0
        assert len(captured_parents) == 2
        assert Room.over(store).message_by_key("ask:ses_no_sock:s3")["data"]["record"] is None

        # 4. Caller with null socket and no --socket/--no-record refuses no_caller_socket (zero fallback!)
        with pytest.raises(oc_ask.Refused, match="no_caller_socket"):
            oc_ask.ask(
                oc_ask.build_parser().parse_args(["ses_target_s", "--key", "s4", "--file", str(qf)]),
                store=store,
                env=no_sock_env,
                capture=fake_capture,
            )
        assert len(captured_parents) == 2
        assert Room.over(store).message_by_key("ask:ses_no_sock:s4")["ok"] is False
    finally:
        store.close()


@pytest.mark.parametrize("missing_id", [False, True])
def test_ask_capture_reads_detail_handle_before_mail_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], missing_id: bool,
) -> None:
    import oc_common

    calls = []

    class Fake:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, tool, verb, params):
            calls.append((tool, verb, params))
            detail = {
                "success": True, "nodes_created": 1,
                "root_node_ids": ["2dcf692b-891d-43c4-9fe1-eccec342b640"],
                "_source": {"content": {"name": params["name"], "note_chars": 0}},
            }
            if not missing_id:
                detail["ap_id"] = "[ap:88GVJH]"
            detail["uuid"] = "2dcf692b-891d-43c4-9fe1-eccec342b640"
            reply = json.dumps({
                "success": True, "operation": "anchor.point.capture",
                "changed": True, "warnings": [], "detail": detail,
            })
            assert "[ap:X36V6H]" in reply
            if not missing_id:
                assert reply.index("[ap:X36V6H]") < reply.index("[ap:88GVJH]")
            return reply

    monkeypatch.setattr(oc_common, "Workflowy", Fake)
    store = _open_store(tmp_path)
    try:
        env = _seed_session(store, "ses_ask_cite")
        _seed_session(store, "ses_target_s")
        question = "About [ap:X36V6H]: which unit owns this?"
        f = _write_q(tmp_path, "question-citation.md", question)
        real_ask = oc_ask.ask
        monkeypatch.setattr(
            oc_ask, "ask",
            lambda a: real_ask(a, store=store, env=env, capture=None),
        )
        rc = oc_ask.main([
            "ses_target_s", "--socket", "[ap:EXPL01]", "--key", "q-cite", "--file", str(f),
        ])
        assert len(calls) == 1
        tool, verb, params = calls[0]
        assert (tool, verb) == ("anchor", "point.capture")
        assert params["parent_handle"] == "[ap:EXPL01]"
        assert params["ap_id"] == "auto"
        assert params["tags"] == ["prog-steer--expand"]
        assert params["name"] == f"💬 Q&A · {question}"
        if missing_id:
            assert rc == 4
            err = capsys.readouterr().err
            assert "capture_failed" in err and "is not known" in err
            assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
        else:
            assert rc == 0
            row = Room.over(store).message_by_key("ask:ses_ask_cite:q-cite")["data"]
            assert row["record"] == "[ap:88GVJH]"
    finally:
        store.close()


def test_ask_resolves_no_seat_at_send(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_empty_seat_asker")
        _seed_program(store, "[ap:PRG300]")
        qf = _write_q(tmp_path, "empty.md", "Wait for next holder.")

        for seat in ("role:desk", "role:inbox", "role:primary", "program:[ap:PRG300]"):
            assert Room.over(store).seat(seat)["data"]["status"] == "no_holder"

        for key, cli, expected_to in (
            ("e-desk", ["--manager", "desk", "--file", str(qf), "--no-record", "--key", "e-desk"], "role:desk"),
            ("e-inb", ["--manager", "inbox", "--file", str(qf), "--no-record", "--key", "e-inb"], "role:inbox"),
            ("e-pri", ["--manager", "primary", "--file", str(qf), "--no-record", "--key", "e-pri"], "role:primary"),
            ("e-prg", ["[ap:PRG300]", "--file", str(qf), "--no-record", "--key", "e-prg"], "program:[ap:PRG300]"),
        ):
            assert oc_ask.ask(oc_ask.build_parser().parse_args(cli), store=store, env=asker_env, out=lambda _s: None) == 0
            row = Room.over(store).message_by_key(f"ask:ses_empty_seat_asker:{key}")["data"]
            assert row["to"] == expected_to
            assert row["delivery"] == "steer"
            assert row["state"] == "waiting"
    finally:
        store.close()


def test_g7_has_no_code_default_window_or_fraction() -> None:
    src = Path(oc_ask.__file__).read_text(encoding="utf-8")
    assert "0.90" not in src
    assert "0.95" not in src

    # The supported window is a profile fact, never a literal code default:
    # derive the active Neon policy from config/context_profiles.json and prove oc_ask uses it.
    profiles = json.loads(
        (Path(oc_ask.__file__).resolve().parent.parent / "config" / "context_profiles.json").read_text(encoding="utf-8")
    )
    neon_row = next(row for row in profiles["profiles"] if row.get("name") == "Gemini 4 Neon")
    assert "refuse" in neon_row and neon_row["refuse"] is None
    assert isinstance(neon_row["window"], int) and not isinstance(neon_row["window"], bool) and neon_row["window"] > 0
    assert str(neon_row["window"]) not in src
    neon_reading = oc_ask.context_reading(
        session={
            "engine": "antigravity",
            "model": "antigravity/gemini-4-neon",
            "role": "worker",
            "context_tokens": 475_000,
            "context_window": 1_048_576,
            "context_at": 1797354000.0,
            "context_target": None,
        }
    )
    assert neon_reading is not None
    assert neon_reading["window"] == neon_row["window"]
    assert neon_reading["profile_window"] == neon_row["window"]
    assert neon_reading["profile_name"] == "Gemini 4 Neon"
    assert neon_reading["state"] == "warn"
    assert neon_reading["refusal_line"] is None

    # Partial or host-shaped reports lacking explicit declared lines return None (never guess defaults)
    assert oc_ask.context_reading() is None
    assert oc_ask.context_reading(report={"occupancy_tokens": 450000, "window_tokens": 500000}) is None
    assert oc_ask.context_reading(report={"used": 450000, "window": 500000}) is None

    # Session with fill but no confirmed model or no exact profile / target returns structured not_known (zero guessed defaults)
    sess_no_model = oc_ask.context_reading(session={"context_tokens": 450000, "context_window": 500000})
    assert sess_no_model is not None
    assert sess_no_model["state"] == "not_known"
    assert sess_no_model["handoff"] is None
    assert sess_no_model["land_by"] is None
    assert sess_no_model["refusal_line"] is None
    assert sess_no_model["profile_window"] is None
    assert sess_no_model["profile_name"] is None

    sess_unknown = oc_ask.context_reading(
        session={"model": "unlisted-model-x", "context_tokens": 450000, "context_window": 500000}
    )
    assert sess_unknown is not None
    assert sess_unknown["state"] == "not_known"
    assert sess_unknown["handoff"] is None
    assert sess_unknown["land_by"] is None
    assert sess_unknown["refusal_line"] is None
    assert sess_unknown["profile_window"] is None
    assert sess_unknown["profile_name"] is None

    # Unknown reading never refuses and explicitly states what was not known
    unknown_out: list[str] = []
    oc_ask.context_guard("cc-unknown-1", None, out=unknown_out.append)
    assert any("not known" in line for line in unknown_out)

    no_model_out: list[str] = []
    oc_ask.context_guard("cc-unknown-nomodel", sess_no_model, out=no_model_out.append)
    assert any("not known" in line and "confirmed model" in line for line in no_model_out)

    sess_unknown_out: list[str] = []
    oc_ask.context_guard("cc-unknown-2", sess_unknown, out=sess_unknown_out.append)
    assert any("not known" in line and "context_profiles.json" in line for line in sess_unknown_out)

    # Report-form readings validate numbers but carry no state: they are not a verdict and never refuse.
    report_warn = oc_ask.context_reading(report={"used": 850, "window": 1000, "handoff": 0.80, "land_by": 0.90})
    assert report_warn == {"used": 850, "window": 1000, "handoff": 0.80, "land_by": 0.90}
    report_warn_out: list[str] = []
    assert oc_ask.context_guard("cc-report-1", report_warn, out=report_warn_out.append) is None
    assert any("not known" in line for line in report_warn_out)

    report_past = oc_ask.context_reading(report={"used": 950, "window": 1000, "handoff": 0.80, "land_by": 0.90})
    report_past_out: list[str] = []
    assert oc_ask.context_guard("cc-report-2", report_past, out=report_past_out.append) is None
    assert any("not known" in line for line in report_past_out)
    forced_report_out: list[str] = []
    assert oc_ask.context_guard("cc-report-2", report_past, force=True, out=forced_report_out.append) is None
    assert any("not known" in line for line in forced_report_out)

    # A real refusal comes from a session row evaluated by the guard with numeric refuse.
    refused_session = oc_ask.context_reading(
        session={
            "engine": "claude",
            "model": "claude-opus-5-5",
            "role": "worker",
            "context_tokens": 660_000,
            "context_window": 1_000_000,
            "context_at": 1797354000.0,
            "context_target": None,
        }
    )
    assert refused_session is not None
    assert refused_session["state"] == "refuse"
    assert refused_session["refusal_line"] == 0.65
    assert refused_session["crossed_line"] == 0.65
    assert refused_session["reason"] == "context_target_crossed"
    with pytest.raises(oc_ask.Refused, match="context_past_land_by") as exc_info:
        oc_ask.context_guard("cc-real-refuse", refused_session)
    refused_message = str(exc_info.value)
    assert "past its refusal line (65%)" in refused_message
    assert "land-by" not in refused_message
    forced_warnings: list[str] = []
    assert oc_ask.context_guard("cc-real-refuse", refused_session, force=True, out=forced_warnings.append) is None
    assert len(forced_warnings) == 1
    assert "65%" in forced_warnings[0] and "refusal line" in forced_warnings[0]
    assert "land-by" not in forced_warnings[0]


def test_g7_reads_only_an_exact_ids_row_never_match_or_fallback() -> None:
    """WO 17 / F15 (D4-23 b): strict exact case-insensitive row['ids'] only; never match regex or fallback:true."""
    # Exact case-insensitive match succeeds
    exact = oc_ask.context_reading(
        session={
            "context_tokens": 620_000,
            "context_window": 1_000_000,
            "context_at": 1797354000.0,
            "model": "CLAUDE-OPUS-5-5",
            "role": "worker",
        }
    )
    assert exact is not None
    assert exact["state"] == "warn"
    assert exact["handoff"] == 0.6
    assert exact["land_by"] == 0.65
    assert exact["window"] == 1_000_000
    assert exact["refusal_line"] == 0.65
    assert exact["profile_window"] is None
    assert exact["profile_name"] == "Claude Opus 5.5"

    # Matches regex `claude-opus-5[-.]5` and fallback `.*`, NOT in row['ids'] -> MUST be not_known
    regex_only = oc_ask.context_reading(
        session={
            "context_tokens": 900_000,
            "context_window": 1_000_000,
            "context_at": 1797354000.0,
            "model": "claude-opus-5-5-custom",
            "role": "worker",
        }
    )
    assert regex_only is not None
    assert regex_only["state"] == "not_known"
    assert regex_only["handoff"] is None
    assert regex_only["land_by"] is None
    assert "ids" in (regex_only["reason"] or "")

    # Effective window takes min(reported window, profile window) for exact ids row
    capped = oc_ask.context_reading(
        session={
            "context_tokens": 610_400,  # 70% of 872,000 (not 70% of 922,000)
            "context_window": 922_000,
            "context_at": 1797354000.0,
            "model": "openai/gpt-6.2-sol",
            "role": "worker",
        }
    )
    assert capped is not None
    assert capped["window"] == 872_000
    assert capped["state"] == "refuse"
    assert capped["land_by"] == 0.7
    assert capped["refusal_line"] == 0.7
    assert capped["crossed_line"] == 0.7
    assert capped["profile_window"] == 872_000
    assert capped["profile_name"] == "GPT-6.2 Sol and Astra"


def test_g7_launch_target_precedence_conductor_both_lines_worker_land_by_other_handoff() -> None:
    """WO 17 / F15 (11-s11:35 D4-23 e): role-aware launch-target precedence over exact profile row."""
    # Conductor: no launch target -> both lines are profile conductor (0.70), so 66% is ok (not worker's 0.65)
    cond_prof = oc_ask.context_reading(
        session={
            "context_tokens": 660_000,
            "context_window": 1_000_000,
            "model": "claude-opus-5-5",
            "role": "conductor",
        }
    )
    assert cond_prof is not None
    assert cond_prof["handoff"] == 0.7
    assert cond_prof["land_by"] == 0.7
    assert cond_prof["refusal_line"] == 0.7
    assert cond_prof["state"] == "ok"

    # Conductor with launch target -> both lines equal launch target
    cond_tgt = oc_ask.context_reading(
        session={
            "context_tokens": 750_000,
            "context_window": 1_000_000,
            "model": "claude-opus-5-5",
            "role": "conductor",
            "context_target": 0.80,
        }
    )
    assert cond_tgt is not None
    assert cond_tgt["handoff"] == 0.80
    assert cond_tgt["land_by"] == 0.80
    assert cond_tgt["refusal_line"] == 0.80
    assert cond_tgt["state"] == "ok"

    # Worker with launch target -> handoff stays profile's (0.60), land_by becomes launch target (0.80)
    worker_tgt = oc_ask.context_reading(
        session={
            "context_tokens": 700_000,
            "context_window": 1_000_000,
            "model": "claude-opus-5-5",
            "role": "worker",
            "context_target": 0.80,
        }
    )
    assert worker_tgt is not None
    assert worker_tgt["handoff"] == 0.6
    assert worker_tgt["land_by"] == 0.80
    assert worker_tgt["refusal_line"] == 0.80
    assert worker_tgt["crossed_line"] == 0.6
    assert worker_tgt["state"] == "warn"

    # Other role (manager) with launch target -> handoff=target, land_by=max(target, profile land_by)
    mgr_lo = oc_ask.context_reading(
        session={
            "context_tokens": 580_000,
            "context_window": 1_000_000,
            "model": "claude-opus-5-5",
            "role": "manager",
            "context_target": 0.55,
        }
    )
    assert mgr_lo is not None
    assert mgr_lo["handoff"] == 0.55
    assert mgr_lo["land_by"] == 0.65
    assert mgr_lo["refusal_line"] == 0.65
    assert mgr_lo["crossed_line"] == 0.55
    assert mgr_lo["state"] == "warn"

    mgr_hi = oc_ask.context_reading(
        session={
            "context_tokens": 720_000,
            "context_window": 1_000_000,
            "model": "claude-opus-5-5",
            "role": "manager",
            "context_target": 0.75,
        }
    )
    assert mgr_hi is not None
    assert mgr_hi["handoff"] == 0.75
    assert mgr_hi["land_by"] == 0.75
    assert mgr_hi["refusal_line"] == 0.75
    assert mgr_hi["state"] == "ok"


def test_ask_g7_refuses_past_land_by_unless_force_context_and_warns_at_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WO 17 / F15: real Room.session G7 enforcement on oc_ask (exact sid and socket targets)."""
    from engine.state import process as state_process

    fake_proc = tmp_path / "proc"
    (fake_proc / "7721").mkdir(parents=True, exist_ok=True)
    (fake_proc / "7721" / "stat").write_text("7721 (claude) S " + "0 " * 18 + "8821\n", encoding="utf-8")
    fake_boot = tmp_path / "boot_id"
    fake_boot.write_text("boot-ask-1\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", fake_proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", fake_boot)

    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_g7_asker", socket="[ap:ASKG70]")
        _seed_session(
            store,
            "cc-g7-full",
            engine="claude",
            role="worker",
            socket="[ap:SOCKG7]",
            model="claude-opus-5-5",
            context_tokens=660_000,
            context_window=1_000_000,
            context_at=1797354000.0,  # 2026-12-15T17:00:00Z
            pid=7721,
            pid_start=8821,
        )
        _seed_session(
            store,
            "cc-g7-warn",
            engine="claude",
            role="worker",
            model="claude-opus-5-5",
            context_tokens=620_000,
            context_window=1_000_000,
            context_at=1797354000.0,
            pid=7721,
            pid_start=8821,
        )
        _seed_session(
            store,
            "cc-g7-ok",
            engine="claude",
            role="worker",
            model="claude-opus-5-5",
            context_tokens=400_000,
            context_window=1_000_000,
            context_at=1797354000.0,
            pid=7721,
            pid_start=8821,
        )
        _seed_session(
            store,
            "agy-g7-neon-worker",
            engine="antigravity",
            role="worker",
            model="antigravity/gemini-4-neon",
            context_tokens=480_000,
            context_window=1_048_576,
            context_at=1797354000.0,
            pid=7721,
            pid_start=8821,
        )
        _seed_session(
            store,
            "agy-g7-neon-conductor",
            engine="antigravity",
            role="conductor",
            model="antigravity/gemini-4-neon",
            context_tokens=475_000,
            context_window=1_048_576,
            context_at=1797354000.0,
            pid=7721,
            pid_start=8821,
        )
        qf = _write_q(tmp_path, "qg7.md", "Context guard test.")
        captures: list[str] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append(parent)
            raise AssertionError("must not capture when G7 refuses")

        # 1. Past its refusal line refuses without --force-context (both direct sid and socket target)
        for target_arg in ("cc-g7-full", "[ap:SOCKG7]"):
            with pytest.raises(oc_ask.Refused) as exc_info:
                oc_ask.ask(
                    oc_ask.build_parser().parse_args([target_arg, "--file", str(qf)]),
                    store=store,
                    env=asker_env,
                    capture=forbid_capture,
                )
            msg = str(exc_info.value)
            assert "context_past_land_by" in msg
            assert "66%" in msg
            assert "660,000 / 1,000,000" in msg
            assert "2026-12-15T17:00:00Z" in msg
            assert "past its refusal line (65%)" in msg
            assert "land-by" not in msg
            assert any("--force-context" in line for line in exc_info.value.after)
        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # 2. --force-context sends anyway and warns once with fill, context_at and refusal line
        forced_lines: list[str] = []
        rc_forced = oc_ask.ask(
            oc_ask.build_parser().parse_args(
                ["cc-g7-full", "--force-context", "--no-record", "--key", "g7-forced", "--file", str(qf)]
            ),
            store=store,
            env=asker_env,
            out=forced_lines.append,
        )
        assert rc_forced == 0
        warn_forced = [line for line in forced_lines if "⚠️" in line]
        assert len(warn_forced) == 1
        assert "66%" in warn_forced[0] and "2026-12-15T17:00:00Z" in warn_forced[0] and "--force-context" in warn_forced[0]
        assert "65%" in warn_forced[0] and "refusal line" in warn_forced[0] and "land-by" not in warn_forced[0]
        assert Room.over(store).message_by_key("ask:ses_g7_asker:g7-forced")["ok"] is True

        # 3. At/past handoff (62%) sends and warns once naming the handoff line
        warn_lines: list[str] = []
        rc_warn = oc_ask.ask(
            oc_ask.build_parser().parse_args(
                ["cc-g7-warn", "--no-record", "--key", "g7-warn", "--file", str(qf)]
            ),
            store=store,
            env=asker_env,
            out=warn_lines.append,
        )
        assert rc_warn == 0
        warns = [line for line in warn_lines if "⚠️" in line]
        assert len(warns) == 1
        assert "62%" in warns[0] and "2026-12-15T17:00:00Z" in warns[0] and "60%" in warns[0]
        assert "handoff line" in warns[0]
        assert Room.over(store).message_by_key("ask:ses_g7_asker:g7-warn")["ok"] is True

        # 4. Below handoff (40%) sends cleanly with zero warnings or not_known messages
        ok_lines: list[str] = []
        rc_ok = oc_ask.ask(
            oc_ask.build_parser().parse_args(
                ["cc-g7-ok", "--no-record", "--key", "g7-ok", "--file", str(qf)]
            ),
            store=store,
            env=asker_env,
            out=ok_lines.append,
        )
        assert rc_ok == 0
        assert not any("⚠️" in line or "not known" in line for line in ok_lines)

        # 5. Neon past its strong-landing line: null refuse warns only and the ask commits.
        neon_worker_lines: list[str] = []
        rc_neon_w = oc_ask.ask(
            oc_ask.build_parser().parse_args(
                ["agy-g7-neon-worker", "--no-record", "--key", "g7-neon-w", "--file", str(qf)]
            ),
            store=store,
            env=asker_env,
            out=neon_worker_lines.append,
        )
        assert rc_neon_w == 0
        neon_w_marks = [line for line in neon_worker_lines if "⚠️" in line]
        assert len(neon_w_marks) == 1
        assert "96%" in neon_w_marks[0] and "480,000 / 500,000" in neon_w_marks[0]
        assert "95%" in neon_w_marks[0] and "strong-landing line" in neon_w_marks[0]
        assert "land-by" not in neon_w_marks[0]
        assert not any("context_past_land_by" in line for line in neon_worker_lines)
        assert Room.over(store).message_by_key("ask:ses_g7_asker:g7-neon-w")["ok"] is True

        neon_cond_lines: list[str] = []
        rc_neon_c = oc_ask.ask(
            oc_ask.build_parser().parse_args(
                ["agy-g7-neon-conductor", "--no-record", "--key", "g7-neon-c", "--file", str(qf)]
            ),
            store=store,
            env=asker_env,
            out=neon_cond_lines.append,
        )
        assert rc_neon_c == 0
        neon_c_marks = [line for line in neon_cond_lines if "⚠️" in line]
        assert len(neon_c_marks) == 1
        assert "475,000 / 500,000" in neon_c_marks[0] and "95%" in neon_c_marks[0]
        assert "strong-landing line" in neon_c_marks[0]
        assert "land-by" not in neon_c_marks[0]
        assert not any("context_past_land_by" in line for line in neon_cond_lines)
        assert Room.over(store).message_by_key("ask:ses_g7_asker:g7-neon-c")["ok"] is True
    finally:
        store.close()


def test_ask_g7_not_known_fill_or_profile_sends_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """WO 17 / F15: when fill or exact profile is not known, oc_ask sends anyway and prints what was not known."""
    import oc_client

    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda _sid, *, n=20, type=None: [])
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_g7_nk_asker")
        _seed_session(store, "ses_g7_no_fill", engine="opencode", model="openai/gpt-6.1-sol")
        _seed_session(
            store,
            "agy-g7-no-profile",
            engine="antigravity",
            role="worker",
            model="claude-opus-5-5-unlisted-regex-only",
            context_tokens=900_000,
            context_window=1_000_000,
            context_at=1797354000.0,
        )
        qf = _write_q(tmp_path, "qnk.md", "Unknown reading send check.")

        lines_fill: list[str] = []
        rc1 = oc_ask.ask(
            oc_ask.build_parser().parse_args(
                ["ses_g7_no_fill", "--no-record", "--key", "nk-fill", "--file", str(qf)]
            ),
            store=store,
            env=asker_env,
            out=lines_fill.append,
        )
        assert rc1 == 0
        assert any("not known" in line and ("no completed assistant message" in line or "live_context" in line) for line in lines_fill)
        assert Room.over(store).message_by_key("ask:ses_g7_nk_asker:nk-fill")["ok"] is True

        lines_prof: list[str] = []
        rc2 = oc_ask.ask(
            oc_ask.build_parser().parse_args(
                ["agy-g7-no-profile", "--no-record", "--key", "nk-prof", "--file", str(qf)]
            ),
            store=store,
            env=asker_env,
            out=lines_prof.append,
        )
        assert rc2 == 0
        assert any("not known" in line and "context_profiles.json" in line for line in lines_prof)
        assert Room.over(store).message_by_key("ask:ses_g7_nk_asker:nk-prof")["ok"] is True
    finally:
        store.close()


def test_ask_wait_observer_reads_message_by_key_only_and_exits_2_on_max(tmp_path: Path) -> None:
    """CQ-1 / Range 2A: observe_answer delegates strictly to Room.message and Room.active_answer_for (single Room chain walker)."""
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_wait_asker")
        ans_env = _seed_session(store, "ses_wait_target")
        mail = Mail(store)
        ask_row, _ = mail.send(kind="ask", body="Status?", key="ask:ses_wait_asker:w1", to="ses_wait_target", env=asker_env)
        root_id = ask_row["id"]

        class RecordingRoom:
            def __init__(self, inner: Room) -> None:
                self._inner = inner
                self.calls: list[tuple[str, Any]] = []

            def message(self, message_id: int | str) -> dict[str, Any]:
                self.calls.append(("message", message_id))
                return self._inner.message(message_id)

            def active_answer_for(self, root: int | str) -> dict[str, Any]:
                self.calls.append(("active_answer_for", root))
                return self._inner.active_answer_for(root)

            def __getattr__(self, name: str) -> Any:
                raise AssertionError(f"unexpected Room method called by observe_answer: {name}")

        # 1. No answer yet -> exits 2 when --max elapses
        rec = RecordingRoom(Room.over(store))
        now = [0.0]
        rc, got = oc_ask.observe_answer(
            rec,  # type: ignore[arg-type]
            root_id,
            1.0,
            clock=lambda: now[0],
            sleep=lambda dt: now.__setitem__(0, now[0] + dt),
            out=lambda _s: None,
        )
        assert rc == 2
        assert got is None
        assert ("message", root_id) in rec.calls
        assert ("active_answer_for", root_id) in rec.calls
        assert all(name in ("message", "active_answer_for") for name, _ in rec.calls)

        # 2. First answer lands, then a superseding revision lands -> Room.active_answer_for follows supersedes chain and returns 0
        ans1, _ = mail.send(kind="answer", reply_to=root_id, body="Initial answer", env=ans_env)
        ans2, _ = mail.send(
            kind="steer",
            body="Revised answer",
            key=f"answer:{root_id}:rev2",
            to="ses_wait_asker",
            supersedes=ans1["id"],
            env=ans_env,
        )
        rec2 = RecordingRoom(Room.over(store))
        printed: list[str] = []
        rc2, got2 = oc_ask.observe_answer(rec2, root_id, 5.0, out=printed.append)  # type: ignore[arg-type]
        assert rc2 == 0
        assert got2 is not None and got2["id"] == ans2["id"]
        assert printed == ["Revised answer"]
        assert ("active_answer_for", root_id) in rec2.calls

        # 3. Root ask marked returned -> observer exits 4
        ask_ret, _ = mail.send(kind="ask", body="Drop me", key="ask:ses_wait_asker:w2", to="ses_wait_target", env=asker_env)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'dropped' WHERE id = ?", (ask_ret["id"],))
        rc3, got3 = oc_ask.observe_answer(Room.over(store), ask_ret["id"], 5.0, out=lambda _s: None)
        assert rc3 == 4
        assert got3 is None
    finally:
        store.close()


def test_ask_wait_exit_2_prints_the_wait_on_reattach_line(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_reattach_asker")
        _seed_session(store, "ses_reattach_target")
        qf = _write_q(tmp_path, "qr.md", "Still working?")
        lines: list[str] = []
        now = [0.0]

        args = oc_ask.build_parser().parse_args(
            ["ses_reattach_target", "--file", str(qf), "--no-record", "--key", "re1", "--wait", "--max", "0.5"]
        )
        rc = oc_ask.ask(
            args,
            store=store,
            env=asker_env,
            clock=lambda: now[0],
            sleep=lambda dt: now.__setitem__(0, now[0] + dt),
            out=lines.append,
        )
        assert rc == 2
        mid = Room.over(store).message_by_key("ask:ses_reattach_asker:re1")["data"]["id"]
        assert any(f"oc.sh ask --wait-on M-{mid}" in line for line in lines)
    finally:
        store.close()


def test_wait_on_reattaches_without_sending_writing_mail_or_a_record(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_wo_asker")
        ans_env = _seed_session(store, "ses_wo_target")
        mail = Mail(store)
        ask_row, _ = mail.send(kind="ask", body="Check?", key="ask:ses_wo_asker:wo1", to="ses_wo_target", env=asker_env)
        before_count = store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"]
        captures: list[str] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append(parent)
            raise AssertionError("wait-on must never capture a Workflowy record")

        # Timeout case writes nothing and captures nothing (even with empty env!)
        now = [0.0]
        args_wait = oc_ask.build_parser().parse_args(["--wait-on", f"M-{ask_row['id']}", "--max", "0.2"])
        rc_wait = oc_ask.ask(
            args_wait,
            store=store,
            env={},
            capture=forbid_capture,
            clock=lambda: now[0],
            sleep=lambda dt: now.__setitem__(0, now[0] + dt),
            out=lambda _s: None,
        )
        assert rc_wait == 2
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == before_count
        assert captures == []

        # Answer lands -> --wait-on returns 0 and prints it, still zero new writes/captures
        mail.send(kind="answer", reply_to=ask_row["id"], body="All green.", env=ans_env)
        after_ans_count = store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"]
        lines: list[str] = []
        rc_done = oc_ask.ask(
            args_wait,
            store=store,
            env={},
            capture=forbid_capture,
            out=lines.append,
        )
        assert rc_done == 0
        assert lines == ["All green."]
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == after_ans_count
        assert captures == []
    finally:
        store.close()


def test_wait_on_refuses_no_message_and_not_an_ask(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        caller_env = _seed_session(store, "ses_wo_err")
        steer_row, _ = Mail(store).send(
            kind="steer",
            body="Not an ask",
            key="steer:ses_wo_err:s1",
            to="role:inbox",
            env=caller_env,
        )

        with pytest.raises(oc_ask.Refused, match="no_message"):
            oc_ask.ask(oc_ask.build_parser().parse_args(["--wait-on", "M-999999"]), store=store, env={})

        with pytest.raises(oc_ask.Refused, match="not_an_ask"):
            oc_ask.ask(oc_ask.build_parser().parse_args(["--wait-on", f"M-{steer_row['id']}"]), store=store, env={})
    finally:
        store.close()


def test_cut_flags_rejected() -> None:
    ap = oc_ask.build_parser()
    for argv in (
        ["cc-1", "--when", "idle"],
        ["cc-1", "--when-idle", "300"],
        ["--wait-on", "M-1", "--check-answer"],
        ["cc-1", "--check-model", "claude-haiku-5-5:high"],
        ["--wait-on", "M-1", "--check-model", "claude-haiku-5-5:high"],
    ):
        with pytest.raises(SystemExit) as exc:
            ap.parse_args(argv)
        assert exc.value.code == 2

    # Dan's seven cuts [ap:CDRNX9]: CHECK_MODEL / --check-answer / --check-model removed from oc_ask.py
    assert not hasattr(oc_ask, "CHECK_MODEL")
    src = Path(oc_ask.__file__).read_text(encoding="utf-8")
    for token in ("CHECK_MODEL", "--check-answer", "--check-model", "check_answer", "check_model"):
        assert token not in src


def test_answer_refused_when_non_session_sender(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        answerer_env = _seed_session(store, "ses_ans_auth")
        asker_env = _seed_session(store, "ses_ans_orig")
        mail = Mail(store)

        # Non-session sender (attested listed job) -> no_reply_address
        real_cfg = (Path(__file__).resolve().parent.parent / "config" / "field_ownership.toml").read_text(encoding="utf-8")
        fillers_prefix = real_cfg.split("[[non_session_actors]]", 1)[0].rstrip()
        cfg = tmp_path / "field_ownership.toml"
        cfg.write_text(
            f"{fillers_prefix}\n\n"
            "[[non_session_actors]]\n"
            'id = "job:oc-tripwire"\n'
            'kind = "job"\n'
            'unit = "oc-tripwire.service"\n'
            'acts = ["own_failure", "notice"]\n',
            encoding="utf-8",
        )
        cg = tmp_path / "cgroup"
        cg.write_text("0::/system.slice/oc-tripwire.service\n", encoding="utf-8")
        ns = tmp_path / "ns_cgroup"
        ns.symlink_to(identity.INIT_CGROUP_NS)
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
        monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
        monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)

        job_ask, _ = mail.send(
            kind="ask",
            body="Alert ask?",
            key="k-job-ask-ans",
            to="role:primary",
            attested_actor=True,
            act="notice",
            env={},
        )
        with pytest.raises(StateRefused) as err_job:
            mail.send(kind="answer", reply_to=job_ask["id"], body="Reply", env=answerer_env)
        assert err_job.value.code == "no_reply_address"

        # Null sender -> no_reply_address
        with store.write("state") as tx:
            cur = tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                ) VALUES ('k-null-ask-ans', 'ask', NULL, 'role:inbox', 'Old ask', 'now', 'queue', 900.0, 'waiting', 0)"""
            )
            null_id = int(cur.lastrowid)
        with pytest.raises(StateRefused) as err_null:
            mail.send(kind="answer", reply_to=null_id, body="Reply", env=answerer_env)
        assert err_null.value.code == "no_reply_address"

        # Session sender -> succeeds
        sess_ask, _ = mail.send(
            kind="ask",
            body="Session ask?",
            key="k-sess-ask-ans",
            to="ses_ans_auth",
            env=asker_env,
        )
        ans, created = mail.send(kind="answer", reply_to=sess_ask["id"], body="Session reply", env=answerer_env)
        assert created is True
        assert ans["to"] == "ses_ans_orig"
        assert ans["key"] == f"answer:{sess_ask['id']}"
    finally:
        store.close()


def test_observe_answer_prints_recorded_returned_why_or_not_recorded(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_ret_asker")
        _seed_session(store, "ses_ret_target")
        mail = Mail(store)

        ask_with_why, _ = mail.send(
            kind="ask",
            body="Question with reason",
            key="ask:ses_ret_asker:with-why",
            to="ses_ret_target",
            env=asker_env,
        )
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'returned', returned_why = 'dropped' WHERE id = ?",
                (ask_with_why["id"],),
            )
        lines_with: list[str] = []
        rc_with, got_with = oc_ask.observe_answer(
            Room.over(store), ask_with_why["id"], 5.0, out=lines_with.append
        )
        assert rc_with == 4
        assert got_with is None
        joined_with = "\n".join(lines_with)
        assert "dropped" in joined_with
        assert "undelivered" not in joined_with
        assert "not recorded" not in joined_with

        ask_no_why, _ = mail.send(
            kind="ask",
            body="Question without reason",
            key="ask:ses_ret_asker:no-why",
            to="ses_ret_target",
            env=asker_env,
        )
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'returned', returned_why = NULL WHERE id = ?",
                (ask_no_why["id"],),
            )
        lines_none: list[str] = []
        rc_none, got_none = oc_ask.observe_answer(
            Room.over(store), ask_no_why["id"], 5.0, out=lines_none.append
        )
        assert rc_none == 4
        assert got_none is None
        joined_none = "\n".join(lines_none)
        assert "returned_why: not recorded" in joined_none
        assert "undelivered" not in joined_none
    finally:
        store.close()


def test_observe_answer_surfaces_non_not_found_room_errors_without_stale_answer(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_err_asker")
        ans_env = _seed_session(store, "ses_err_target")
        mail = Mail(store)
        ask_row, _ = mail.send(kind="ask", body="Status?", key="ask:ses_err_asker:e1", to="ses_err_target", env=asker_env)
        root_id = ask_row["id"]
        real_room = Room.over(store)

        # 1. Non-not_found error from Room.active_answer_for surfaces immediately (exit 4, not timeout exit 2)
        class ErrorAnswerRoom:
            def __init__(self, msg: str) -> None:
                self._msg = msg

            def message(self, message_id: int | str) -> dict[str, Any]:
                return real_room.message(message_id)

            def active_answer_for(self, root: int | str) -> dict[str, Any]:
                return {"ok": False, "code": "unknown_coverage", "message": self._msg}

        lines_key: list[str] = []
        rc_key, got_key = oc_ask.observe_answer(
            ErrorAnswerRoom("stale schema floor"),  # type: ignore[arg-type]
            root_id,
            10.0,
            out=lines_key.append,
        )
        assert rc_key == 4
        assert got_key is None
        assert any("unknown_coverage" in line and "stale schema floor" in line for line in lines_key)

        # 2. Even after an answer + revision exist, Room.active_answer_for error surfaces immediately (NEVER stale answer exit 0)
        ans1, _ = mail.send(kind="answer", reply_to=root_id, body="STALE SUPERSEDED ANSWER", env=ans_env)
        mail.send(
            kind="steer",
            body="FINAL REVISED ANSWER",
            key=f"answer:{root_id}:rev2",
            to="ses_err_asker",
            supersedes=ans1["id"],
            env=ans_env,
        )

        lines_sup: list[str] = []
        rc_sup, got_sup = oc_ask.observe_answer(
            ErrorAnswerRoom("sqlite read failed"),  # type: ignore[arg-type]
            root_id,
            10.0,
            out=lines_sup.append,
        )
        assert rc_sup == 4
        assert got_sup is None
        joined_sup = "\n".join(lines_sup)
        assert "unknown_coverage" in joined_sup
        assert "sqlite read failed" in joined_sup
        assert "STALE SUPERSEDED ANSWER" not in joined_sup
    finally:
        store.close()


def test_ask_keyed_retry_surfaces_non_not_found_room_error_without_capture_or_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_kerr_asker", socket="[ap:ASKKE1]")
        _seed_session(store, "cc-kerr-target", engine="claude")
        qf = _write_q(tmp_path, "qke.md", "Keyed retry Room error check.")
        captures: list[tuple[str, str]] = []

        def forbid_capture(parent: str, title: str, body: str) -> str:
            captures.append((parent, title))
            raise AssertionError("must not capture when Room.message_by_key fails")

        monkeypatch.setattr(
            Room,
            "message_by_key",
            lambda _self, _key, **_kw: {"ok": False, "code": "unknown_coverage", "message": "db floor mismatch"},
        )

        args = oc_ask.build_parser().parse_args(
            ["cc-kerr-target", "--file", str(qf), "--key", "retry-err"]
        )
        with pytest.raises(oc_ask.Refused) as exc_info:
            oc_ask.ask(args, store=store, env=asker_env, capture=forbid_capture)
        assert "unknown_coverage" in str(exc_info.value)
        assert "db floor mismatch" in str(exc_info.value)
        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_ask_explicit_empty_arguments_refused_before_opening_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import argparse

    qf = _write_q(tmp_path, "qemp.md", "Empty arg guard.")

    def forbid_open(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("must not open Store on explicit empty argument")

    monkeypatch.setattr(oc_ask.Store, "open", staticmethod(forbid_open))
    monkeypatch.setattr(oc_ask.Store, "reader", staticmethod(forbid_open))

    def forbid_capture(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("must not capture on explicit empty argument")

    ap = oc_ask.build_parser()
    cases = [
        (["--wait-on", ""], "--wait-on"),
        (["--wait-on", "   "], "--wait-on"),
        (["cc-target-1", "--wait-on", "", "--file", str(qf)], "--wait-on"),
        (["", "--manager", "inbox", "--file", str(qf)], "target"),
        (["", "--file", str(qf)], "target"),
        (["cc-target-1", "--file", ""], "--file"),
        (["cc-target-1", "--key", "", "--file", str(qf)], "--key"),
        (["cc-target-1", "--socket", "", "--no-record", "--file", str(qf)], "--socket"),
    ]
    for argv, expected_name in cases:
        with pytest.raises(oc_ask.Refused) as exc_info:
            oc_ask.ask(ap.parse_args(argv), store=None, env={}, capture=forbid_capture)
        msg = str(exc_info.value)
        assert "invalid_argument" in msg
        assert expected_name in msg

    # Direct Namespace with manager="" also refuses rather than falling through via truthiness
    ns_empty_mgr = argparse.Namespace(
        target="cc-target-1",
        manager="",
        file=str(qf),
        key=None,
        queue=False,
        wait=False,
        max=540.0,
        wait_on=None,
        force_context=False,
        no_record=True,
        socket=None,
    )
    with pytest.raises(oc_ask.Refused, match="invalid_argument.*--manager"):
        oc_ask.ask(ns_empty_mgr, store=None, env={}, capture=forbid_capture)

    # CLI main() exits non-zero (4) on --wait-on "" even when target + valid file are given
    capsys.readouterr()
    rc = oc_ask.main(["cc-target-1", "--wait-on", "", "--file", str(qf)])
    err = capsys.readouterr().err
    assert rc == 4
    assert "invalid_argument" in err
    assert "--wait-on" in err


def test_observe_answer_reports_dropped_or_null_answer_body_honestly(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_body_asker")
        ans_env = _seed_session(store, "ses_body_target")
        mail = Mail(store)

        ask1, _ = mail.send(kind="ask", body="Q1?", key="ask:ses_body_asker:b1", to="ses_body_target", env=asker_env)
        ans1, _ = mail.send(kind="answer", reply_to=ask1["id"], body="Temp", env=ans_env)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET body = NULL, body_dropped_at = 2000.0 WHERE id = ?", (ans1["id"],))
        lines1: list[str] = []
        rc1, got1 = oc_ask.observe_answer(Room.over(store), ask1["id"], 1.0, out=lines1.append)
        assert rc1 == 4
        assert got1 is None
        assert any("body_dropped" in line for line in lines1)

        ask2, _ = mail.send(kind="ask", body="Q2?", key="ask:ses_body_asker:b2", to="ses_body_target", env=asker_env)
        ans2, _ = mail.send(kind="answer", reply_to=ask2["id"], body="Temp2", env=ans_env)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET body = NULL, body_dropped_at = NULL WHERE id = ?", (ans2["id"],))
        lines2: list[str] = []
        rc2, got2 = oc_ask.observe_answer(Room.over(store), ask2["id"], 1.0, out=lines2.append)
        assert rc2 == 4
        assert got2 is None
        assert any("not recorded" in line for line in lines2)
    finally:
        store.close()


def test_ask_passes_wake_none_so_f6_x14_schedules_inbox_and_desk(tmp_path: Path) -> None:
    """WO 13 / F11: oc_ask passes wake=None so F6 X14 schedules role:inbox/role:desk on 5m ticks and others get 'now'."""
    src = Path(oc_ask.__file__).read_text(encoding="utf-8")
    assert 'wake="now"' not in src
    assert "wake='now'" not in src

    store = _open_store(tmp_path)
    try:
        asker_env = _seed_session(store, "ses_x14_asker")
        _seed_session(store, "cc-x14-target", engine="claude")
        _seed_program(store, "[ap:PRGX14]")
        qf = _write_q(tmp_path, "qx14.md", "Scheduled wake check.")

        for key, cli in (
            ("x14-inb", ["--manager", "inbox", "--file", str(qf), "--no-record", "--key", "x14-inb"]),
            ("x14-dsk", ["--manager", "desk", "--file", str(qf), "--no-record", "--key", "x14-dsk"]),
        ):
            before = time.time()
            rc = oc_ask.ask(oc_ask.build_parser().parse_args(cli), store=store, env=asker_env, out=lambda _s: None)
            after = time.time()
            assert rc == 0
            row = Room.over(store).message_by_key(f"ask:ses_x14_asker:{key}")["data"]
            assert row["wake"].startswith("at:"), row
            tick = int(row["wake"][3:])
            assert tick % 300 == 0
            lo = (int(math.floor(before)) // 300 + 1) * 300
            hi = (int(math.floor(after)) // 300 + 1) * 300
            assert lo <= tick <= hi

        for key, cli in (
            ("x14-pri", ["--manager", "primary", "--file", str(qf), "--no-record", "--key", "x14-pri"]),
            ("x14-prg", ["[ap:PRGX14]", "--file", str(qf), "--no-record", "--key", "x14-prg"]),
            ("x14-sid", ["cc-x14-target", "--file", str(qf), "--no-record", "--key", "x14-sid"]),
        ):
            rc = oc_ask.ask(oc_ask.build_parser().parse_args(cli), store=store, env=asker_env, out=lambda _s: None)
            assert rc == 0
            row = Room.over(store).message_by_key(f"ask:ses_x14_asker:{key}")["data"]
            assert row["wake"] == "now", row
    finally:
        store.close()
