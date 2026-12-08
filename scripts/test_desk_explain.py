"""Offline Desk report orchestration, recovery, history and locked-merge proofs."""
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace

import pytest

import oc_desk
import oc_usage_wake as wake
from memory.gitwriter import MemoryWriter
from oc_export_git import Repo
from test_mem_desk import (cfg, draft, caller, args, commit_ruling, _seed_commit, H1_OPERATIONS,
                           h1_merge_case, h1_interleave)  # noqa: F401

RID = "DR-20261204-100"
STAMP = "2026-12-04T12:00:00Z"


def save_report(cfg, path, report):
    message = "Seed a saved report."
    ruling = oc_desk.formats.parse_ruling_file(Repo(Path(cfg["nexus_data"])).show(path))
    mw = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    req = mw.submit("report", f"report:{ruling['id']}:seed",
                    {"ruling_id": ruling["id"], "path": path, "report": deepcopy(report), "message": message},
                    dedupe=False)
    mw.complete(req["id"])


def seed(cfg, draft, rid=RID, outcome="to-dan", report=None, **extra):
    path = commit_ruling(cfg, {**draft, **extra}, rid=rid, outcome=outcome, at_ms=1796385600000)
    if "title" in extra:
        ruling = oc_desk.formats.parse_ruling_file(Repo(Path(cfg["nexus_data"])).show(path))
        ruling["title"] = extra["title"]
        _seed_commit(cfg, {path: oc_desk.formats.render_ruling(ruling).encode()}, "Seed the requested title.")
    if report is not None:
        save_report(cfg, path, report)
    return path


def saved(cfg, rid=RID):
    return oc_desk.read_rulings(cfg, ruling_id=rid)[0][1].get("report")


def run_record(cfg, paths, *, name="DK-20261204-120000", enrolled=True, state="finished"):
    directory = oc_desk.run_dir(cfg, name)
    by_path = dict(oc_desk.read_rulings(cfg))
    run = {"format": "desk-run/1", "run": name, "session": "cc-desk-test", "desk": "Desk-001",
           "state": state, "receipts_synced": True, "items": [
               {"path": path, "ref": f"B1.{i}", "accepted": True, "ruling": by_path[path]["id"],
                "outcome": by_path[path]["outcome"], "sent": "none", "sent_at": STAMP, "receipt": ""}
               for i, path in enumerate(paths, 1)]}
    if enrolled:
        run["explain"] = {"enrolled_at": STAMP}
    oc_desk.write_json(directory / "run.json", run)
    oc_desk.write_json(directory / "cards.json", [])
    return directory, run


def cli(capsys, *words):
    capsys.readouterr()
    try:
        code = oc_desk.main(list(words))
    except SystemExit as error:
        code = error.code
    output = capsys.readouterr()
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
def runtime(cfg, monkeypatch):
    cfg["desk_reports"] = {"dock": "[ap:DOCK01]", "writer": "quick-fixture", "for": ["to-dan"]}
    fake = Reports(cfg)
    fake.install(monkeypatch)
    monkeypatch.setattr(oc_desk.config, "load", lambda: cfg)
    monkeypatch.setattr(oc_desk.seats, "caller_category", lambda: "terminal")
    monkeypatch.setattr(oc_desk.seats, "caller_details", caller())
    import phone_links_server
    monkeypatch.setattr(phone_links_server, "address", lambda ident: f"https://fixture/r/{ident}/")
    monkeypatch.setattr(oc_desk.records, "iso", lambda value=None: STAMP)
    return fake


@pytest.fixture
def product_explain():
    if not hasattr(oc_desk, "cmd_explain"):
        pytest.skip("Absent at base; the public CLI tests provide behavioral red evidence.")
    return oc_desk.cmd_explain


def test_cli_explicit_json_and_stored_field(cfg, draft, runtime, capsys):
    path = seed(cfg, draft)
    before = oc_desk.read_rulings(cfg)[0][1]
    code, value, text, _ = cli(capsys, "explain", RID, "--json")
    assert code == 0
    report = {"id": "ABC123", "folder": "reports/2026/12/ABC123", "opened_at": STAMP,
              "writer": "ses_report1", "error": None}
    assert value == {"schemaVersion": 1, "results": [
        {"id": RID, "result": "started", "reason": None, "report": report}], "reason": None}
    assert saved(cfg) == report
    after = oc_desk.read_rulings(cfg)[0][1]
    assert {k: v for k, v in after.items() if k != "report"} == before
    assert text.count("\n") == 1
    argv, brief, fds, name = runtime.doors[0]
    assert argv[:6] == ["--about", "[ap:DOCK01]", "--under", "[ap:DOCK01]", "--trigger", "desk"]
    assert argv[-2:] == ["--brief-file", "-"] and len(fds) == 1
    assert name.strip().startswith(RID + " · ")
    assert all(part in brief for part in (path, RID, "a card for Dan: it asks him to decide",
                                         "read it whole first", "[ap:JMH50D]", "11",
                                         f"oc.sh desk history --id {RID} --json"))
    assert runtime.starts[0][runtime.starts[0].index("--agent") + 1] == "quick-fixture"
    assert runtime.starts[0][runtime.starts[0].index("--row") + 1] == "MGR_TOOL.desk_report"
    assert runtime.starts[0][-1] == "--no-map" and "--force" not in runtime.starts[0]
    assert not list((Path(cfg["state_dir"]) / "desk/explain").glob("*.name"))


