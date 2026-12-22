"""Live D2 CLI tests for oc_card.py's card prose, typed Owed (--owed-item/--owed-json/--owed-close/
--owed none/--owed-*-file), --seal-request, --report/--no-report, and validation rules over a
private SQLite Store and offline Workflowy collaborator.

Pre-D2 test_program_cards / ProgRecords.mark_migrated / prog_cards_meta / resume_card / _terrain /
--running / --by tests are retired; D2 stop-verb, card-page, and Room-only coverage lives in
test_oc_card_stop_verb.py and test_program_cards_room.py.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from engine.mark.schema import ensure as ensure_mark_schema
from engine.prog.cards import CardsStore
from engine.prog.reports import ReportsStore, ensure as ensure_reports_schema
from engine.state import schema as state_schema
from engine.store import Store
import oc_card as cli
import program_cards

ROOT = "[ap:ABC123]"
CALLER = "ses_card_lead"


class _FakeWorkflowy:
    def __init__(self, *, fail: tuple[str, str] | None = None) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.children: list[dict[str, Any]] = []
        self.fail = fail

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        if self.fail == (family, verb):
            return json.dumps({"success": False, "error": {"code": "fixture_failed", "message": "failed"}})
        if verb == "point.capture":
            ap_id = f"[ap:CRD{len(self.children) + 1:03d}]"
            self.children.append({"ap_id": ap_id, "name": params.get("name", ""), "note": params.get("content", "")})
            return json.dumps({"success": True, "detail": {"ap_id": ap_id}})
        if verb == "edit":
            for child in self.children:
                if child["ap_id"] == params.get("node_handle"):
                    child["note"] = params.get("note", "")
            return json.dumps({"success": True})
        return json.dumps({"success": True})


@pytest.fixture(autouse=True)
def done_rule_off(monkeypatch):
    monkeypatch.setattr(program_cards, "DONE_NEEDS_REPORT", False)


@pytest.fixture(autouse=True)
def repo_phone_addresses(monkeypatch, tmp_path):
    """A typed report's address comes from the repo config, never Dan's live pane-remote.json."""
    import phone_links_server
    monkeypatch.setattr(phone_links_server, "LIVE_REMOTE_CONFIG", tmp_path / "no-live-copy.json")


@pytest.fixture
def env(tmp_path: Path):
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.purge import schema as purge_schema
    purge_schema.ensure(store)
    ensure_mark_schema(store)
    CardsStore(store)
    ensure_reports_schema(store)
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, 'full', 'Card CLI fixture', 100.0, ?, '[]',
                NULL, NULL, NULL, NULL, NULL, NULL,
                'open', NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (ROOT, CALLER),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, live_state, last_activity_at,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, 'opencode', ?, '[ap:SOCK01]', NULL, 'conductor',
                NULL, NULL, NULL, NULL,
                1, NULL, NULL, NULL, NULL,
                NULL, NULL, ?, 1, 1, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, 'running', 100.0,
                NULL, 'program', NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (CALLER, ROOT, f"program:{ROOT}"),
        )
    wf = _FakeWorkflowy()
    cards = program_cards.ProgramCards(store=store)
    caller_env = {"OPENCODE_SESSION_ID": CALLER}
    try:
        yield wf, cards, store, caller_env
    finally:
        store.close()


def typed(text, *, owed_id="ow-1", kind="action", owners=("dan",), urgency="batch", state="open", **extra):
    return {"owed_id": owed_id, "action_kind": kind, "text": text, "state": state,
            "owners": list(owners), "urgency": urgency, **extra}


def open_items(card):
    return [item for item in (card.get("owed") or {}).get("items", []) if item.get("state") == "open"]


def run_cli(env, argv):
    wf, _cards, store, caller_env = env
    return cli.main(argv, store=store, env=caller_env, wf=wf)


def test_birth_then_revision_and_show(env, capsys):
    wf, cards, _, _ = env
    assert run_cli(env, [ROOT, "--purpose", "Why Dan wants it."]) == 0
    capsys.readouterr()
    assert run_cli(env, [ROOT, "--purpose", "Changed purpose.", "--why", "discovery", "--show"]) == 0
    out = capsys.readouterr().out
    assert "rev 2 · discovery" in out and "Changed purpose." in out
    assert len(wf.children) == 1 and cards.load(ROOT)["purpose"]["rev"] == 2


def test_progress_and_done_automatic_or_explicit_progress(env, capsys):
    wf, cards, _, _ = env
    assert run_cli(env, [ROOT, "--purpose", "Purpose", "--progress", "~40%"]) == 0
    assert cards.load(ROOT)["progress"]["text"] == "~40%"
    capsys.readouterr()
    assert run_cli(env, [ROOT, "--result", "Delivered. Details follow.", "--done", "--json"]) == 0
    card = json.loads(capsys.readouterr().out)
    assert card["progress"]["text"] == "100% · done — Delivered."
    assert run_cli(env, [ROOT, "--result", "Delivered again.", "--done", "--progress", "~99% · handed over", "--json"]) == 0
    card2 = json.loads(capsys.readouterr().out)
    assert card2["progress"]["text"] == "~99% · handed over"


def test_owed_items_typed_ids_versions_and_closes(env):
    _, cards, _, _ = env
    assert run_cli(env, [ROOT, "--purpose", "Purpose", "--owed-item", "try it"]) == 0
    item = open_items(cards.load(ROOT))[0]
    assert item["text"] == "try it" and item["owners"] == ["dan"]
    assert item["action_kind"] == "action" and item["urgency"] == "batch"

    assert run_cli(env, [ROOT, "--result", "Landed", "--done", "--owed", "none"]) == 0
    assert open_items(cards.load(ROOT)) == []

    assert run_cli(env, [ROOT, "--owed-item", "remind Dan", "--owed-owners", "manager",
                         "--owed-kind", "review", "--owed-urgency", "immediate"]) == 0
    item = open_items(cards.load(ROOT))[0]
    assert item["text"] == "remind Dan" and item["owners"] == ["manager"]
    assert item["action_kind"] == "review" and item["urgency"] == "immediate"

    payload = [typed("joint task", owed_id="ow-joint", owners=("dan", "manager"), kind="decision")]
    assert run_cli(env, [ROOT, "--owed-json", json.dumps(payload)]) == 0
    item = next(i for i in open_items(cards.load(ROOT)) if i["owed_id"] == "ow-joint")
    assert item["owners"] == ["dan", "manager"] and item["action_kind"] == "decision"

    payload[0].update(version=item["version"], text="joint task, reworded")
    assert run_cli(env, [ROOT, "--owed-json", json.dumps(payload)]) == 0
    item = next(i for i in open_items(cards.load(ROOT)) if i["owed_id"] == "ow-joint")
    assert item["text"] == "joint task, reworded" and item["version"] == 2

    assert run_cli(env, [ROOT, "--owed-close", "ow-joint"]) == 0
    rows = cards.load(ROOT)["owed"]["items"]
    assert [r["state"] for r in rows if r["owed_id"] == "ow-joint"] == ["done"]


def test_omitted_owed_preserves_and_legacy_prose_is_refused(env, capsys, tmp_path):
    wf, cards, _, _ = env
    assert run_cli(env, [ROOT, "--purpose", "Purpose", "--owed-item", "keep me"]) == 0
    assert run_cli(env, [ROOT, "--progress", "~40%"]) == 0
    assert [i["text"] for i in open_items(cards.load(ROOT))] == ["keep me"]

    prose = tmp_path / "owed.txt"
    prose.write_text("Dan: try it\n", encoding="utf-8")
    for argv, message in ((["--owed", "Dan: try it"], "only 'none'"),
                          (["--owed-file", str(prose)], "only 'none'"),
                          (["--owed-item", "x", "--owed-owners", "nobody"], "not an Owed actor"),
                          (["--owed-json", '[{"text": "x", "bogus": 1}]'], "no ")):
        calls = len(wf.calls)
        assert run_cli(env, [ROOT, *argv]) == 1
        assert message in capsys.readouterr().err
        assert len(wf.calls) == calls
    assert [i["text"] for i in open_items(cards.load(ROOT))] == ["keep me"]


def test_owed_json_and_item_file_twins(env, tmp_path):
    _, cards, _, _ = env
    assert run_cli(env, [ROOT, "--purpose", "Purpose"]) == 0
    payload = tmp_path / "owed.json"
    payload.write_text(json.dumps([typed("from json", owed_id="ow-json", owners=("dan", "desk"))]),
                       encoding="utf-8")
    text = tmp_path / "owed.txt"
    text.write_text("from a file item\n", encoding="utf-8")
    assert run_cli(env, [ROOT, "--owed-json-file", str(payload), "--owed-item-file", str(text)]) == 0
    items = {i["owed_id"]: i for i in open_items(cards.load(ROOT))}
    assert items["ow-json"]["owners"] == ["dan", "desk"] and items["ow-json"]["text"] == "from json"
    assert [i["text"] for i in items.values() if i["owed_id"] != "ow-json"] == ["from a file item"]


def test_show_reads_typed_truth_without_workflowy_writes_and_renders_owner_labels(env, capsys):
    wf, _, _, _ = env
    assert run_cli(env, [ROOT, "--purpose", "Typed purpose",
                         "--owed-item", "approve the cutover", "--owed-kind", "decision"]) == 0
    assert run_cli(env, [ROOT, "--owed-item", "tidy the notes", "--owed-owners", "manager"]) == 0
    wf.children[0]["note"] = wf.children[0]["note"].replace("Typed purpose", "Hand-edited mirror")
    capsys.readouterr()
    wf.calls.clear()
    assert run_cli(env, [ROOT, "--show"]) == 0
    out = capsys.readouterr().out
    assert "Typed purpose" in out and "Hand-edited mirror" not in out
    assert "- Dan: approve the cutover" in out and "- Manager: tidy the notes" in out
    assert not any(v in ("edit", "point.capture", "read") for _, v, _ in wf.calls)


@pytest.mark.parametrize("args", [
    ["--purpose", "x" * 1401], ["--purpose", ""], ["--purpose", "ok", "--owed", "not an owner"],
    ["--purpose", "ok", "--owed-item", "x", "--owed-owners", "nobody"],
    ["--purpose", "ok", "--owed", "none", "--owed-item", "x"],
    ["--done"], ["--result", "No state"], ["--pin", "[ap:HALT01]", "--result", "Landed", "--done"],
])
def test_invalid_write_never_mutates(env, args):
    wf, cards, _, _ = env
    assert run_cli(env, [ROOT, *args]) == 1
    assert not wf.children and cards.load(ROOT) is None


@pytest.mark.parametrize("rule", [False, True])
def test_a_done_call_names_its_report_or_says_why_none(env, capsys, monkeypatch, rule):
    wf, cards, _, _ = env
    monkeypatch.setattr(program_cards, "DONE_NEEDS_REPORT", rule)
    assert run_cli(env, [ROOT, "--purpose", "Purpose"]) == 0
    capsys.readouterr()
    code = run_cli(env, [ROOT, "--result", "Landed.", "--done"])
    if rule:
        err = capsys.readouterr().err
        assert code == 1 and "HTML report" in err
        assert cards.load(ROOT)["result"] is None
    else:
        assert code == 0 and cards.load(ROOT)["result"]["text"] == "Landed."
    assert run_cli(env, [ROOT, "--result", "Landed.", "--done", "--no-report", "a test"]) == 0
    assert cards.load(ROOT)["result"]["text"] == "Landed.\n\nHTML report: none — a test"
    assert "HTML report: none — a test" in wf.children[0]["note"]


def test_report_flags_and_seal_request(env, capsys):
    wf, cards, store, _ = env
    assert run_cli(env, [ROOT, "--purpose", "Purpose"]) == 0
    for flag in (["--report", "[ap:RPT001]"], ["--no-report", "why"]):
        assert run_cli(env, [ROOT, *flag]) == 1
        assert "--report and --no-report accompany --result" in capsys.readouterr().err

    reports = ReportsStore(store)
    reports.open_report(
        "[ap:RPT001]",
        caller=CALLER,
        title="The design",
        home_program=ROOT,
        report_kind="program",
        repository="nexus-data",
        artifact_path="reports/RPT001.html",
    )
    reports.land_report("[ap:RPT001]", caller=CALLER, artifact_path="reports/RPT001.html",
                        html_sha256="a" * 64, landed_by="oc.sh html")
    capsys.readouterr()
    assert run_cli(env, [ROOT, "--result", "Delivered.", "--done", "--report", "[ap:RPT001]", "--show"]) == 0
    out = capsys.readouterr().out
    assert "HTML report → The design · [ap:RPT001]" in out and "**Reports**" in out
    assert run_cli(env, [ROOT, "--result", "Again.", "--done", "--report", "[ap:ZZZZZZ]"]) == 1
    assert "[ap:ZZZZZZ]" in capsys.readouterr().err

    assert run_cli(env, [ROOT, "--seal-request", "done and   nothing owed"]) == 0
    card = cards.load(ROOT)
    assert card["seal_request"]["why"] == "done and nothing owed"
    assert card["seal_request"]["by"] == CALLER
    assert run_cli(env, [ROOT, "--seal-request", "none"]) == 0
    assert cards.load(ROOT)["seal_request"] is None
    calls = len(wf.calls)
    assert run_cli(env, [ROOT, "--seal-request", "x" * 1401]) == 1
    assert "1401" in capsys.readouterr().err and len(wf.calls) == calls


def test_run_stop_surfaces_waiting_mail_pending_ids_details_and_remedy_without_swallowing_errors(
    tmp_path, monkeypatch, capsys
):
    """CLI visibility: oc_card.run_stop surfaces waiting_mail_pending IDs, details, and non-closing waiting remedy in text & JSON without swallowing genuine errors."""
    import asyncio
    import hashlib
    import json
    import oc_card
    from engine.state import messages as state_messages, schema as state_schema
    from engine.store import Store

    store = Store.open(tmp_path / "card_stop.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.alloc import schema as alloc_schema
    from engine.login import schema as login_schema
    from engine.operations import schema as ops_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as sup_schema
    from engine.mark import schema as mark_schema
    alloc_schema.ensure(store)
    purge_schema.ensure(store)
    sup_schema.ensure(store)
    login_schema.ensure(store)
    ops_schema.ensure(store)
    mark_schema.ensure(store)

    try:
        tok = "tok-agy-card"
        bsha = hashlib.sha256(tok.encode("utf-8")).hexdigest()
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, program_kind, generation, boot_id, binding_sha256, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('agy-card-w', 'antigravity', 'worker', 'freestanding', 1, 'boot-1', ?, 0, 0, 1, 100.0)",
                (bsha,),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('ses-sender', 'opencode', 'manager', 'freestanding', 0, 0, 0, 100.0)"
            )
            m1, _ = state_messages.insert_message(
                tx, key="card-m1", kind="steer", sender="ses-sender", to="agy-card-w", body="first", delivery="steer"
            )
            m2, _ = state_messages.insert_message(
                tx, key="card-m2", kind="steer", sender="ses-sender", to="agy-card-w", body="second", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'agy-card-w', generation = 1, passed_seq = 1 WHERE id = ?",
                (m1["id"],),
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'agy-card-w', generation = 1, passed_seq = 2 WHERE id = ?",
                (m2["id"],),
            )
            m3_wait, _ = state_messages.insert_message(
                tx, key="card-m3", kind="ask", sender="ses-sender", to="agy-card-w", body="q?", delivery="queue"
            )

        caller_env = {
            "AGY_CONTEXT_EXECUTION_ID": "agy-card-w",
            "AGY_CONTEXT_GENERATION": "1",
            "AGY_CONTEXT_BINDING": tok,
        }
        ap = oc_card.stop_parser()

        # 1. Text mode surfaces code, IDs, structured details line (uncovered + waiting + kinds + addresses), and non-closing remedy.
        args_txt = ap.parse_args(["--done", "--covers", f"M-{m1['id']}", "--close"])
        rc_txt = asyncio.run(oc_card.run_stop(args_txt, store=store, env=caller_env))
        assert rc_txt == 1
        err_txt = capsys.readouterr().err
        assert "waiting_mail_pending" in err_txt
        assert f"uncovered=M-{m2['id']}" in err_txt
        assert f"waiting=M-{m3_wait['id']}" in err_txt
        assert "kinds=steer,ask" in err_txt
        assert "addresses=agy-card-w" in err_txt
        assert f"oc.sh card --waiting --covers M-{m1['id']}" in err_txt
        assert "leave your Result and end your turn" not in err_txt

        # 2. JSON mode preserves structured error details cleanly.
        args_json = ap.parse_args(["--done", "--covers", f"M-{m1['id']}", "--close", "--json"])
        rc_json = asyncio.run(oc_card.run_stop(args_json, store=store, env=caller_env))
        assert rc_json == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "waiting_mail_pending"
        assert payload["error"]["details"]["uncovered_message_ids"] == [m2["id"]]
        assert payload["error"]["details"]["waiting_message_ids"] == [m3_wait["id"]]
        assert payload["error"]["details"]["message_ids"] == [m2["id"], m3_wait["id"]]

        # 3. Genuine unexpected errors are NEVER swallowed by run_stop.
        def _boom(*_a, **_k):
            raise RuntimeError("disk_io_boom")

        with pytest.raises(RuntimeError, match="disk_io_boom"):
            asyncio.run(oc_card.run_stop(args_txt, store=store, env=caller_env, stop_fn=_boom))
    finally:
        store.close()


def test_show_historical_card_without_program_row_and_honest_headers(env, capsys):
    """oc.sh card --show [--json] reads historical cards cleanly with honest headers and preserves absent-card exit 1."""
    _, _, store, _ = env
    orphan = "[ap:ORPH01]"
    untitled = "[ap:NOTITL]"

    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions(id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_card_fixture_prim', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
        )
    prim_env = {"OPENCODE_SESSION_ID": "ses_card_fixture_prim"}
    CardsStore(store).upsert_card(
        orphan,
        caller="ses_card_fixture_prim",
        env=prim_env,
        purpose_text="Historical card prose.",
        purpose_at=1800000000.0,
        purpose_by="Manager-Session-400",
        purpose_rev=1,
        purpose_why="initial",
        result_state="done",
        result_text="Historical work landed.",
        result_at=1800000100.0,
        result_by="Conductor -001",
    )
    with store.write("prog") as tx:
        tx.execute(
            "INSERT INTO prog_owed VALUES (?, 'migrated-1', 'action', 'Check historical note', 'open', 'batch', NULL, 1, 1800000100.0, 1800000100.0)",
            (orphan,),
        )
        tx.execute("INSERT INTO prog_owed_owners VALUES (?, 'migrated-1', 'dan')", (orphan,))
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, lifecycle) VALUES (?, 'quick', NULL, 'open')",
            (untitled,),
        )
    CardsStore(store).upsert_card(
        untitled,
        caller="ses_card_fixture_prim",
        env=prim_env,
        purpose_text="Present row without title.",
    )
    assert run_cli(env, [ROOT, "--purpose", "Live purpose"]) == 0
    capsys.readouterr()

    # 1. Orphan card text --show: honest header, prose + Owed, zero pause line.
    assert run_cli(env, [orphan, "--show"]) == 0
    out_orph = capsys.readouterr().out
    assert out_orph.splitlines()[0] == f"📇 Card · {orphan} (no current program row)"
    assert "Historical card prose." in out_orph
    assert "- Dan: Check historical note" in out_orph
    assert "Paused ·" not in out_orph

    # 2. Orphan card JSON --show: canonical absence projection fields.
    assert run_cli(env, [orphan, "--show", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["program_row_present"] is False
    assert payload["shows"] is None
    assert payload["title"] is None
    assert payload["pause_line"] is None
    assert payload["kind"] is None

    # 3. Live titled program keeps exact title header and program_row_present=True.
    assert run_cli(env, [ROOT, "--show"]) == 0
    out_live = capsys.readouterr().out
    assert out_live.splitlines()[0] == f"📇 Card · Card CLI fixture · {ROOT}"
    assert run_cli(env, [ROOT, "--show", "--json"]) == 0
    live_payload = json.loads(capsys.readouterr().out)
    assert live_payload["program_row_present"] is True

    # 4. Present program row with title=None avoids duplicated handle and avoids '(no current program row)'.
    assert run_cli(env, [untitled, "--show"]) == 0
    out_untitled = capsys.readouterr().out
    assert out_untitled.splitlines()[0] == f"📇 Card · {untitled}"

    # 5. Missing card + missing program still exits 1 with not_found.
    assert run_cli(env, ["[ap:NOPE99]", "--show"]) == 1
    assert "not_found" in capsys.readouterr().err


def test_cards_store_direct_mutators_enforce_authority(env):
    """Test #11 ([ap:5PS34L] Piece 3): direct CardsStore.{upsert_card, put_owed, close_owed} enforce I-3 & authority in tx."""
    from engine.state import StateRefused

    _, _, store, _ = env
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, program, role, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_worker_direct', 'opencode', ?, 'worker', 0, 0, 0)",
            (ROOT,),
        )
    cards = CardsStore(store)
    lead_env = {"OPENCODE_SESSION_ID": CALLER}
    worker_env = {"OPENCODE_SESSION_ID": "ses_worker_direct"}

    # Seed card and Owed legitimately as holder.
    cards.upsert_card(ROOT, caller=CALLER, env=lead_env, purpose_text="Seeded")
    cards.put_owed(ROOT, "ow-direct", caller=CALLER, env=lead_env, action_kind="action", text="Act", owners=["manager"])

    # Missing identity -> StateRefused("no_identity")
    with pytest.raises(StateRefused) as err:
        cards.upsert_card(ROOT, env={}, purpose_text="nope")
    assert err.value.code == "no_identity"
    with pytest.raises(StateRefused) as err:
        cards.put_owed(ROOT, "ow-x", env={}, action_kind="action", text="nope", owners=["manager"])
    assert err.value.code == "no_identity"
    with pytest.raises(StateRefused) as err:
        cards.close_owed(ROOT, "ow-direct", env={})
    assert err.value.code == "no_identity"

    # Unseated worker -> StateRefused("no_authority")
    with pytest.raises(StateRefused) as err:
        cards.upsert_card(ROOT, caller="ses_worker_direct", env=worker_env, purpose_text="hijack")
    assert err.value.code == "no_authority"
    with pytest.raises(StateRefused) as err:
        cards.put_owed(ROOT, "ow-x", caller="ses_worker_direct", env=worker_env, action_kind="action", text="hijack", owners=["manager"])
    assert err.value.code == "no_authority"
    with pytest.raises(StateRefused) as err:
        cards.close_owed(ROOT, "ow-direct", caller="ses_worker_direct", env=worker_env)
    assert err.value.code == "no_authority"


