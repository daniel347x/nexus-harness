"""Offline Desk report orchestration over the Desk database (P2 cutover).

The five injected owners, the card lock and the report merge are the surviving behaviour; the ruling
now comes from Desk.ruling_by_id and the report from Desk.update_report, never from a file in
nexus-data. The retired harness (Repo.show reads, MemoryWriter report requests, run.json backlog
scans) is replaced by the database fixture in test_mem_desk. The full database contract is
scripts/test_desk_d2_acceptance.py::test_p2_explain_reads_database_and_updates_report.
"""
from pathlib import Path
import threading

import pytest

import oc_desk
import oc_seat
from test_mem_desk import DESK_ENV, NOW, cfg, desk, seed_ruling, seed_run, args  # noqa: F401

RUN = "DK-20261202-110000"
STAMP = "2026-12-04T12:00:00Z"


def cli(capsys, monkeypatch, real, *words):
    monkeypatch.setattr(oc_desk.config, "load", lambda: real)
    capsys.readouterr()
    try:
        code = oc_desk.main(list(words))
    except SystemExit as error:
        code = error.code
    output = capsys.readouterr()
    import json
    try:
        value = json.loads(output.out)
    except ValueError:
        value = None
    return code, value, output.out, output.err


class Reports:
    """Offline capture_page + dispatch_two_tx doubles for Desk v4 cmd_explain."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.captures, self.dispatches = [], []
        self.by_m1_key = {}
        self._handles = ["[ap:ABC123]", "[ap:DEF456]", "[ap:GHI789]", "[ap:JKL012]"]

    def capture_page(self, dock, name, brief, *, capture_page=None):
        handle = self._handles[len(self.captures)]
        self.captures.append((dock, name, brief, handle))
        return handle

    def dispatch(self, **kwargs):
        self.dispatches.append(dict(kwargs))
        key = kwargs["m1_key"]
        if key in self.by_m1_key:
            return {**self.by_m1_key[key], "deduped": True}
        idx = len(self.by_m1_key) + 1
        out = {"session": f"ses_report{idx}", "message_id": 900 + idx, "deduped": False}
        self.by_m1_key[key] = out
        return out

    def install(self, monkeypatch):
        monkeypatch.setattr(oc_desk, "_capture_explain_page", self.capture_page)
        monkeypatch.setattr(oc_seat, "dispatch_two_tx", self.dispatch)


@pytest.fixture
def runtime(cfg, desk, monkeypatch):
    cfg["desk_reports"] = {
        "dock": "[ap:DOCK01]",
        "writer": {"model": "openai/gpt-6-sol", "effort": "high", "context_target": 0.6},
        "for": ["to-dan"],
    }
    fake = Reports(cfg)
    fake.install(monkeypatch)
    monkeypatch.setattr(oc_desk.records, "iso", lambda value=None: STAMP)
    return fake


def seeded(cfg, desk, *, outcome="to-dan", ref="B1.1", refs=None, title="One database authority"):
    if not desk.store.read("SELECT 1 FROM desk_runs WHERE run_id=?", (RUN,)):
        seed_run(desk, refs=refs or (ref,))
    return seed_ruling(desk, ref=ref, outcome=outcome, title=title)


@pytest.mark.parametrize("missing_id", [False, True])
def test_explain_capture_reads_detail_handle(monkeypatch, missing_id):
    import json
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

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", Fake)
    if missing_id:
        with pytest.raises(oc_desk.DeskError) as caught:
            oc_desk._capture_explain_page("[ap:DOCK01]", "Explain [ap:X36V6H]", "Brief")
        assert caught.value.code == "capture_unacknowledged"
    else:
        assert oc_desk._capture_explain_page(
            "[ap:DOCK01]", "Explain [ap:X36V6H]", "Brief",
        ) == "[ap:88GVJH]"
    assert len(calls) == 1
    assert calls[0] == ("anchor", "point.capture", {
        "parent_handle": "[ap:DOCK01]", "name": "Explain [ap:X36V6H]",
        "content": "Brief", "ap_id": "auto",
    })


def test_cli_explicit_json_and_stored_field(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    code, value, text, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")
    assert code == 0
    assert value == {"schemaVersion": 1, "results": [
        {"id": rid, "result": "started", "report_ap": "[ap:ABC123]",
         "session": "ses_report1", "message_id": 901, "reason": None}]}
    saved = desk.ruling_by_id(rid)
    assert saved["report_ap"] == "[ap:ABC123]"
    assert text.count("\n") == 1
    dock, name, brief, _ = runtime.captures[0]
    assert dock == "[ap:DOCK01]" and name.startswith(f"Desk explanation · {rid}")
    assert all(part in brief for part in (rid, "a card for Dan: it asks him to decide",
                                          f"oc.sh desk explain {rid} --json"))
    assert "memory/rulings/" not in brief
    disp = runtime.dispatches[0]
    assert disp["role"] == "desk-explain" and disp["row"] == "MGR_TOOL.desk_report"
    assert disp["socket"] == "[ap:ABC123]" and disp["m1_key"] == f"desk-explain:{rid}"


def test_cli_default_backlog_after_an_enrolling_finish(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk, outcome="to-dan")["id"]
    desk.finish_run(RUN, caller="ses_desk", env=DESK_ENV, now=NOW / 1000)
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--owed", "--json")
    assert code == 0
    assert [row["id"] for row in value["results"]] == [rid]
    assert desk.ruling_by_id(rid)["report_ap"] == "[ap:ABC123]"
    assert not list((Path(cfg["state_dir"]) / "desk/runs").glob("*/run.json"))


def test_cli_page_without_a_receipt_is_adopted_and_reused(cfg, desk, runtime, capsys, monkeypatch):
    """D2 records report_ap right after capture and reuses it on retry without capturing a second page."""
    rid = seeded(cfg, desk)["id"]
    original = runtime.dispatch
    attempts = []

    def fail_once(**kwargs):
        attempts.append(kwargs["socket"])
        if len(attempts) == 1:
            raise RuntimeError("transient dispatch failure")
        return original(**kwargs)

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", fail_once)
    assert cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")[0] == 1
    assert desk.ruling_by_id(rid)["report_ap"] == "[ap:ABC123]"
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")
    assert code == 0 and value["results"][0]["result"] == "started"
    assert len(runtime.captures) == 1 and attempts == ["[ap:ABC123]", "[ap:ABC123]"]
    # Second call after success dedupes via deterministic m1_key.
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")
    assert code == 0 and value["results"][0]["result"] == "already"


@pytest.mark.parametrize("failure", ["uncertain", "withheld", "SystemExit"])
def test_cli_unaccepted_first_input_stays_owed_and_recovers(cfg, desk, runtime, capsys, monkeypatch, failure):
    """A capture failure leaves report_ap NULL so the ruling stays owed in Room.desk_explanations_active."""
    rid = seeded(cfg, desk)["id"]
    desk.finish_run(RUN, caller="ses_desk", env=DESK_ENV, now=NOW / 1000)
    calls = []
    original = runtime.capture_page

    def flaky(dock, name, brief, *, capture_page=None):
        calls.append(name)
        if len(calls) == 1:
            raise RuntimeError(f"capture failed ({failure})")
        return original(dock, name, brief)

    monkeypatch.setattr(oc_desk, "_capture_explain_page", flaky)
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--owed", "--json")
    assert code == 1 and value["results"][0]["result"] == "not started"
    assert desk.ruling_by_id(rid)["report_ap"] is None
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--owed", "--json")
    assert code == 0 and value["results"][0]["result"] == "started"
    assert value["results"][0]["report_ap"] == "[ap:ABC123]"
    assert desk.ruling_by_id(rid)["report_ap"] == "[ap:ABC123]"


@pytest.mark.parametrize("explicit", [False, True])
def test_cli_unset_dock_is_a_whole_call_reason(cfg, desk, runtime, capsys, monkeypatch, explicit):
    rid = seeded(cfg, desk)["id"]
    cfg["desk_reports"]["dock"] = None
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", *([rid] if explicit else ["--owed"]), "--write-report", "--json")
    assert code == 1
    assert value == {"ok": False, "error": {"code": "explain_unconfigured", "message": "desk_reports.dock is not configured"}}
    assert not runtime.captures and desk.ruling_by_id(rid)["report_ap"] is None


@pytest.mark.parametrize("outcome", ["settled", "going-ahead", "decided", "to-dan", "to-manager", "parked", "returned"])
def test_cli_explicit_ids_take_any_outcome(cfg, desk, runtime, capsys, monkeypatch, outcome):
    rid = seeded(cfg, desk, outcome=outcome)["id"]
    assert cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")[0] == 0
    expected = ("a card for Dan: it asks him to decide" if outcome == "to-dan" else
                "a pass-up to the Manager" if outcome == "to-manager" else "asked for on demand")
    assert expected in runtime.captures[0][2]


def test_cli_ids_normalize_deduplicate_and_validate(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid.lower(), rid, "--write-report", "--json")
    assert code == 0 and [row["id"] for row in value["results"]] == [rid]
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "DR-1", "--write-report", "--json")
    assert code == 1 and value["results"][0]["reason"] == "not a ruling id (DR-YYYYMMDD-NNN)"
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "DR-20261204-999", "--write-report", "--json")
    assert value["results"] == [{"id": "DR-20261204-999", "result": "not started", "report_ap": None,
                                 "session": None, "message_id": None, "reason": "no such ruling"}]
    code, _, _, err = cli(capsys, monkeypatch, cfg, "explain", "--again", "--write-report", "--json")
    assert code == 2 and "--again requires explicit ruling ids" in err


def test_cli_one_card_exception_is_recorded_and_the_next_card_runs(cfg, desk, runtime, capsys, monkeypatch):
    seeded(cfg, desk, ref="B1.1", refs=("B1.1", "B1.2"))
    seed_ruling(desk, ref="B1.2", outcome="to-dan", title="Second question")
    desk.finish_run(RUN, caller="ses_desk", env=DESK_ENV, now=NOW / 1000)
    calls = []
    original = runtime.dispatch

    def flaky(**kwargs):
        calls.append(kwargs["socket"])
        if len(calls) == 1:
            raise RuntimeError("writer record unreadable")
        return original(**kwargs)

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", flaky)
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--owed", "--json")
    assert code == 1
    assert [row["result"] for row in value["results"]] == ["not started", "started"]
    assert "writer record unreadable" in value["results"][0]["reason"]
    assert len(runtime.captures) == 2 and len(calls) == 2


def test_cli_named_id_without_the_flag_prints_the_whole_stored_ruling_and_starts_nothing(
        cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    cfg["desk_reports"] = {"dock": None, "writer": None, "for": []}
    code, value, text, err = cli(capsys, monkeypatch, cfg, "explain", rid)
    assert code == 0 and err == "" and value is None
    assert f"[desk:{rid}]" in text and f"[/desk:{rid}]" in text
    assert "Question: Use the database?" in text
    assert "Ruling:\nUse the database state." in text
    assert "Recommended: Use the database state." in text
    assert "Program: [ap:PROGAA]" in text
    assert not runtime.captures and not runtime.dispatches
    assert desk.ruling_by_id(rid)["report_ap"] is None


def test_cli_named_id_without_the_flag_reads_like_desk_history(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    cfg["desk_reports"] = {"dock": None}
    desk.record_report_ap(rid, "[ap:ABC123]", now_ms=NOW)
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--json")
    assert code == 0
    assert value["schemaVersion"] == 1 and value["since"] == "one" and value["id"] == rid
    assert value["count"] == 1 and value["unreadable"] == []
    assert value["rulings"][0]["id"] == rid and value["rulings"][0]["ruling"] == "Use the database state."
    assert value["rulings"][0]["report_ap"] == "[ap:ABC123]"
    assert not runtime.captures and not runtime.dispatches
    assert desk.ruling_by_id(rid)["report_ap"] == "[ap:ABC123]"
    # The lookup carries exactly the facts `desk history --id` reads.
    assert cli(capsys, monkeypatch, cfg, "history", "--id", rid, "--json")[1] == value


def test_cli_writer_options_without_the_flag_still_write_nothing(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    code, value, text, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--again")
    assert code == 0 and value is None and f"[desk:{rid}]" in text
    assert not runtime.captures and not runtime.dispatches
    assert desk.ruling_by_id(rid)["report_ap"] is None


def test_cli_missing_and_bare_reads_name_what_to_do_and_write_nothing(cfg, desk, runtime, capsys, monkeypatch):
    code, value, text, _ = cli(capsys, monkeypatch, cfg, "explain", "DR-20261204-999")
    assert code == 1 and value is None and "DR-20261204-999 · no such ruling" in text
    code, _, text, _ = cli(capsys, monkeypatch, cfg, "explain")
    assert code == 0 and "--write-report" in text
    assert not runtime.captures and not runtime.dispatches


def test_cli_several_ids_print_each_whole_and_json_carries_the_same_records(
        cfg, desk, runtime, capsys, monkeypatch):
    first = seeded(cfg, desk, refs=("B1.1", "B1.2"))["id"]
    second = seed_ruling(desk, ref="B1.2", outcome="to-dan", title="Second question")["id"]
    code, value, text, _ = cli(capsys, monkeypatch, cfg, "explain", first, second)
    assert code == 0 and value is None
    assert text.index(f"[desk:{first}]") < text.index(f"[desk:{second}]")
    assert "Second question" in text
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", second, first, "--json")
    assert code == 0 and "id" not in value and value["count"] == 2
    assert [row["id"] for row in value["rulings"]] == [second, first]
    assert not runtime.captures and not runtime.dispatches


def test_finish_and_recovery_sweep_explicitly_request_the_report_writer(cfg, desk, runtime):
    """D2 Unit 8 deleted engine.desk.sweep and runs foreground explain directly from cmd_finish when owed."""
    rid = seeded(cfg, desk)["id"]
    assert oc_desk.cmd_finish(
        args("finish", "--run", RUN),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
    ) == 0
    assert len(runtime.captures) == 1 and len(runtime.dispatches) == 1
    assert desk.ruling_by_id(rid)["report_ap"] == "[ap:ABC123]"


def test_flagged_backlog_pause_keeps_reports_owed_and_named_report_is_still_explicit(
        cfg, desk, runtime, capsys, monkeypatch):
    """D2 removed the claude_crunch pause gate; empty desk_reports.for skips backlog while explicit id still runs."""
    rid = seeded(cfg, desk)["id"]
    desk.finish_run(RUN, caller="ses_desk", env=DESK_ENV, now=NOW / 1000)
    cfg["desk_reports"]["for"] = []
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--owed", "--json")
    assert code == 0 and value["results"] == []
    assert desk.ruling_by_id(rid)["report_ap"] is None
    assert not runtime.captures and not runtime.dispatches
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")
    assert code == 0 and value["results"][0]["result"] == "started"
    assert len(runtime.captures) == len(runtime.dispatches) == 1