def test_cli_default_backlog_after_an_enrolling_finish(cfg, draft, runtime, capsys, monkeypatch):
    paths = [seed(cfg, draft, f"DR-20261204-{100 + i}", outcome, show_dan=True)
             for i, outcome in enumerate(("to-dan", "to-manager", "decided"))]
    directory, run = run_record(cfg, paths, enrolled=False, state="running")
    spawns = []
    monkeypatch.setattr(wake, "_SPAWN", lambda *a, **kw: spawns.append((a, kw)))
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg, caller_details=caller(),
                              steer_fn=lambda argv: (0, "delivered")) == 0
    code, value, _, _ = cli(capsys, "explain", "--json")
    assert code == 0
    assert [row["id"] for row in value["results"]] == [RID]
    assert len(spawns) == 1
    assert oc_desk.read_json(directory / "run.json")["explain"]["done_at"] == STAMP
    assert [saved(cfg, f"DR-20261204-{100 + i}") is not None for i in range(3)] == [True, False, False]


def test_cli_page_without_a_receipt_is_adopted_and_reused(cfg, draft, runtime, capsys, monkeypatch):
    seed(cfg, draft)
    original = runtime.door
    count = []
    def lost(argv, brief, fds=()):
        result = original(argv, brief, fds)
        count.append(1)
        return (1, "", "") if len(count) == 1 else result
    monkeypatch.setattr(oc_desk, "explain_door", lost, raising=False)
    assert cli(capsys, "explain", RID, "--json")[0] == 1
    code, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert code == 0 and value["results"][0]["result"] == "started"
    assert len(runtime.pages) == 1 and len(runtime.starts) == 1
    assert "--reuse" not in runtime.doors[0][0] and "--reuse" in runtime.doors[1][0]


@pytest.mark.parametrize("failure", ["uncertain", "withheld", "SystemExit"])
def test_cli_unaccepted_first_input_stays_owed_and_recovers_on_the_same_writer(
        cfg, draft, runtime, capsys, monkeypatch, failure):
    path = seed(cfg, draft)
    directory, _ = run_record(cfg, [path])
    calls = []
    def confirm(sid):
        calls.append(sid)
        if len(calls) == 1:
            if failure == "SystemExit":
                raise SystemExit("No first-input record yet.")
            return {"sent": True, "state": failure}
        return {"sent": True, "state": "delivered"}
    monkeypatch.setattr(oc_desk, "explain_first_input", confirm, raising=False)
    code, value, _, _ = cli(capsys, "explain", "--json")
    assert code == 1
    report = value["results"][0]["report"]
    assert report["writer"] == "ses_report1" and "first message not confirmed" in report["error"]
    assert "done_at" not in oc_desk.read_json(directory / "run.json")["explain"]
    code, value, _, _ = cli(capsys, "explain", "--json")
    assert code == 0 and value["results"][0]["reason"] == "found a writer started earlier"
    assert calls == ["ses_report1", "ses_report1"] and len(runtime.starts) == 1 and len(runtime.doors) == 1
    assert oc_desk.read_json(directory / "run.json")["explain"]["done_at"] == STAMP


@pytest.mark.parametrize("explicit", [False, True])
def test_cli_unset_dock_is_a_whole_call_reason(cfg, draft, runtime, capsys, explicit):
    seed(cfg, draft)
    cfg["desk_reports"]["dock"] = None
    code, value, _, _ = cli(capsys, "explain", *([RID] if explicit else []), "--json")
    assert code == 1
    reason = "desk_reports.dock is not set"
    assert value == {"schemaVersion": 1, "results": [
        {"id": RID, "result": "not started", "reason": reason, "report": None}] if explicit else [],
        "reason": reason}
    assert not runtime.doors and saved(cfg) is None


@pytest.mark.parametrize("outcome", ["settled", "going-ahead", "decided", "to-dan", "to-manager", "parked", "returned"])
def test_cli_explicit_ids_take_any_outcome(cfg, draft, runtime, capsys, outcome):
    seed(cfg, draft, outcome=outcome)
    assert cli(capsys, "explain", RID, "--json")[0] == 0
    expected = ("a card for Dan: it asks him to decide" if outcome == "to-dan" else
                "a pass-up to the Manager" if outcome == "to-manager" else "asked for on demand")
    assert expected in runtime.doors[0][1]


def test_cli_widened_setting_and_backlog_order_and_empty_run(cfg, draft, runtime, capsys):
    cfg["desk_reports"]["for"] = ["to-dan", "to-manager", "show_dan"]
    paths = [seed(cfg, draft, f"DR-20261204-{101 + i}", outcome, show_dan=(i == 1))
             for i, outcome in enumerate(("to-manager", "decided", "returned"))]
    later, _ = run_record(cfg, paths[1:], name="DK-20261204-120002")
    earlier, _ = run_record(cfg, paths[:1], name="DK-20261204-120001")
    empty, _ = run_record(cfg, [], name="DK-20261204-120000")
    untouched, old = run_record(cfg, [paths[2]], name="DK-20261203-120000", enrolled=False)
    old_bytes = (untouched / "run.json").read_bytes()
    code, value, _, _ = cli(capsys, "explain", "--json")
    assert code == 0
    assert [row["id"] for row in value["results"]] == ["DR-20261204-101", "DR-20261204-102"]
    assert "decided by the Desk and marked for Dan's eyes" in runtime.doors[1][1]
    assert all(oc_desk.read_json(p / "run.json")["explain"]["done_at"] == STAMP
               for p in (empty, earlier, later))
    assert (untouched / "run.json").read_bytes() == old_bytes


def test_cli_ids_normalize_deduplicate_and_validate_before_any_lock(cfg, draft, runtime, capsys):
    seed(cfg, draft, rid="DR-20261204-1000")
    code, value, _, _ = cli(capsys, "explain", " dr-20261204-1000 ", "DR-20261204-1000",
                            "bad/id", "DR-20261204-999", "--json")
    assert code == 1
    assert [(row["id"], row["result"], row["reason"]) for row in value["results"]] == [
        ("DR-20261204-1000", "started", None),
        ("BAD/ID", "not started", "not a ruling id (DR-YYYYMMDD-NNN)"),
        ("DR-20261204-999", "not started", "no such ruling")]
    assert len(runtime.starts) == 1
    assert not (Path(cfg["state_dir"]) / "desk/explain/BAD").exists()


