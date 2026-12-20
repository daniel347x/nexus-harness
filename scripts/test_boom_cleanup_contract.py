"""U01 revision 4 core contracts over private real Store, Room and Boom owners."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_view_cache as cache_mod
import oc_view_research as research
import oc_view_run as view_run
from engine.prog.boom import Boom, BoomAnswerError, OperationConflictError
from engine.room import Room
from engine.state import schema as state_schema
from engine.state.process import capture_witness
from engine.store import Store


PROGRAM = "[ap:CORE01]"
MIGRATED = "11111111-2222-4333-8444-555555555555"
CONFIG = {"model": "test/model", "effort": "high", "policy": cache_mod.POLICY}
NOW = 100_000.0


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in ("OPENCODE_SESSION_ID", "CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID"):
        monkeypatch.delenv(name, raising=False)
    store = Store.memory()
    state_schema.ensure(store)
    Boom.ensure(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, lifecycle, excluded_families, started_at) "
            "VALUES (?, 'full', 'Private Boom program', 'open', '[]', ?)",
            (PROGRAM, NOW - 1000),
        )
        tx.execute(
            "INSERT INTO sessions(id, engine, role, program, socket, started_at, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_boom_caller', 'opencode', 'worker', ?, '[ap:SOCK01]', ?, 0, 0, 0)",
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


def request(world, *, hint=None, now=NOW, **kwargs):
    return view_run.request(
        world.cache,
        key=cache_mod.account_key(world.cache.program_uuid, hint),
        configuration=CONFIG if hint is None else {"mode": "tools", "policy": cache_mod.POLICY},
        row={"handle": PROGRAM, "title": "Private Boom program"},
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
    path.write_text("not valid JSON")
    corrupt = world.room.boom(PROGRAM, account_key=question["key"], body=True)
    assert not corrupt["ok"] and corrupt["error"]["code"] == "blob_corrupt"
    _real_view_consumers(world, monkeypatch)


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
                "INSERT INTO sessions(id, engine, role, program, model, effort, pid, pid_start, boot_id, "
                "seat, seat_number, holds_seat, covered_seq, close_on_done, started_at, close_requested_at, stopped_at) "
                "VALUES (?, 'claude', ?, ?, 'claude-opus-5-5', 'high', ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)",
                (sid, role, PROGRAM, witness["pid"], int(witness["pid_start"]), witness["boot_id"],
                 f"program:{PROGRAM}" if number else None, number, int(number == 2), NOW - 200_000,
                 closed, closed),
            )
    reports.open_report(
        "[ap:RPT001]", caller="ses_boom_caller", title="An actual HTML report", home_program=PROGRAM,
        state="writing", now=NOW - 10,
    )
    assert len(world.room.reports(program=PROGRAM)["items"]) == 1
    before = world.store.read("SELECT total_changes() AS n")[0]["n"]
    window = now_mod.window_inventory((NOW - 100) * 1000, programs=[PROGRAM], room=world.room)
    assert window.status["cc-live"] == "running"
    assert window.status["cc-action"] == "waiting (requires action)"
    assert window.status["cc-idle"] == "idle"
    assert window.status["cc-old"] == "closed"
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
    assert now_mod.phase_token({"close_requested_at": 1, "shows": None}) == "closed"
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
        monkeypatch.setattr(
            oc_client, "oc_put_instruction_entry",
            lambda *a, **k: pytest.fail("Ordinary OpenCode preparation returned no system prompt"),
        )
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
        assert created[0]["directory"] == str(oc_seat.QUICK_DIR)
        assert created[0]["model"] == {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"}
        row = room.session(sid, live=False)["data"]
        assert row["program"] is None and row["parent"] == "ses_disp_caller"
        assert row["requested_model"] == launch["model"] and row["effort"] == "high"
        assert row["requested_ladder"] == launch["ladder"] and row["requested_rung"] == launch["rung"]
        assert row["excluded_families"] == ["rule:no_chinese"] and row["close_on_done"] is True
        messages = store.read("SELECT id FROM messages WHERE key = ?", ("boom:selected:finder:1",))
        assert len(messages) == 1
        assert room.message(messages[0]["id"])["data"]["body"] == "Quick worker for socket [ap:SOCK81]\n" + attachment

        # An injected real catalog is used even when the default loader's file is absent.
        path.unlink()
        injected = research._start_one(
            launch, socket="[ap:SOCK82]", title="Injected catalog", log_path=tmp_path / "native.log",
            launcher="oc_view.find", default_row="MGR_TOOL.finder", exclusions=("rule:no_chinese",),
            producer_key="boom:selected:injected:1", catalog=catalog,
        )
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
    finally:
        store.close()
