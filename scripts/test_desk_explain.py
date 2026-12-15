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
from test_mem_desk import cfg, desk, seed_ruling, seed_run, caller, args, proxy_mailbox  # noqa: F401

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
    """The five injected owners; pages and sessions can outlive a lost command receipt."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.pages, self.sessions = [], {}
        self.doors, self.starts, self.docks, self.lookups, self.inputs = [], [], [], [], []

    def dock_pages(self, dock):
        self.docks.append(dock)
        return list(self.pages)

    def socket_sessions(self, socket):
        self.lookups.append(socket)
        return list(self.sessions.get(socket, []))

    def first_input(self, sid):
        self.inputs.append(sid)
        return {"sent": True, "state": "delivered"}

    def door(self, argv, brief, fds=()):
        name_path = Path(argv[argv.index("--name-file") + 1])
        self.doors.append((list(argv), brief, tuple(fds), name_path.read_text()))
        if "--reuse" in argv:
            ident = argv[argv.index("--reuse") + 1][4:-1]
        else:
            ident = ("ABC123", "DEF456", "GHI789", "JKL012")[len(self.pages)]
            self.pages.append((ident, "🖼️ HTML report · " + name_path.read_text().strip()))
        import oc_receipt
        folder = Path(self.cfg["nexus_data"]) / "reports/2026/12" / ident
        start_argv = ["bash", "/fixture/oc_seat.sh", "quick", "--agent", "quick-original",
                      "--socket", f"[ap:{ident}]", "--row", "RESEARCH.explain", "--no-wait"]
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", socket=f"[ap:{ident}]",
            report={"id": f"[ap:{ident}]", "folder": str(folder), "start": start_argv}))
        return 0, (f"🖼️ report [ap:{ident}] · A report · being written\nfolder   {folder}\n"
                   f"start    bash /fixture/oc_seat.sh quick --agent quick-original "
                   f'--socket "[ap:{ident}]" --row RESEARCH.explain --no-wait\n{rec}\n'), ""

    def start(self, argv):
        import oc_receipt
        self.starts.append(list(argv))
        socket = argv[argv.index("--socket") + 1]
        sid = f"ses_report{len(self.starts)}"
        self.sessions.setdefault(socket, []).insert(0, sid)
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session=sid, socket=socket, agent="quick-writer", allocation="created", ignited=True))
        return 0, f"⚡ QUICK WORKER {sid} · quick-writer · socket {socket}\n{rec}\n", ""

    def install(self, monkeypatch):
        for name in ("door", "start", "dock_pages", "socket_sessions", "first_input"):
            monkeypatch.setattr(oc_desk, "explain_" + name, getattr(self, name), raising=False)


@pytest.fixture
def runtime(cfg, desk, monkeypatch):
    # Rulings that deliver and finish's card notice require the real live Mail authority too.
    proxy_mailbox(desk)
    cfg["desk_reports"] = {"dock": "[ap:DOCK01]", "writer": "quick-fixture", "for": ["to-dan"]}
    fake = Reports(cfg)
    fake.install(monkeypatch)
    monkeypatch.setattr(oc_desk.seats, "caller_category", lambda: "terminal")
    monkeypatch.setattr(oc_desk.seats, "caller_details", caller())
    import phone_links_server
    monkeypatch.setattr(phone_links_server, "address", lambda ident: f"https://fixture/r/{ident}/")
    monkeypatch.setattr(oc_desk.records, "iso", lambda value=None: STAMP)
    return fake


def seeded(cfg, desk, *, outcome="to-dan", ref="B1.1", refs=None, title="One database authority"):
    if not desk.store.read("SELECT 1 FROM desk_runs WHERE run_id=?", (RUN,)):
        seed_run(desk, refs=refs or (ref,))
    return seed_ruling(desk, ref=ref, outcome=outcome, title=title)


def test_cli_explicit_json_and_stored_field(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    code, value, text, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")
    assert code == 0
    report = {"id": "ABC123", "folder": "reports/2026/12/ABC123", "opened_at": STAMP,
              "writer": "ses_report1", "error": None}
    assert value == {"schemaVersion": 1, "results": [
        {"id": rid, "result": "started", "reason": None, "report": report}], "reason": None}
    saved = desk.ruling_by_id(rid)["report"]
    assert saved == report
    assert text.count("\n") == 1
    argv, brief, fds, name = runtime.doors[0]
    assert argv[:6] == ["--about", "[ap:DOCK01]", "--under", "[ap:DOCK01]", "--trigger", "desk"]
    assert argv[-2:] == ["--brief-file", "-"] and len(fds) == 1
    assert name.strip().startswith(rid + " · ")
    assert all(part in brief for part in (rid, "a card for Dan: it asks him to decide",
                                          f"oc.sh desk history --id {rid} --json", "[ap:JMH50D]", "11"))
    assert "memory/rulings/" not in brief and "read it whole first" not in brief
    assert runtime.starts[0][runtime.starts[0].index("--agent") + 1] == "quick-fixture"
    assert runtime.starts[0][runtime.starts[0].index("--row") + 1] == "MGR_TOOL.desk_report"
    assert runtime.starts[0][-1] == "--no-map" and "--force" not in runtime.starts[0]
    assert not list((Path(cfg["state_dir"]) / "desk/explain").glob("*.name"))


def test_cli_default_backlog_after_an_enrolling_finish(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk, outcome="to-dan")["id"]
    desk.finish_run(RUN, enroll_explain=True)
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--write-report", "--json")
    assert code == 0
    assert [row["id"] for row in value["results"]] == [rid]
    assert desk.store.read("SELECT explain_done_at_ms FROM desk_runs WHERE run_id=?", (RUN,))[0][0] is not None
    assert not list((Path(cfg["state_dir"]) / "desk/runs").glob("*/run.json"))


def test_cli_page_without_a_receipt_is_adopted_and_reused(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    original = runtime.door
    count = []

    def lost(argv, brief, fds=()):
        result = original(argv, brief, fds)
        count.append(1)
        return (1, "", "") if len(count) == 1 else result

    monkeypatch.setattr(oc_desk, "explain_door", lost, raising=False)
    assert cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")[0] == 1
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")
    assert code == 0 and value["results"][0]["result"] == "started"
    assert len(runtime.pages) == 1 and len(runtime.starts) == 1
    assert "--reuse" not in runtime.doors[0][0] and "--reuse" in runtime.doors[1][0]


@pytest.mark.parametrize("failure", ["uncertain", "withheld", "SystemExit"])
def test_cli_unaccepted_first_input_stays_owed_and_recovers(cfg, desk, runtime, capsys, monkeypatch, failure):
    seeded(cfg, desk)
    desk.finish_run(RUN, enroll_explain=True)
    calls = []

    def confirm(sid):
        calls.append(sid)
        if len(calls) == 1:
            if failure == "SystemExit":
                raise SystemExit("No first-input record yet.")
            return {"sent": True, "state": failure}
        return {"sent": True, "state": "delivered"}

    monkeypatch.setattr(oc_desk, "explain_first_input", confirm, raising=False)
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--write-report", "--json")
    assert code == 1
    report = value["results"][0]["report"]
    assert report["writer"] == "ses_report1" and "first message not confirmed" in report["error"]
    assert desk.store.read("SELECT explain_done_at_ms FROM desk_runs")[0][0] is None
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--write-report", "--json")
    assert code == 0 and value["results"][0]["reason"] == "found a writer started earlier"
    assert calls == ["ses_report1", "ses_report1"] and len(runtime.starts) == 1 and len(runtime.doors) == 1
    assert desk.store.read("SELECT explain_done_at_ms FROM desk_runs")[0][0] is not None


@pytest.mark.parametrize("explicit", [False, True])
def test_cli_unset_dock_is_a_whole_call_reason(cfg, desk, runtime, capsys, monkeypatch, explicit):
    rid = seeded(cfg, desk)["id"]
    cfg["desk_reports"]["dock"] = None
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", *([rid] if explicit else []), "--write-report", "--json")
    assert code == 1
    reason = "desk_reports.dock is not set"
    assert value == {"schemaVersion": 1, "results": [
        {"id": rid, "result": "not started", "reason": reason, "report": None}] if explicit else [],
        "reason": reason}
    assert not runtime.doors and desk.ruling_by_id(rid).get("report") is None


@pytest.mark.parametrize("outcome", ["settled", "going-ahead", "decided", "to-dan", "to-manager", "parked", "returned"])
def test_cli_explicit_ids_take_any_outcome(cfg, desk, runtime, capsys, monkeypatch, outcome):
    rid = seeded(cfg, desk, outcome=outcome)["id"]
    assert cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")[0] == 0
    expected = ("a card for Dan: it asks him to decide" if outcome == "to-dan" else
                "a pass-up to the Manager" if outcome == "to-manager" else "asked for on demand")
    assert expected in runtime.doors[0][1]


def test_cli_ids_normalize_deduplicate_and_validate(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid.lower(), rid, "--write-report", "--json")
    assert code == 0 and [row["id"] for row in value["results"]] == [rid]
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "DR-1", "--write-report", "--json")
    assert code == 1 and value["results"][0]["reason"] == "not a ruling id (DR-YYYYMMDD-NNN)"
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "DR-20261204-999", "--write-report", "--json")
    assert value["results"] == [{"id": "DR-20261204-999", "result": "not started",
                                 "reason": "no such ruling", "report": None}]
    code, _, _, err = cli(capsys, monkeypatch, cfg, "explain", "--again", "--write-report", "--json")
    assert code == 2 and "--again requires explicit ruling ids" in err


def test_cli_one_card_exception_is_recorded_and_the_next_card_runs(cfg, desk, runtime, capsys, monkeypatch):
    seeded(cfg, desk, ref="B1.1", refs=("B1.1", "B1.2"))
    seed_ruling(desk, ref="B1.2", outcome="to-dan", title="Second question")
    desk.finish_run(RUN, enroll_explain=True)
    calls = []
    original = runtime.first_input

    def flaky(sid):
        calls.append(sid)
        if len(calls) == 1:
            raise RuntimeError("writer record unreadable")
        return original(sid)

    monkeypatch.setattr(oc_desk, "explain_first_input", flaky, raising=False)
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--write-report", "--json")
    assert code == 1
    assert [row["result"] for row in value["results"]] == ["not started", "started"]
    assert "writer record unreadable" in value["results"][0]["report"]["error"]
    # Both writers start; only the first card's confirmation fails, and the run stays owed.
    assert len(runtime.starts) == 2 and len(runtime.doors) == 2
    assert desk.store.read("SELECT explain_done_at_ms FROM desk_runs")[0][0] is None


def test_cli_named_id_without_the_flag_prints_the_whole_stored_ruling_and_starts_nothing(
        cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    cfg["desk_reports"] = {"dock": None, "writer": None, "for": []}
    monkeypatch.setattr(oc_desk.seats, "caller_category", lambda: "quick")
    code, value, text, err = cli(capsys, monkeypatch, cfg, "explain", rid)
    assert code == 0 and err == "" and value is None
    assert f"[desk:{rid}]" in text and f"[/desk:{rid}]" in text
    assert "Question: Use the database?" in text
    assert "Ruling:\nUse the database state." in text
    assert "Recommended: Use the database state." in text
    assert "Program: [ap:PROGAA]" in text
    assert not runtime.doors and not runtime.starts
    assert desk.ruling_by_id(rid).get("report") is None


def test_cli_named_id_without_the_flag_reads_like_desk_history(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    cfg["desk_reports"] = {"dock": None}
    desk.update_report(rid, report_id="ABC123", report_folder="reports/2026/12/ABC123", report_writer="ses_w")
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--json")
    assert code == 0
    assert value["schemaVersion"] == 1 and value["since"] == "one" and value["id"] == rid
    assert value["count"] == 1 and value["unreadable"] == []
    assert value["rulings"][0]["id"] == rid and value["rulings"][0]["ruling"] == "Use the database state."
    assert value["rulings"][0]["report"]["id"] == "ABC123"
    assert value["rulings"][0]["report"]["state"] == "writing"
    assert not runtime.doors and not runtime.starts
    stored = desk.ruling_by_id(rid)["report"]
    assert (stored["id"], stored["writer"]) == ("ABC123", "ses_w")
    # The lookup carries exactly the facts `desk history --id` reads.
    assert cli(capsys, monkeypatch, cfg, "history", "--id", rid, "--json")[1] == value


def test_cli_writer_options_without_the_flag_still_write_nothing(cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    code, value, text, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--again")
    assert code == 0 and value is None and f"[desk:{rid}]" in text
    assert not runtime.doors and not runtime.starts
    assert desk.ruling_by_id(rid).get("report") is None


def test_cli_missing_and_bare_reads_name_what_to_do_and_write_nothing(cfg, desk, runtime, capsys, monkeypatch):
    code, value, text, _ = cli(capsys, monkeypatch, cfg, "explain", "DR-20261204-999")
    assert code == 1 and value is None and "DR-20261204-999 · no such ruling" in text
    code, _, text, _ = cli(capsys, monkeypatch, cfg, "explain")
    assert code == 0 and "--write-report" in text
    assert not runtime.doors and not runtime.starts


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
    assert not runtime.doors and not runtime.starts


def test_finish_and_recovery_sweep_explicitly_request_the_report_writer(cfg, desk, runtime, monkeypatch):
    from engine.desk import sweep

    seeded(cfg, desk)
    monkeypatch.setattr(oc_desk.claude_crunch, "desk_reports_auto", lambda: True)
    finished = []
    assert oc_desk.cmd_finish(
        args("finish", "--run", RUN), cfg, desk=desk, caller_details=caller(),
        spawn=lambda argv, **kwargs: finished.append(argv),
    ) == 0
    assert len(finished) == 1
    assert finished[0][-3:] == ["desk", "explain", "--write-report"]

    recovered = []
    report = sweep(desk.store, cfg, spawn_fn=lambda unit, argv: recovered.append((unit, argv)),
                   meta_reader=lambda sid: {"state": "ended"}, proc_alive_fn=lambda *a: False)
    assert report.spawned == ["oc-desk-explain"]
    assert recovered[0][1][-3:] == ["desk", "explain", "--write-report"]


def test_flagged_backlog_pause_keeps_reports_owed_and_named_report_is_still_explicit(
        cfg, desk, runtime, capsys, monkeypatch):
    rid = seeded(cfg, desk)["id"]
    desk.finish_run(RUN, enroll_explain=True)
    monkeypatch.setattr(oc_desk.claude_crunch, "desk_reports_auto", lambda: False)
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", "--write-report", "--json")
    assert code == 0 and value["results"] == []
    assert "--write-report" in value["paused"]
    assert desk.store.read("SELECT explain_done_at_ms FROM desk_runs WHERE run_id=?", (RUN,))[0][0] is None
    assert not runtime.doors and not runtime.starts
    code, value, _, _ = cli(capsys, monkeypatch, cfg, "explain", rid, "--write-report", "--json")
    assert code == 0 and value["results"][0]["result"] == "started"
    assert len(runtime.doors) == len(runtime.starts) == 1