def test_cli_again_without_ids_is_bad_input(cfg, runtime, capsys):
    code, _, _, error = cli(capsys, "explain", "--again", "--json")
    assert code == 2
    assert "--again" in error


def test_cli_refused_caller_json_and_text(cfg, runtime, capsys, monkeypatch):
    monkeypatch.setattr(oc_desk.seats, "caller_details", caller("proxy"))
    code, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert code == 1
    assert value == {"schemaVersion": 1, "results": [], "reason": "caller category proxy may not write Desk records"}
    code, _, text, _ = cli(capsys, "explain", RID)
    assert code == 1 and text.startswith("REFUSED: caller category proxy")
    assert not runtime.doors


def test_cli_already_reasons_and_text_log_are_append_only(cfg, draft, runtime, capsys):
    seed(cfg, draft)
    code, _, text, _ = cli(capsys, "explain", RID)
    assert code == 0 and text == f"{RID} · started · [ap:ABC123] · writer ses_report1\n"
    code, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert code == 0 and value["results"][0]["reason"] == "writing"
    folder = Path(cfg["nexus_data"]) / saved(cfg)["folder"]
    folder.mkdir(parents=True)
    (folder / "lead.json").write_text('{"markdown": "The question."}')
    code, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert code == 0 and value["results"][0]["reason"] == "landed"
    log = (Path(cfg["state_dir"]) / "desk/explain/explain.log").read_text()
    assert len(log.splitlines()) == 3 and all(line.startswith(STAMP) for line in log.splitlines())
    assert len(runtime.starts) == 1


@pytest.mark.parametrize("code,stdout,stderr,expected", [
    (1, "", "", "html open exited 1 with no output"),
    (0, "", "", "html open printed no readable receipt: nothing"),
    (0, "not a receipt\nlater", "", "html open printed no readable receipt: not a receipt"),
    (1, "stdout first\nstdout later", "\nstderr first\nstderr later", "stderr first"),
])
def test_cli_door_errors_are_exact_and_never_empty(cfg, draft, runtime, capsys, monkeypatch,
                                                  code, stdout, stderr, expected):
    seed(cfg, draft)
    monkeypatch.setattr(oc_desk, "explain_door", lambda *a, **kw: (code, stdout, stderr), raising=False)
    rc, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert rc == 1 and value["results"][0]["reason"] == expected
    assert saved(cfg)["error"] == expected and saved(cfg)["id"] is None and not runtime.starts


def test_cli_failed_door_before_capture_retries_without_again(cfg, draft, runtime, capsys, monkeypatch):
    seed(cfg, draft)
    monkeypatch.setattr(oc_desk, "explain_door", lambda *a, **kw: (1, "", "No daemon."), raising=False)
    assert cli(capsys, "explain", RID, "--json")[0] == 1
    monkeypatch.setattr(oc_desk, "explain_door", runtime.door)
    assert cli(capsys, "explain", RID, "--json")[0] == 0
    assert len(runtime.docks) == 2 and len(runtime.pages) == 1


def test_cli_failed_dock_read_never_mints(cfg, draft, runtime, capsys, monkeypatch):
    seed(cfg, draft)
    def unreadable(dock):
        raise RuntimeError("refresh_required")
    monkeypatch.setattr(oc_desk, "explain_dock_pages", unreadable, raising=False)
    rc, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert rc == 1
    assert value["results"][0]["reason"] == "could not read the report Dock to look for an earlier page: refresh_required"
    assert not runtime.doors and not runtime.starts


@pytest.mark.parametrize("title", [
    "🖼️ HTML report · DR-20261204-100 · A question",
    "🖼️ HTML report · DR-20261204-100 #prog-html",
    "🖼️ HTML report · DR-20261204-100",
])
def test_cli_page_match_uses_the_whole_id_and_first_dock_order(cfg, draft, runtime, capsys, title):
    seed(cfg, draft)
    seed(cfg, draft, rid="DR-20261204-1000")
    runtime.pages = [("DEF456", "🖼️ HTML report · DR-20261204-1000 · Other question"),
                     ("ABC123", title), ("GHI789", title)]
    code, value, _, _ = cli(capsys, "explain", RID, "DR-20261204-1000", "--json")
    assert code == 0
    assert [row["report"]["id"] for row in value["results"]] == ["ABC123", "DEF456"]
    assert len(runtime.pages) == 3 and all("--reuse" in row[0] for row in runtime.doors)
    assert "GHI789" in (Path(cfg["state_dir"]) / "desk/explain/explain.log").read_text()


@pytest.mark.parametrize("accepted", [True, False])
def test_cli_writer_already_on_socket_is_confirmed_without_a_door(cfg, draft, runtime, capsys,
                                                                monkeypatch, accepted):
    seed(cfg, draft, report={"id": "ABC123", "folder": None, "opened_at": STAMP, "writer": None, "error": "Earlier."})
    runtime.sessions["[ap:ABC123]"] = ["cc-found"]
    monkeypatch.setattr(oc_desk, "explain_first_input", lambda sid: {
        "sent": False, "state": "accepted" if accepted else "withheld"}, raising=False)
    rc, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert rc == (0 if accepted else 1)
    assert saved(cfg)["writer"] == "cc-found" and not runtime.doors and not runtime.starts
    assert value["results"][0]["reason"] == ("found a writer started earlier" if accepted else
                                            "writer cc-found: first message not confirmed: withheld")