def test_active_desk_run_owed_close_scope_unified_across_card_and_room(env, tmp_path, capsys):
    """Test #12 ([ap:5PS34L] Piece 3 · Option 2.1a): active desk-run closes manager/desk Owed via card & room; Dan/prose/non-open refused."""
    import oc_room
    from engine.desk import schema as desk_schema

    wf, _, store, _ = env
    desk_schema.ensure(store)
    with store.write("state") as tx:
        for sid in ("ses_dr_open", "ses_dr_fin", "ses_dr_sup", "ses_dr_norow"):
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
                "VALUES (?, 'opencode', 'desk-run', 0, 0, 0, 'running')",
                (sid,),
            )
    with store.write("desk") as dtx:
        dtx.execute(
            "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
            "VALUES ('DK-C-OPEN', 'Desk-1', 'ses_dr_open', 'ses_card_lead', 'open', 1, 100.0, 0)"
        )
        dtx.execute(
            "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
            "VALUES ('DK-C-FIN', 'Desk-2', 'ses_dr_fin', 'ses_card_lead', 'finished', 2, 100.0, 0)"
        )
        dtx.execute(
            "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
            "VALUES ('DK-C-SUP', 'Desk-3', 'ses_dr_sup', 'ses_card_lead', 'superseded', 3, 100.0, 0)"
        )

    cards = CardsStore(store)
    lead_env = {"OPENCODE_SESSION_ID": CALLER}
    cards.upsert_card(ROOT, caller=CALLER, env=lead_env, purpose_text="Unified scope")
    cards.put_owed(ROOT, "ow-mgr", caller=CALLER, env=lead_env, action_kind="action", text="Mgr act", owners=["manager"])
    cards.put_owed(ROOT, "ow-desk", caller=CALLER, env=lead_env, action_kind="action", text="Desk act", owners=["desk"])
    cards.put_owed(ROOT, "ow-dan", caller=CALLER, env=lead_env, action_kind="decision", text="Dan act", owners=["dan"])
    cards.put_owed(ROOT, "ow-joint", caller=CALLER, env=lead_env, action_kind="decision", text="Joint act", owners=["dan", "manager"])
    cards.put_owed(ROOT, "ow-mgr-2", caller=CALLER, env=lead_env, action_kind="action", text="Mgr act 2", owners=["manager"])

    dr_open_env = {"OPENCODE_SESSION_ID": "ses_dr_open"}
    db_path = str(store.path)

    # 1. Active desk-run closes manager-owned Owed via oc.sh card --owed-close (also exercises _mirror -> record_card_page env threading!).
    assert cli.main([ROOT, "--owed-close", "ow-mgr"], store=store, env=dr_open_env, wf=wf) == 0
    capsys.readouterr()
    by_id = {i["owed_id"]: i for i in CardsStore.list_owed(store, program=ROOT)}
    assert by_id["ow-mgr"]["state"] == "done"
    assert CardsStore.get_card(store, ROOT)["card_ap"] is not None

    # 2. Active desk-run closes desk-owned Owed via oc.sh room owed close.
    rc_room_desk = oc_room.main(["owed", "close", ROOT, "ow-desk", "--db", db_path, "--json"], env=dr_open_env)
    assert rc_room_desk == 0
    capsys.readouterr()
    by_id = {i["owed_id"]: i for i in CardsStore.list_owed(store, program=ROOT)}
    assert by_id["ow-desk"]["state"] == "done"

    # 3. Dan-owned and joint dan+manager Owed items refused no_authority on BOTH oc.sh card and oc.sh room.
    for dan_id in ("ow-dan", "ow-joint"):
        assert cli.main([ROOT, "--owed-close", dan_id], store=store, env=dr_open_env, wf=wf) == 1
        assert "no_authority" in capsys.readouterr().err
        rc_r = oc_room.main(["owed", "close", ROOT, dan_id, "--db", db_path, "--json"], env=dr_open_env)
        out_r = json.loads(capsys.readouterr().out)
        assert rc_r == 3 and out_r["error"]["code"] == "no_authority"
        by_id = {i["owed_id"]: i for i in CardsStore.list_owed(store, program=ROOT)}
        assert by_id[dan_id]["state"] == "open"

    # 4. Card prose, --owed none, --owed-item, owed put, and --card-page all refused no_authority for active desk-run.
    for bad_card_argv in (
        [ROOT, "--purpose", "Nope"],
        [ROOT, "--progress", "Nope"],
        [ROOT, "--result", "Nope", "--done"],
        [ROOT, "--owed", "none"],
        [ROOT, "--owed-item", "New item", "--owed-owners", "manager"],
        [ROOT, "--card-page", "[ap:CRD999]"],
    ):
        assert cli.main(bad_card_argv, store=store, env=dr_open_env, wf=wf) == 1
        assert "no_authority" in capsys.readouterr().err
    for bad_room_argv in (
        ["card", "set", ROOT, "--purpose-text", "Nope"],
        ["owed", "put", ROOT, "ow-new", "--action-kind", "action", "--owners", "manager", "--urgency", "batch", "--text", "Nope"],
    ):
        rc_b = oc_room.main([*bad_room_argv, "--db", db_path, "--json"], env=dr_open_env)
        assert rc_b == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_authority"

    # 5. Finished, superseded, and un-dispatched desk-run refused no_authority on BOTH doors.
    for bad_sid in ("ses_dr_fin", "ses_dr_sup", "ses_dr_norow"):
        bad_env = {"OPENCODE_SESSION_ID": bad_sid}
        assert cli.main([ROOT, "--owed-close", "ow-mgr-2"], store=store, env=bad_env, wf=wf) == 1
        assert "no_authority" in capsys.readouterr().err
        rc_bad = oc_room.main(["owed", "close", ROOT, "ow-mgr-2", "--db", db_path, "--json"], env=bad_env)
        assert rc_bad == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_authority"
    by_id = {i["owed_id"]: i for i in CardsStore.list_owed(store, program=ROOT)}
    assert by_id["ow-mgr-2"]["state"] == "open"


