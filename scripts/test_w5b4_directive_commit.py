"""W5-B.4: real SQLite proofs for the one atomic allocator directive command.

Only caller identity and external routing observations are fixtures. Policy, Mail, transaction
rollback, CLI parsing and read-only Store admission run through the production implementations.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import inspect
import io
import json
import re
import threading
import textwrap

import pytest

import oc_room
from engine.alloc import Allocator, ConflictError, UNSET, read_policy
from engine.alloc import render as alloc_render
from engine.alloc import store as alloc_store
from engine.msg import InvalidEnvelope, Mail
from engine.room import Room
from engine.store import Store

P = "[ap:TE5SN4]"
NOW = 1797000000.0
TABLES = ("alloc_program_policy", "alloc_directives", "alloc_directive_seats",
          "alloc_actuations", "msg_messages", "engine_events")


def fingerprint(store):
    return {name: sorted((tuple(row) for row in store.read(f"SELECT * FROM {name}")), key=repr)
            for name in TABLES}


def disk_fingerprint(path):
    return {suffix: hashlib.sha256(candidate.read_bytes()).hexdigest()
            for suffix in ("", "-wal") if (candidate := path.with_name(path.name + suffix)).exists()}


def rows(store, table):
    return [dict(row) for row in store.read(f"SELECT * FROM {table}")]


def parsed(*flags, action="directive"):
    argv = (["allocator", "directive", "commit", P, "--verb", "run"] if action == "directive"
            else ["allocator", "set", P])
    return oc_room.parser().parse_args([*argv, *flags, "--json"])


def commit(store, *flags):
    return oc_room.dispatch(Room.over(store), parsed(*flags))["data"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    import conductor_fence

    for name in ("OPENCODE_SESSION_ID", "CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(conductor_fence, "require_conductor_hold", lambda *a, **k: None)
    monkeypatch.setattr(oc_room, "_conductor_session", lambda room: None)
    path = tmp_path / "engine.sqlite3"
    with Store.open(path, create=True) as store:
        writer = Allocator(store)
        Mail.ensure(store)
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=1,text_value='live',updated_at=? "
                       "WHERE key='cutover_state'", (NOW,))
        for version in range(3):
            writer.set_policy(P, closed_families=["claude"], lines_cap=7, line_summary="Existing summary",
                              source="seed", updated_by="fixture", now=NOW + version)
        assert read_policy(store, P)["version"] == 3
        yield path, store, writer


def test_a1_policy_first_delta_preserves_existing_closure_and_renders_inside_tx(world, monkeypatch):
    _, store, _ = world
    trace, rendered, sent = [], [], []
    original_compose, original_send = alloc_render.compose_steer, Mail.send

    def compose(record, seats=()):
        assert store.db.in_transaction
        assert read_policy(store, P)["closed_families"] == ["chatgpt", "claude"]
        assert record.closed_families == ("chatgpt", "claude")
        rendered.append(record)
        return original_compose(record, seats=seats)

    def send(mail, **kwargs):
        assert kwargs["tx"] is not None
        assert store.db.in_transaction
        assert rows(store, "alloc_directives")[0]["rendered_text"] == kwargs["body"]
        sent.append(kwargs)
        return original_send(mail, **kwargs)

    monkeypatch.setattr(alloc_render, "compose_steer", compose)
    monkeypatch.setattr(Mail, "send", send)
    store.db.set_trace_callback(trace.append)
    result = commit(store, "--close", "chatgpt", "--seat", "implementer=sol61-xhigh")
    store.db.set_trace_callback(None)
    assert result["policy"]["closed_families"] == ["chatgpt", "claude"]
    assert result["policy"]["lines_cap"] == 7 and result["policy"]["version"] == 4
    directive = result["directive"]
    assert directive["has_closed_families"] == 1
    assert json.loads(directive["closed_families_json"]) == ["chatgpt", "claude"]
    assert directive["has_lines"] == 0 and directive["has_seats"] == 1
    assert "closed families: chatgpt, claude" in directive["rendered_text"]
    assert len(rendered) == len(sent) == 1
    mutations = [sql.strip() for sql in trace if re.match(r"\s*(UPDATE|INSERT|DELETE)\b", sql, re.I)]
    assert mutations[0].startswith("UPDATE alloc_program_policy"), mutations
    assert sum(sql == "BEGIN IMMEDIATE" for sql in trace) == 1
    assert len(rows(store, "alloc_directive_seats")) == 1
    assert len(rows(store, "alloc_actuations")) == len(rows(store, "msg_messages")) == 1
    assert result["actuation"]["application_state"] == "policy_committed"


def test_c15_two_concurrent_cli_deltas_cannot_clobber_each_other(world, monkeypatch):
    path, store, _ = world
    barrier = threading.Barrier(2)
    monkeypatch.setattr(oc_room, "_conductor_session", lambda room: (barrier.wait(timeout=10), None)[1])
    with Store.open(path) as other:
        Allocator(other)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(commit, connection, "--close", family)
                       for connection, family in ((store, "chatgpt"), (other, "grok"))]
            results = [future.result(timeout=20) for future in futures]
    assert read_policy(store, P)["closed_families"] == ["chatgpt", "claude", "grok"]
    assert sorted(result["policy"]["version"] for result in results) == [4, 5]
    latest = next(row for row in rows(store, "alloc_directives") if row["disposition"] == "effective")
    assert json.loads(latest["closed_families_json"]) == ["chatgpt", "claude", "grok"]
    assert len(rows(store, "msg_messages")) == 2


def test_c16_identical_retry_is_stable_after_an_intervening_policy_edit(world):
    _, store, writer = world
    first = commit(store, "--close", "chatgpt")
    writer.set_policy(P, line_summary="Intervening policy change", source="manager", updated_by="fixture")
    before = fingerprint(store)
    second = commit(store, "--close", "chatgpt")
    assert fingerprint(store) == before
    assert first["directive"] == second["directive"]
    assert first["actuation"] == second["actuation"]
    assert second["policy"]["line_summary"] == "Intervening policy change"
    assert len(rows(store, "msg_messages")) == 1
    ident = first["directive"]["directive_id"]
    assert re.fullmatch(r"dir:TE5SN4:[0-9a-f]{12}", ident)
    assert first["actuation"]["actuation_id"] == f"act:{ident}"
    assert rows(store, "msg_messages")[0]["key"] == f"alloc-dir:{ident}"


@pytest.mark.parametrize("change", [
    ("--close", "grok"), ("--open", "claude"), ("--seat", "implementer=sol61-xhigh"),
    ("--extra-seat", "quick-a"), ("--lines-cap", "2"), ("--summary", "A different summary"),
    ("--audit-level", "thorough"), ("--wait-until", "1797033600"),
    ("--wait-reason", "Reset time"), ("--wait-account", "claude:main"), ("--why", "A different reason"),
    ("--verb", "pause"), ("--expect-version", "4"),
    ("--look-id", "another-look"), ("--slot", "3"),
])
def test_c16_reused_directive_id_with_any_changed_policy_flag_conflicts(world, change):
    _, store, _ = world
    commit(store, "--directive-id", "fixed-directive")
    before = fingerprint(store)
    with pytest.raises(ConflictError, match="idempotency_key_conflict"):
        commit(store, "--directive-id", "fixed-directive", *change)
    assert fingerprint(store) == before


def test_c16_changed_message_file_under_the_same_id_conflicts(world, tmp_path):
    _, store, _ = world
    body = tmp_path / "message.txt"
    body.write_text("Same summary\nFirst body", encoding="utf-8")
    commit(store, "--directive-id", "fixed-message", "--message-file", str(body))
    before = fingerprint(store)
    body.write_text("Same summary\nDifferent body", encoding="utf-8")
    with pytest.raises(ConflictError, match="idempotency_key_conflict"):
        commit(store, "--directive-id", "fixed-message", "--message-file", str(body))
    assert fingerprint(store) == before


@contextmanager
def dry_run_traps(monkeypatch, path):
    """Trace the real strict reader, rejecting writer construction before SQLite could mask a mistake."""
    opened, calls, trace = [], [], []
    original_preview, original_admitted, original_live = (
        alloc_store.preview_policy, alloc_store._require_admitted, Mail.require_live)

    def forbidden(*args, **kwargs):
        pytest.fail("A dry run reached a writable opener, Allocator constructor or schema ensure")

    def open_reader(cls):
        store = Store.reader(path)
        store.db.set_trace_callback(trace.append)
        opened.append(store)
        calls.append("reader")
        return Room.over(store)

    def preview(store, *args, **kwargs):
        assert store.read_only
        calls.append("preview")
        return original_preview(store, *args, **kwargs)

    def admitted(store):
        assert store.read_only
        calls.append("admitted")
        return original_admitted(store)

    def require_live(mail):
        assert mail.store.read_only
        calls.append("mail")
        return original_live(mail)

    import engine.alloc as alloc
    monkeypatch.setattr(Room, "open", classmethod(open_reader))
    monkeypatch.setattr(Room, "open_commands", classmethod(forbidden))
    monkeypatch.setattr(Store, "open", classmethod(forbidden))
    monkeypatch.setattr(oc_room, "_alloc_store", forbidden)
    monkeypatch.setattr(Allocator, "__init__", forbidden)
    monkeypatch.setattr(alloc_store, "ensure", forbidden)
    monkeypatch.setattr(alloc, "preview_policy", preview)
    monkeypatch.setattr(alloc_store, "_require_admitted", admitted)
    monkeypatch.setattr(Mail, "require_live", require_live)
    monkeypatch.setattr(oc_room, "_preflight_conductor", lambda programs: calls.append("preflight"))
    yield calls, trace, opened


@pytest.mark.parametrize("action", ["directive", "set"])
@pytest.mark.parametrize("version,expected_exit", [(3, 0), (1, 1)])
def test_a2_both_dry_runs_use_a_strict_reader_with_zero_writes_or_ddl(
        world, monkeypatch, capsys, action, version, expected_exit):
    path, store, _ = world
    args = parsed("--dry-run", "--close", "chatgpt", "--expect-version", str(version), action=action)
    assert oc_room._allocator_write(args) is False
    before, disk_before = fingerprint(store), disk_fingerprint(path)
    with dry_run_traps(monkeypatch, path) as (calls, trace, opened):
        argv = (["allocator", "directive", "commit", P, "--verb", "run"] if action == "directive"
                else ["allocator", "set", P])
        code = oc_room.main([*argv, "--dry-run", "--close", "chatgpt",
                             "--expect-version", str(version), "--json"])
    assert code == expected_exit
    result = json.loads(capsys.readouterr().out)
    assert "preview" in calls and len(opened) == 1
    if action == "directive":
        assert calls.index("preflight") < calls.index("reader")
        assert "admitted" in calls
        if not expected_exit:
            assert "mail" in calls
    if not expected_exit:
        data = result["data"]
        assert data["dry_run"] is True
        assert data["before"]["version"] == 3
        assert data["policy"]["version"] == 4
        assert data["policy"]["closed_families"] == ["chatgpt", "claude"]
        assert data["policy"]["lines_cap"] == 7
        if action == "directive":
            assert "closed families: chatgpt, claude" in data["message_body"]
    else:
        assert result["error"]["code"] == "conflict"
    assert not any(re.match(r"\s*(CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|REPLACE)\b", sql, re.I)
                   for sql in trace), trace
    assert fingerprint(store) == before
    assert disk_fingerprint(path) == disk_before


@pytest.mark.parametrize("dry_run", [False, True])
def test_a2_mail_not_live_exits_75_with_all_five_tables_unchanged(world, monkeypatch, capsys, dry_run):
    path, store, _ = world
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=0,text_value='pre_cutover' WHERE key='cutover_state'")
    before = fingerprint(store)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: Room.over(Store.reader(path))))
    monkeypatch.setattr(Room, "open_commands", classmethod(lambda cls: Room.over(Store.open(path))))
    argv = ["allocator", "directive", "commit", P, "--verb", "run", "--close", "chatgpt",
            "--seat", "implementer=sol61-xhigh", "--json"]
    assert oc_room.main([*argv, *(["--dry-run"] if dry_run else [])]) == 75
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False and answer["error"]["code"] == "mail_not_live"
    assert fingerprint(store) == before


def test_a2_unadmitted_dry_run_refuses_without_writer_construction(world, monkeypatch):
    path, store, _ = world
    with store.write("alloc") as tx:
        tx.execute("UPDATE alloc_look_state SET imported_w6_at=NULL WHERE scope='*'")
    before = fingerprint(store)
    with dry_run_traps(monkeypatch, path):
        assert oc_room.main(["allocator", "directive", "commit", P, "--verb", "run", "--dry-run"]) == 5
    assert fingerprint(store) == before


def test_a3_omitted_inputs_reach_the_writer_as_unset_and_body_none(world, monkeypatch):
    _, store, _ = world
    seen = []
    original = Allocator.commit_directive_and_notify

    def invoke(writer, **kwargs):
        seen.append(kwargs)
        return original(writer, **kwargs)

    monkeypatch.setattr(Allocator, "commit_directive_and_notify", invoke)
    commit(store)
    kwargs = seen[0]
    assert kwargs["lines_cap"] is kwargs["expected_policy_version"] is UNSET
    assert kwargs["line_summary"] is UNSET and kwargs["message_body"] is None
    assert kwargs["directive"].has_closed_families == 0
    assert kwargs["directive"].closed_families == ()
    assert read_policy(store, P)["lines_cap"] == 7
    assert read_policy(store, P)["line_summary"] == "Existing summary"


def test_a3_lines_why_summary_wait_extra_seats_and_explicit_ids_are_preserved(world, tmp_path):
    _, store, _ = world
    why, summary = tmp_path / "why.txt", tmp_path / "summary.txt"
    why.write_text("Use the renewed subscription.", encoding="utf-8")
    summary.write_text("A deliberate line summary", encoding="utf-8")
    result = commit(
        store, "--verb", "pause", "--lines-cap", "2", "--why-file", str(why), "--summary-file", str(summary),
        "--audit-level", "light", "--wait-until", "2026-12-12T00:00:00Z",
        "--wait-reason", "Reset time", "--wait-account", "claude:main",
        "--seat", "implementer=sol61-xhigh", "--seat", "implementer=quick-a",
        "--extra-seat", "quick-z", "--extra-seat", "quick-b", "--expect-version", "3",
        "--directive-id", "chosen-directive", "--actuation-id", "chosen-actuation",
        "--look-id", "chosen-look", "--slot", "4")
    directive, policy, actuation = result["directive"], result["policy"], result["actuation"]
    assert directive["directive_id"] == "chosen-directive"
    assert directive["look_id"] == actuation["look_id"] == "chosen-look"
    assert actuation["actuation_id"] == "chosen-actuation" and actuation["slot"] == 4
    assert directive["why"] == why.read_text(encoding="utf-8")
    assert directive["has_lines"] == 1 and directive["lines"] == policy["lines_cap"] == 2
    assert policy["state"] == "paused" and policy["version"] == 4
    assert policy["line_summary"] == summary.read_text(encoding="utf-8")
    assert directive["has_audit_level"] == 1 and directive["audit_level"] == "light"
    assert directive["has_wait"] == 1 and directive["wait_until"] == pytest.approx(1797033600.0)
    assert directive["wait_reason"] == "Reset time" and directive["wait_account"] == "claude:main"
    assert [(row["role_or_ladder"], row["rank_order"], row["agent"])
            for row in store.read("SELECT * FROM alloc_directive_seats ORDER BY role_or_ladder,rank_order")] == [
        ("extra_seat", 0, "quick-b"), ("extra_seat", 1, "quick-z"),
        ("implementer", 0, "sol61-xhigh"), ("implementer", 1, "quick-a")]
    assert policy["extra_seats"] == ["quick-b", "quick-z"]
    assert policy["role_seats"] == {"implementer": "sol61-xhigh"}
    assert "lines: 2" in directive["rendered_text"]
    assert rows(store, "msg_messages")[0]["key"] == "alloc-dir:chosen-directive"


@pytest.mark.parametrize("verb,state", [("run", "active"), ("pause", "paused"),
                                        ("halt", "halted"), ("stop", "halted")])
def test_a3_all_four_verbs_map_to_the_contract_policy_state(world, verb, state):
    _, store, _ = world
    assert commit(store, "--verb", verb)["policy"]["state"] == state


def test_a3_message_file_stdin_summary_fallback_and_open_delta(world, monkeypatch):
    _, store, _ = world
    body = "\n\n" + "A" * 300 + "\nKeep the exact message body.\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(body))
    result = commit(store, "--message-file", "-", "--open", "claude")
    assert result["directive"]["rendered_text"] == body
    assert rows(store, "msg_messages")[0]["body"] == body
    assert result["policy"]["line_summary"] == "A" * 240
    assert result["policy"]["closed_families"] == []
    assert result["directive"]["has_closed_families"] == 1
    assert json.loads(result["directive"]["closed_families_json"]) == []


def test_a3_explicit_empty_message_reaches_mail_and_rolls_back_every_table(world, tmp_path, monkeypatch):
    _, store, _ = world
    commit(store, "--lines-cap", "1")
    body = tmp_path / "empty.txt"
    body.write_text("", encoding="utf-8")
    before, sent = fingerprint(store), []
    original = Mail.send

    def send(mail, **kwargs):
        sent.append(kwargs["body"])
        assert read_policy(store, P)["lines_cap"] == 2
        assert len(rows(store, "alloc_directives")) == 2
        return original(mail, **kwargs)

    monkeypatch.setattr(Mail, "send", send)
    with pytest.raises(InvalidEnvelope):
        commit(store, "--message-file", str(body), "--lines-cap", "2", "--seat", "implementer=quick-a")
    assert sent == [""]
    assert fingerprint(store) == before


@pytest.mark.parametrize("kind,actor,program,body", [
    ("steer", "manager", P, ""),
    ("notice", "allocator", P, ""),
    ("steer", "allocator", None, ""),
    ("steer", "allocator", P, " "),
])
def test_empty_allocator_program_steer_refusal_does_not_create_a_global_body_restriction(
        world, kind, actor, program, body):
    _, store, _ = world
    message = Mail(store).send(
        key="empty-body-scope-control", kind=kind, sender="role:allocator" if actor == "allocator" else "manager",
        recipient=f"program:{P}" if program else "role:inbox", program=program, body=body,
        authority="system", sender_actor=actor, sender_class="standing_role", author_kind="agent_steer")
    assert message["body"] == body
    assert len(rows(store, "msg_messages")) == 1


def test_a3_injected_mail_failure_rolls_back_policy_supersession_seats_and_events(world, monkeypatch):
    _, store, _ = world
    commit(store, "--lines-cap", "1")
    before = fingerprint(store)

    def fail(mail, **kwargs):
        assert read_policy(store, P)["lines_cap"] == 2
        assert len(rows(store, "alloc_directive_seats")) == 1
        raise RuntimeError("Injected Mail failure")

    monkeypatch.setattr(Mail, "send", fail)
    with pytest.raises(RuntimeError, match="Injected Mail failure"):
        commit(store, "--lines-cap", "2", "--seat", "implementer=quick-a")
    assert fingerprint(store) == before


@pytest.mark.parametrize("dry_run", [False, True])
def test_a3_retired_conductor_is_refused_before_either_room_open(world, monkeypatch, dry_run):
    import conductor_fence

    _, store, _ = world
    before = fingerprint(store)
    monkeypatch.setattr(conductor_fence, "require_conductor_hold", lambda *a, **k: (_ for _ in ()).throw(SystemExit(5)))
    monkeypatch.setattr(Room, "open", classmethod(lambda *a: pytest.fail("Opened before preflight")))
    monkeypatch.setattr(Room, "open_commands", classmethod(lambda *a: pytest.fail("Opened before preflight")))
    assert oc_room.main(["allocator", "directive", "commit", P, "--verb", "run",
                         *(["--dry-run"] if dry_run else [])]) == 5
    assert fingerprint(store) == before


def test_a3_in_transaction_conductor_fence_survives_a_passed_preflight(world, monkeypatch, capsys):
    from test_w6_alloc_c1_track_a import meta_tables

    path, store, _ = world
    meta_tables(store, programs=((P, "TE5SN4", "active", None),),
                tenure_rows=((P, 1, "ses_retired_conductor", "ended", None),
                             (P, 2, "ses_successor_conductor", "open", None)))
    before = fingerprint(store)
    checked = []
    real_check = Allocator._require_live_conductor
    def in_transaction(writer, tx, program, session):
        assert writer.store.db.in_transaction
        checked.append((program, session))
        return real_check(writer, tx, program, session)
    monkeypatch.setattr(Allocator, "_require_live_conductor", in_transaction)
    monkeypatch.setattr(oc_room, "_conductor_session", lambda room: "ses_retired_conductor")
    monkeypatch.setattr(Room, "open_commands", classmethod(lambda cls: Room.over(Store.open(path))))
    assert oc_room.main(["allocator", "directive", "commit", P, "--verb", "run", "--json"]) == 5
    answer = json.loads(capsys.readouterr().out)
    assert answer["error"]["code"] == "unknown_coverage"
    assert answer["error"]["message"] == f"{P}: ses_retired_conductor holds no live tenure"
    assert checked == [(P, "ses_retired_conductor")]
    assert fingerprint(store) == before


def test_a3_deterministic_ids_ignore_policy_and_normalize_unordered_input(world):
    _, store, writer = world
    first = commit(store, "--close", "grok", "--close", "chatgpt", "--extra-seat", "quick-z",
                   "--extra-seat", "quick-a")
    writer.set_policy(P, state="paused", source="manager", updated_by="fixture")
    before = fingerprint(store)
    second = commit(store, "--close", "chatgpt", "--close", "grok", "--extra-seat", "quick-a",
                    "--extra-seat", "quick-z")
    assert first["directive"]["directive_id"] == second["directive"]["directive_id"]
    assert fingerprint(store) == before


@pytest.mark.parametrize("version,exit_expected", [(3, 0), (1, 1), (4, 1)])
def test_a3_live_cas_uses_the_actual_policy_version_not_a_hardcoded_one(world, monkeypatch, capsys, version, exit_expected):
    path, store, _ = world
    before = fingerprint(store)
    monkeypatch.setattr(Room, "open_commands", classmethod(lambda cls: Room.over(Store.open(path))))
    assert oc_room.main(["allocator", "directive", "commit", P, "--verb", "run",
                         "--expect-version", str(version), "--json"]) == exit_expected
    if exit_expected:
        assert "stale_policy_version" in capsys.readouterr().out
        assert fingerprint(store) == before
    else:
        assert read_policy(store, P)["version"] == 4


def test_a3_retired_lines_and_send_alias_are_not_available(world):
    _, store, _ = world
    with pytest.raises(ValueError):
        parsed("--lines", "2")
    with pytest.raises(ValueError, match="expected allocator"):
        oc_room.dispatch(Room.over(store), oc_room.parser().parse_args(["allocator", "send", P]))
    assert parsed("--lines-cap", "2").lines_cap == 2
    assert not rows(store, "msg_messages")


@pytest.mark.parametrize("form", ["bare", "prefixed", "resolved"])
@pytest.mark.parametrize("note", [False, True])
def test_allocator_program_steer_refuses_before_mail_or_note(world, tmp_path, monkeypatch, capsys, form, note):
    import oc_steer
    from test_w2b_steer_ask_dr015 import PROGRAM, cli_world, steer

    with cli_world(tmp_path / "steer", monkeypatch) as w:
        target = PROGRAM if form == "bare" else f"program:{PROGRAM}" if form == "prefixed" else "program-alias"
        if form == "resolved":
            resolve = oc_steer._seats_resolve_fresh
            monkeypatch.setattr(oc_steer, "_seats_resolve_fresh",
                                lambda target, **kwargs: resolve(PROGRAM, **kwargs))
        before = rows(w.store, "msg_messages")
        assert steer(w, "--allocator", *(["--note"] if note else []), target=target) == 2
        captured = capsys.readouterr()
        assert "oc.sh room allocator directive commit" in captured.out + captured.err
        assert rows(w.store, "msg_messages") == before
        assert not w.captures and not w.native.calls


@pytest.mark.parametrize("manager", ["primary", "inbox"])
def test_allocator_manager_notices_still_commit_mail(tmp_path, monkeypatch, manager):
    import oc_steer
    from test_w2b_steer_ask_dr015 import cli_world

    with cli_world(tmp_path, monkeypatch) as w:
        args = oc_steer.build_parser().parse_args(
            ["--manager", manager, "--allocator", "--file", str(w.body)])
        assert asyncio.run(oc_steer.run(args)) == 0
        messages = rows(w.store, "msg_messages")
        assert len(messages) == 1
        assert messages[0]["sender"] == "role:allocator"
        # Existing allocator notices to the Manager enter the inbox; they are not program policy lines.
        assert messages[0]["recipient"] == "role:inbox"
        assert not w.native.calls


def test_allocator_bare_program_refusal_does_not_depend_on_resolver_availability(tmp_path, monkeypatch, capsys):
    import oc_steer
    from test_w2b_steer_ask_dr015 import PROGRAM, cli_world, steer

    with cli_world(tmp_path, monkeypatch) as w:
        def unavailable(*args, **kwargs):
            raise RuntimeError("Resolver unavailable")

        monkeypatch.setattr(oc_steer, "_seats_resolve_fresh", unavailable)
        assert steer(w, "--allocator", target=PROGRAM) == 2
        assert "oc.sh room allocator directive commit" in capsys.readouterr().err
        assert not rows(w.store, "msg_messages") and not w.captures


def install_mutant(monkeypatch, owner, name, old, new, namespace):
    """Plant one change in a production function in memory; never edit a source file or touch a live store."""
    source = textwrap.dedent(inspect.getsource(getattr(owner, name)))
    assert source.count(old) == 1
    mutated = source.replace(old, new, 1)
    scope = dict(namespace)
    exec(compile(mutated, f"<w5b4-mutant-{name}>", "exec"), scope)
    monkeypatch.setattr(owner, name, scope[name])


def test_mutation_a1_raw_close_replacement_is_killed_by_the_real_policy_probe(world, monkeypatch):
    install_mutant(monkeypatch, Allocator, "commit_directive_and_notify",
                   "closed_families=policy_closed, add_closed=add_closed,",
                   "closed_families=add_closed, add_closed=(),", vars(alloc_store))
    with pytest.raises(AssertionError):
        test_a1_policy_first_delta_preserves_existing_closure_and_renders_inside_tx(world, monkeypatch)


def test_mutation_a2_writable_dry_run_is_killed_before_any_store_open(world, monkeypatch, capsys):
    install_mutant(monkeypatch, oc_room, "_allocator_write",
                   'if bool(getattr(args, "dry_run", False)):\n        return False',
                   'if bool(getattr(args, "dry_run", False)):\n        return True', vars(oc_room))
    with pytest.raises(AssertionError):
        test_a2_both_dry_runs_use_a_strict_reader_with_zero_writes_or_ddl(
            world, monkeypatch, capsys, "directive", 3, 0)


def test_mutation_program_steer_bypass_is_killed_with_a_real_fixture_mailbox(tmp_path, monkeypatch):
    import oc_steer
    from test_w2b_steer_ask_dr015 import PROGRAM, cli_world, steer

    with cli_world(tmp_path, monkeypatch) as w:
        install_mutant(monkeypatch, oc_steer, "run",
                       "if allocator:\n        target =",
                       "if False and allocator:\n        target =", vars(oc_steer))
        with pytest.raises(AssertionError):
            assert steer(w, "--allocator", target=PROGRAM) == 2
        assert len(rows(w.store, "msg_messages")) == 1, "The planted bypass actually committed fixture Mail"