def test_cli_unreadable_session_list_never_starts(cfg, draft, runtime, capsys, monkeypatch):
    seed(cfg, draft, report={"id": "ABC123", "folder": None, "opened_at": STAMP, "writer": None, "error": "Earlier."})
    def unreadable(socket):
        raise OSError("The host is unreadable.")
    monkeypatch.setattr(oc_desk, "explain_socket_sessions", unreadable, raising=False)
    code, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert code == 1 and "could not tell whether a writer already started on [ap:ABC123]" in value["results"][0]["reason"]
    assert not runtime.doors and not runtime.starts


@pytest.mark.parametrize("kind", ["printed_exit_one", "silent_found", "silent_none", "silent_unreadable"])
def test_cli_start_receipts_are_not_acceptance_and_silent_starts_are_reconciled(
        cfg, draft, runtime, capsys, monkeypatch, kind):
    seed(cfg, draft)
    def start(argv):
        runtime.starts.append(argv)
        if kind == "silent_unreadable":
            return 1, "", ""
        if kind != "silent_none":
            runtime.sessions["[ap:ABC123]"] = ["cc-created"]
        import oc_receipt
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "failed", session="cc-created", socket="[ap:ABC123]", allocation="created", ignited=False,
            error={"code": "operation_failed", "message": "A send reply was lost."}))
        return (1, f"⚡ QUICK WORKER cc-created · fixture\n{rec}\n", "A send reply was lost.") if kind == "printed_exit_one" else (1, "", "")
    monkeypatch.setattr(oc_desk, "explain_start", start, raising=False)
    def lookup(socket):
        if kind == "silent_unreadable" and runtime.starts:
            raise OSError("No session inventory.")
        return runtime.socket_sessions(socket)
    monkeypatch.setattr(oc_desk, "explain_socket_sessions", lookup, raising=False)
    code, value, _, _ = cli(capsys, "explain", RID, "--json")
    if kind in ("printed_exit_one", "silent_found"):
        assert code == 0 and saved(cfg)["writer"] == "cc-created" and runtime.inputs == ["cc-created"]
    else:
        assert code == 1 and saved(cfg)["writer"] is None
        assert value["results"][0]["reason"] == (
            "the writer's start could not be confirmed: No session inventory." if kind == "silent_unreadable" else
            "the writer start exited 1 with no session id and no output")


@pytest.mark.parametrize("failure", ["door", "lookup", "no_new_session"])
def test_cli_failed_again_keeps_the_old_record_and_makes_no_commit(
        cfg, draft, runtime, capsys, monkeypatch, failure):
    old = {"id": "ABC123", "folder": "old", "opened_at": "2026-12-01T00:00:00Z",
           "writer": "cc-old", "error": None}
    seed(cfg, draft, report=old)
    runtime.sessions["[ap:ABC123]"] = ["cc-old"]
    if failure == "door":
        monkeypatch.setattr(oc_desk, "explain_door", lambda *a, **kw: (1, "", "Reuse refused."), raising=False)
    elif failure == "lookup":
        def unreadable(socket):
            raise RuntimeError("Host unavailable.")
        monkeypatch.setattr(oc_desk, "explain_socket_sessions", unreadable, raising=False)
    else:
        monkeypatch.setattr(oc_desk, "explain_start", lambda argv: (1, "", "Busy socket."), raising=False)
    before = Repo(Path(cfg["nexus_data"])).head()
    code, value, _, _ = cli(capsys, "explain", RID, "--again", "--json")
    assert code == 1 and value["results"][0]["reason"].startswith("--again: ")
    assert value["results"][0]["report"] == old and saved(cfg) == old
    assert Repo(Path(cfg["nexus_data"])).head() == before and not runtime.inputs


@pytest.mark.parametrize("printed,accepted", [(True, True), (False, True), (True, False)])
def test_cli_again_records_only_a_new_session(cfg, draft, runtime, capsys, monkeypatch, printed, accepted):
    old = {"id": "ABC123", "folder": None, "opened_at": STAMP, "writer": "cc-old", "error": None}
    seed(cfg, draft, report=old)
    runtime.sessions["[ap:ABC123]"] = ["cc-old"]
    def start(argv):
        runtime.starts.append(argv)
        runtime.sessions["[ap:ABC123]"] = ["cc-new", "cc-old"]
        import oc_receipt
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session="cc-new", socket="[ap:ABC123]", allocation="created", ignited=True))
        return 0, f"⚡ QUICK WORKER cc-new · fixture\n{rec}\n" if printed else "", ""
    monkeypatch.setattr(oc_desk, "explain_start", start, raising=False)
    def confirm(sid):
        runtime.inputs.append(sid)
        return {"sent": False, "state": "accepted" if accepted else "uncertain"}
    monkeypatch.setattr(oc_desk, "explain_first_input", confirm, raising=False)
    code, value, _, _ = cli(capsys, "explain", RID, "--again", "--json")
    assert code == (0 if accepted else 1) and saved(cfg)["writer"] == "cc-new"
    assert runtime.inputs == ["cc-new"] and "--reuse" in runtime.doors[0][0]


def test_card_error_and_failed_record_write_do_not_stop_the_next_card(
        cfg, draft, runtime, product_explain, capsys):
    seed(cfg, draft)
    seed(cfg, draft, rid="DR-20261204-101")
    real = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    class Writer:
        def submit(self, kind, key, payload, **kw):
            if RID in str(payload.get("message", "")) or payload.get("ruling_id") == RID:
                raise OSError("Cannot save the failure.")
            return real.submit(kind, key, payload, **kw)
        def complete(self, request_id, **kw):
            return real.complete(request_id, **kw)
    def pages(dock):
        if not runtime.doors:
            runtime.doors.append(("failed card",))
            raise RuntimeError("Readback failed.")
        return []
    assert product_explain(args("explain", RID, "DR-20261204-101", "--json"), cfg,
        caller_details=caller(), writer=Writer(), dock_pages=pages) == 1
    value = json.loads(capsys.readouterr().out)
    assert value["results"][0]["reason"].endswith("; not recorded: OSError: Cannot save the failure.")
    assert value["results"][0]["report"] is None and value["results"][1]["result"] == "started"
    assert "not recorded" in (Path(cfg["state_dir"]) / "desk/explain/explain.log").read_text()


@pytest.mark.parametrize("operation,state,key", H1_OPERATIONS, ids=[row[0] for row in H1_OPERATIONS])
@pytest.mark.parametrize("report_first", [False, True])
def test_production_report_merge_interleaves_with_every_h1_owner(
        cfg, runtime, product_explain, h1_merge_case, h1_interleave,
        operation, state, key, report_first, capsys):
    case = h1_merge_case
    rid = oc_desk.read_rulings(cfg)[0][1]["id"]
    def report(writer=None):
        return product_explain(args("explain", rid, "--json"), cfg, caller_details=caller(), writer=writer)
    if report_first:
        h1_interleave(report, lambda: case["apply"](operation))
    else:
        h1_interleave(lambda writer: case["apply"](operation, writer), report)
    actual = oc_desk.read_rulings(cfg)[0][1]
    expected = case["expected"](operation, state, key)
    expected["report"] = {"id": "ABC123", "folder": "reports/2026/12/ABC123", "opened_at": STAMP,
                          "writer": "ses_report1", "error": None}
    assert actual == expected


def test_two_explains_wait_on_the_same_card_and_keep_one_page(
        cfg, draft, runtime, product_explain, monkeypatch):
    seed(cfg, draft)
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
    real_flock = fcntl.flock
    def flock(fd, mode):
        if threading.current_thread().name == "second-explain" and mode == fcntl.LOCK_EX:
            waiting.set()
        return real_flock(fd, mode)
    monkeypatch.setattr(fcntl, "flock", flock)
    original = runtime.door
    def door(argv, brief, fds=()):
        entered.set()
        assert release.wait(30)
        return original(argv, brief, fds)
    monkeypatch.setattr(oc_desk, "explain_door", door)
    results, errors = [], []
    def run():
        try:
            results.append(product_explain(args("explain", RID, "--json"), cfg, caller_details=caller()))
        except BaseException as error:
            errors.append(error)
    first = threading.Thread(target=run)
    second = threading.Thread(target=run, name="second-explain")
    first.start()
    try:
        assert entered.wait(30)
        second.start()
        assert waiting.wait(30) and len(runtime.doors) == 0
    finally:
        release.set()
        first.join(30)
        if second.ident:
            second.join(30)
    assert not first.is_alive() and not second.is_alive() and not errors
    assert results == [0, 0] and len(runtime.doors) == len(runtime.starts) == len(runtime.pages) == 1


def test_card_lock_is_inherited_by_the_door_only(cfg, draft, runtime, product_explain, monkeypatch):
    seed(cfg, draft)
    original = runtime.door
    checked = []
    def door(argv, brief, fds=()):
        assert len(fds) == 1
        os.fstat(fds[0])
        lock = Path(cfg["state_dir"]) / "desk/explain" / (RID + ".lock")
        with lock.open("a") as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        checked.append(fds[0])
        return original(argv, brief, fds)
    monkeypatch.setattr(oc_desk, "explain_door", door)
    assert product_explain(args("explain", RID), cfg, caller_details=caller()) == 0
    with pytest.raises(OSError):
        os.fstat(checked[0])


def test_finish_enrolls_the_transition_and_spawns_once_with_clean_identity(
        cfg, draft, runtime, capsys, monkeypatch):
    path = seed(cfg, draft)
    directory, run = run_record(cfg, [path], enrolled=False, state="running")
    spawns = []
    monkeypatch.setattr(wake, "_SPAWN", lambda *a, **kw: spawns.append((a, kw)))
    import service_env
    monkeypatch.setattr(service_env, "child_environment",
                        lambda: ({"HOME": "/fixture"}, ["OPENCODE_SESSION_ID"]))
    ns = args("finish", "--run", run["run"], "--json")
    assert oc_desk.cmd_finish(ns, cfg, caller_details=caller()) == 0
    emitted = json.loads(capsys.readouterr().out)
    assert emitted["explain"] == {"enrolled_at": STAMP}
    assert len(spawns) == 1
    positional, kw = spawns[0]
    assert positional == (["bash", str(oc_desk.REPO / "scripts/oc.sh"), "desk", "explain"],)
    assert kw == {"env": {"HOME": "/fixture"}, "cwd": str(oc_desk.REPO), "unit_prefix": "oc-desk-explain-",
                  "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                  "start_new_session": True, "close_fds": True}
    assert oc_desk.cmd_finish(ns, cfg, caller_details=caller()) == 0 and len(spawns) == 1
    assert "done_at" not in oc_desk.read_json(directory / "run.json")["explain"]


def test_a_crunch_pause_keeps_the_run_enrolled_and_owed_and_starts_no_automatic_writer(
        cfg, draft, runtime, product_explain, capsys, monkeypatch):
    """config/claude-crunch.json's desk_reports_auto false (Dan's Claude-less days): a Desk finish enrolls its run and
    spawns nothing; the bare backlog explain waits and marks nothing done; a ruling asked for by name still writes;
    the switch gone, the owed run is taken up."""
    import claude_crunch
    path = seed(cfg, draft)
    directory, run = run_record(cfg, [path], enrolled=False, state="running")
    spawns = []
    monkeypatch.setattr(wake, "_SPAWN", lambda *a, **kw: spawns.append((a, kw)))
    monkeypatch.setattr(claude_crunch, "_read", lambda: {"desk_reports_auto": False})
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg, caller_details=caller()) == 0
    assert "automatic report paused (enrolled and owed)" in capsys.readouterr().out and not spawns
    assert oc_desk.read_json(directory / "run.json")["explain"] == {"enrolled_at": STAMP}
    log = Path(cfg["state_dir"]) / "desk/explain/explain.log"
    assert f"{run['run']} · automatic report paused" in log.read_text()
    # The bare backlog (what the finish would have spawned) waits: no page, no writer, nothing marked done.
    assert product_explain(args("explain"), cfg, caller_details=caller()) == 0
    assert "automatic Desk reports are paused (config/claude-crunch.json: desk_reports_auto false)" in capsys.readouterr().out
    code, value, _, _ = cli(capsys, "explain", "--json")
    assert code == 0 and value["results"] == [] and value["reason"] is None
    assert value["paused"].startswith("automatic Desk reports are paused")
    assert not runtime.doors and not runtime.starts
    assert "done_at" not in oc_desk.read_json(directory / "run.json")["explain"]
    # A ruling asked for by name is not automatic: it writes on the run's configured writer.
    assert product_explain(args("explain", RID), cfg, caller_details=caller()) == 0
    assert len(runtime.starts) == 1 and saved(cfg) is not None
    # The switch gone, the owed run is taken up by the backlog (its one card already has its writer).
    monkeypatch.setattr(claude_crunch, "_read", lambda: {})
    assert product_explain(args("explain"), cfg, caller_details=caller()) == 0
    assert oc_desk.read_json(directory / "run.json")["explain"]["done_at"] == STAMP
    assert len(runtime.starts) == 1


def test_old_finished_unenrolled_run_is_preserved_green_at_base(cfg, draft, runtime, monkeypatch):
    path = seed(cfg, draft)
    directory, run = run_record(cfg, [path], enrolled=False, state="finished")
    spawns = []
    monkeypatch.setattr(wake, "_SPAWN", lambda *a, **kw: spawns.append((a, kw)))
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg, caller_details=caller()) == 0
    assert "explain" not in oc_desk.read_json(directory / "run.json") and not spawns


def test_finish_with_no_dock_has_no_marker_or_spawn_preserved_green_at_base(cfg, draft, runtime, monkeypatch):
    path = seed(cfg, draft)
    cfg["desk_reports"]["dock"] = None
    directory, run = run_record(cfg, [path], enrolled=False, state="running")
    spawns = []
    monkeypatch.setattr(wake, "_SPAWN", lambda *a, **kw: spawns.append((a, kw)))
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg, caller_details=caller()) == 0
    assert "explain" not in oc_desk.read_json(directory / "run.json") and not spawns


def test_raising_spawn_is_logged_and_the_enrolled_run_is_taken_up_later(
        cfg, draft, runtime, product_explain, capsys):
    path = seed(cfg, draft)
    directory, run = run_record(cfg, [path], enrolled=False, state="running")
    def fail(*a, **kw):
        raise OSError("No detached handoff.")
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"], "--json"), cfg,
                              caller_details=caller(), spawn=fail) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["state"] == "finished" and output["explain"] == {"enrolled_at": STAMP}
    assert "OSError: No detached handoff." in (Path(cfg["state_dir"]) / "desk/explain/explain.log").read_text()
    assert product_explain(args("explain", "--json"), cfg, caller_details=caller()) == 0
    assert "done_at" in oc_desk.read_json(directory / "run.json")["explain"]


def test_write_json_concurrent_replacements_use_distinct_temp_files(tmp_path, monkeypatch):
    target = tmp_path / "run.json"
    entered, release = threading.Event(), threading.Event()
    original = os.replace
    errors = []
    def replace(source, destination):
        if threading.current_thread().name == "first-json":
            entered.set()
            assert release.wait(30)
        return original(source, destination)
    monkeypatch.setattr(os, "replace", replace)
    def first():
        try:
            oc_desk.write_json(target, {"writer": "A"})
        except BaseException as error:
            errors.append(error)
    thread = threading.Thread(target=first, name="first-json")
    thread.start()
    try:
        assert entered.wait(30)
        oc_desk.write_json(target, {"writer": "B"})
    finally:
        release.set()
        thread.join(30)
    assert not thread.is_alive() and not errors
    assert target.read_bytes() == b'{\n  "writer": "A"\n}\n'
    assert list(tmp_path.iterdir()) == [target]


def test_write_json_failed_replace_cleans_its_own_temp_file(tmp_path, monkeypatch):
    target = tmp_path / "run.json"
    def fail(*a, **kw):
        raise OSError("Replacement failed.")
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="Replacement failed"):
        oc_desk.write_json(target, {"words": "Keep spaces and café."})
    assert not list(tmp_path.iterdir())


def test_spawn_detached_custom_unit_prefix(runtime, monkeypatch):
    runs = []
    monkeypatch.setenv("INVOCATION_ID", "fixture")
    monkeypatch.setattr(wake.shutil, "which", lambda name: "/fixture/systemd-run")
    monkeypatch.setattr(wake.subprocess, "run", lambda argv, **kw: runs.append((argv, kw)))
    wake.spawn_detached(["bash", "/fixture/oc.sh", "desk", "explain"], env={}, unit_prefix="oc-desk-explain-")
    assert runs[0][0][4].startswith("--unit=oc-desk-explain-")


@pytest.mark.parametrize("lead,error,expected", [
    (True, "A stale failure.", "landed"), (False, "A failure.", "not started"), (False, None, "writing"),
])
def test_history_enriches_the_three_states_without_writing(cfg, draft, runtime, capsys, lead, error, expected):
    folder = Path(cfg["nexus_data"]) / "reports/2026/12/ABC123"
    folder.mkdir(parents=True)
    if lead:
        (folder / "lead.json").write_text('{"schema": 1, "markdown": "**The question.**"}')
    field = {"id": "ABC123", "folder": str(folder.relative_to(cfg["nexus_data"])),
             "opened_at": STAMP, "writer": "cc-test", "error": error}
    path = seed(cfg, draft, report=field)
    before = Repo(Path(cfg["nexus_data"])).head()
    assert oc_desk.cmd_history(args("history", "--id", RID, "--json"), cfg) == 0
    row = json.loads(capsys.readouterr().out)["rulings"][0]
    assert row["state"] == "active" and row["report"]["state"] == expected
    assert row["report"]["address"] == "https://fixture/r/ABC123/"
    assert row["report"].get("lead") == ("**The question.**" if lead else None)
    assert all(row["report"][key] == value for key, value in field.items())
    assert saved(cfg) == field and Repo(Path(cfg["nexus_data"])).head() == before


@pytest.mark.parametrize("sidecar", ["not JSON", "[]", '{"markdown": 1}', '{"markdown": null}'])
def test_history_landed_malformed_sidecar_omits_lead(cfg, draft, runtime, capsys, sidecar):
    folder = Path(cfg["nexus_data"]) / "reports/2026/12/ABC123"
    folder.mkdir(parents=True)
    (folder / "lead.json").write_text(sidecar)
    seed(cfg, draft, report={"id": "ABC123", "folder": None, "opened_at": STAMP, "writer": "cc-test", "error": None})
    assert oc_desk.cmd_history(args("history", "--id", RID, "--json"), cfg) == 0
    report = json.loads(capsys.readouterr().out)["rulings"][0]["report"]
    assert report["state"] == "landed" and "lead" not in report


@pytest.mark.parametrize("failure", ["sidecar_read", "folder_check", "sidecar_check", "address"])
def test_history_isolates_raising_filesystem_and_address_owners(cfg, draft, runtime, capsys, monkeypatch, failure):
    folder = Path(cfg["nexus_data"]) / "reports/2026/12/ABC123"
    folder.mkdir(parents=True)
    sidecar = folder / "lead.json"
    sidecar.write_text('{"markdown": "The lead."}')
    seed(cfg, draft, report={"id": "ABC123", "folder": str(folder), "error": "Retry later."})
    seed(cfg, draft, rid="DR-20261204-101")
    if failure == "address":
        import phone_links_server
        def address(ident):
            raise RuntimeError("Origin is unreadable.")
        monkeypatch.setattr(phone_links_server, "address", address)
    else:
        method = {"sidecar_read": "read_text", "folder_check": "is_dir", "sidecar_check": "is_file"}[failure]
        original = getattr(Path, method)
        def raising(self, *a, **kw):
            if (self == folder if failure == "folder_check" else self == sidecar):
                raise OSError("Fixture filesystem failure.")
            return original(self, *a, **kw)
        monkeypatch.setattr(Path, method, raising)
    assert oc_desk.cmd_history(args("history", "--since", "0", "--json"), cfg) == 0
    rows = json.loads(capsys.readouterr().out)["rulings"]
    report = next(row["report"] for row in rows if row["id"] == RID)
    assert len(rows) == 2
    assert report["state"] == ("not started" if failure in ("folder_check", "sidecar_check") else "landed")
    if failure == "sidecar_read":
        assert "lead" not in report
    if failure == "address":
        assert report["address"] is None


@pytest.mark.parametrize("field", [None, "an old opaque field", 12])
def test_history_no_mapping_is_byte_identical_and_read_only_preserved_green_at_base(
        cfg, draft, runtime, capsys, field):
    seed(cfg, draft, report=field)
    original = oc_desk.read_rulings(cfg)[0][1]
    before = Repo(Path(cfg["nexus_data"])).head()
    assert oc_desk.cmd_history(args("history", "--id", RID, "--json"), cfg) == 0
    assert json.loads(capsys.readouterr().out)["rulings"] == [original]
    assert Repo(Path(cfg["nexus_data"])).head() == before


def test_history_no_id_has_nullable_address(cfg, draft, runtime, capsys):
    seed(cfg, draft, report={"id": None, "folder": None, "opened_at": STAMP, "writer": None, "error": "Not opened."})
    assert oc_desk.cmd_history(args("history", "--id", RID, "--json"), cfg) == 0
    report = json.loads(capsys.readouterr().out)["rulings"][0]["report"]
    assert report["address"] is None and report["state"] == "not started" and "lead" not in report


def test_default_adapters_delegate_without_live_calls(cfg, runtime, product_explain, monkeypatch):
    # Remove the fake module adapters only after saving the real functions from the module source namespace.
    import importlib.util
    spec = importlib.util.spec_from_file_location("desk_adapter_subject", oc_desk.__file__)
    subject = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(subject)
    calls = []
    monkeypatch.setattr(subject.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)) or
                        SimpleNamespace(returncode=3, stdout="Output.", stderr="Error."))
    assert subject.explain_door(["--reuse", "[ap:ABC123]"], "A brief.", (21,)) == (3, "Output.", "Error.")
    assert calls[-1][1] == {"input": "A brief.", "capture_output": True, "text": True, "pass_fds": (21,)}
    assert calls[-1][0][:4] == ["bash", str(subject.REPO / "scripts/oc.sh"), "html", "open"]
    subject.explain_start(["bash", "/fixture/start"])
    assert calls[-1][1] == {"capture_output": True, "text": True}
    import oc_seat
    def first(sid, **kw):
        print("Suppressed owner output.")
        assert callable(kw["out"])
        return {"state": "accepted"}
    monkeypatch.setattr(oc_seat, "finish_first_input", first)
    assert subject.explain_first_input("cc-fake") == {"state": "accepted"}


def test_default_dock_read_uses_the_complete_terrain_owner(runtime, product_explain, monkeypatch):
    import importlib.util
    import oc_common
    import program_cards
    spec = importlib.util.spec_from_file_location("desk_dock_subject", oc_desk.__file__)
    subject = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(subject)
    calls = []
    class WF:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *exc):
            pass
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", WF)
    async def terrain(wf, dock):
        calls.append(dock)
        return {"id": "root"}, [{"id": "one", "name": "[ap:ABC123] 🖼️ HTML report · A"},
                                {"id": "two", "name": "An unrelated child"}]
    monkeypatch.setattr(program_cards, "_terrain", terrain)
    assert subject.explain_dock_pages("[ap:DOCK01]") == [("ABC123", "[ap:ABC123] 🖼️ HTML report · A")]
    assert calls == ["[ap:DOCK01]"]


def test_default_session_inventory_keeps_equal_time_backend_order_and_raises_unknown(
        runtime, product_explain, monkeypatch, tmp_path):
    import importlib.util
    import oc_common
    import oc_claude
    import oc_backend
    spec = importlib.util.spec_from_file_location("desk_sessions_subject", oc_desk.__file__)
    subject = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(subject)
    monkeypatch.setattr(oc_common, "oc_sessions", lambda: [
        {"id": "ses_first", "metadata": {"socket": "[ap:ABC123]"}, "time": {"created": 2000}},
        {"id": "ses_second", "metadata": {"socket": "[ap:ABC123]"}, "time": {"created": 2000}},
        {"id": "ses_other", "metadata": {"socket": "[ap:DEF456]"}, "time": {"created": 3000}}])
    monkeypatch.setattr(oc_claude, "sessions_on_socket", lambda socket: [{"id": "cc-same", "created": 2},
                                                                       {"id": "cc-newer", "created": 3}])
    assert subject.explain_socket_sessions("[ap:ABC123]") == ["cc-newer", "ses_first", "ses_second", "cc-same"]
    def no_host(socket):
        raise oc_backend.SeatError("No host.", exit_code=oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "sessions_on_socket", no_host)
    host = tmp_path / "host.sock"
    monkeypatch.setattr(oc_backend, "host_socket", lambda: host)
    assert subject.explain_socket_sessions("[ap:ABC123]") == ["ses_first", "ses_second"]
    host.touch()
    with pytest.raises(oc_backend.SeatError):
        subject.explain_socket_sessions("[ap:ABC123]")
    def bad_opencode():
        raise RuntimeError("OpenCode inventory is unknown.")
    monkeypatch.setattr(oc_common, "oc_sessions", bad_opencode)
    with pytest.raises(RuntimeError):
        subject.explain_socket_sessions("[ap:ABC123]")


@pytest.mark.parametrize("answer,accepted", [
    ({"sent": False, "state": "delivered"}, True),
    ({"sent": False, "state": "pending"}, True),
    ({"sent": False, "state": "acknowledged"}, True),
    ({"sent": False, "state": "accepted"}, True),
    ({"sent": True, "state": "missing"}, True),
    ({"sent": False, "state": "missing"}, False),
    ({"sent": False, "state": ""}, False),
])
def test_cli_first_input_uses_the_existing_owners_acceptance_rule(
        cfg, draft, runtime, capsys, monkeypatch, answer, accepted):
    seed(cfg, draft)
    monkeypatch.setattr(oc_desk, "explain_first_input", lambda sid: answer, raising=False)
    code, value, _, _ = cli(capsys, "explain", RID, "--json")
    assert code == (0 if accepted else 1)
    assert bool(saved(cfg)["error"]) is not accepted


@pytest.mark.parametrize("title,question", [("A long title " * 15, "Fallback?"), ("", ""), ("", "The fallback question")])
def test_cli_names_collapse_whitespace_and_truncate_once(cfg, draft, runtime, capsys, title, question):
    seed(cfg, draft, title=title, question=question)
    assert cli(capsys, "explain", RID, "--json")[0] == 0
    text = " ".join((title or question).split())
    expected = RID + (" · " + text if text else "")
    expected = expected[:59] + "…" if len(expected) > 60 else expected
    assert runtime.doors[0][3].strip() == expected


def test_cli_one_card_exception_is_recorded_and_the_next_card_runs(cfg, draft, runtime, capsys, monkeypatch):
    seed(cfg, draft)
    seed(cfg, draft, rid="DR-20261204-101")
    original = runtime.door
    calls = []
    def door(argv, brief, fds=()):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("A door invocation failed.")
        return original(argv, brief, fds)
    monkeypatch.setattr(oc_desk, "explain_door", door, raising=False)
    code, value, _, _ = cli(capsys, "explain", RID, "DR-20261204-101", "--json")
    assert code == 1
    assert value["results"][0]["reason"] == "OSError: A door invocation failed."
    assert value["results"][1]["result"] == "started"


def test_committed_defaults_and_user_overlay_are_the_activation_seam(tmp_path):
    root = oc_desk.REPO / "config/memory.json"
    shipped = json.loads(root.read_text())
    assert shipped["desk_reports"] == {"dock": "[ap:S1GYXQ]", "writer": "quick-opus55-xhigh", "for": ["to-dan"]}
    overlay = tmp_path / "memory.json"
    overlay.write_text('{"desk_reports": {"dock": "[ap:DOCK01]", "for": ["show_dan"]}}')
    loaded = oc_desk.config.load(root, user_path=overlay)
    assert loaded["desk_reports"] == {"dock": "[ap:DOCK01]", "writer": "quick-opus55-xhigh", "for": ["show_dan"]}
