"""Offline tests of the frozen state's companion side (MasterSpec [ap:NMAS6N] §4.1, §5.2-§5.4, §7.1, §8.1).

A fake daemon answers in Unit N's envelopes (Result [ap:ERJE99], NEXUS safe-archiving/unit-n @69c8335) and, for a
daemon before the restart, with today's unknown_operation envelope (NEXUS mcp_api_registry, main 0ce0e5a :1302-1308).
"""
import asyncio
import json
import os
from pathlib import Path
import subprocess

import pytest

import oc_freeze as F
from oc_archive_inventory import inventory_row

VAULT = "f0000000-0000-4000-8000-000000000000"
ROOT = "a0000000-0000-4000-8000-000000000000"
FREEZE_VERBS = {"freeze", "unfreeze", "pin", "unpin", "freeze.reaffirm", "freeze.verify", "freeze.status",
                "activity", "freeze.release", "freeze.release_revoked"}


def unknown_verb(verb):
    """make_error(family='node', operation=None, code='unknown_operation', ...) exactly as dispatch builds it."""
    return {"success": False, "operation": None,
            "error": {"code": "unknown_operation", "message": f"Unknown node operation {verb!r}.\n…",
                      "describe_hint": {"tool": "node", "verb": "describe", "detail": "index"}},
            "help": "node(verb='describe', params={'detail': 'index'})"}


class Daemon:
    """Canned replies by (family, verb); a daemon before the restart answers every freeze verb unknown_operation."""

    def __init__(self, replies=None, *, live=True):
        self.calls, self.replies, self.live = [], dict(replies or {}), live

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        if (family, verb) in self.replies:
            reply = self.replies[(family, verb)]
            return json.dumps(reply(params) if callable(reply) else reply)
        if family == "node" and verb in FREEZE_VERBS and not self.live:
            return json.dumps(unknown_verb(verb))
        raise AssertionError(f"unexpected call {family}.{verb} {params}")


def ack(operation, detail):
    """make_mutation_ack over a freeze_state result."""
    return {"success": bool(detail.get("success")), "operation": operation, "changed": True, "warnings": [],
            "detail": detail}


def ancestors(*rows):
    return {"success": True, "rows": [{"id": i, "name": n, "tags": [t for t in n.split() if t.startswith("#")],
                                       "parent_id": p} for i, n, p in rows]}


def run(coro):
    return asyncio.run(coro)


# ── the client and rule 2 (a daemon before the restart) ─────────────────────────────────────────────────────────

def test_unknown_verb_raises_freeze_unavailable_and_mark_quietly_never_fails():
    daemon = Daemon(live=False)
    with pytest.raises(F.FreezeUnavailable) as caught:
        run(F.freeze(daemon, ["[ap:AAAAAA]"], basis="write_once"))
    assert caught.value.verb == "freeze" and "no node.freeze yet" in str(caught.value)
    assert run(F.mark_quietly(daemon, "freeze", "[ap:AAAAAA]", basis="write_once")) == \
        (None, "(not frozen: the daemon has no node.freeze yet)")
    assert run(F.mark_quietly(daemon, "pin", ["[ap:B]"], reason="r")) == \
        (None, "(not pinned: the daemon has no node.pin yet)")


def test_mark_quietly_reports_a_refusal_or_failure_in_one_line():
    refused = ack("node.freeze", {"success": False, "frozen": [], "refused": [
        {"handle": "[ap:X]", "root": "x", "reason": "pinned", "detail": "a pin beats a freeze"}]})
    reply, line = run(F.mark_quietly(Daemon({("node", "freeze"): refused}), "freeze", "[ap:X]", basis="b"))
    assert reply == refused and line == "(not frozen: [ap:X]: pinned)"
    done = ack("node.freeze", {"success": True, "frozen": [{"handle": "[ap:X]", "root": "x"}], "refused": []})
    assert run(F.mark_quietly(Daemon({("node", "freeze"): done}), "freeze", "[ap:X]", basis="b")) == (done, None)

    class Broken:
        async def call(self, *args):
            raise OSError("socket closed")
    reply, line = run(F.mark_quietly(Broken(), "pin", "[ap:X]", reason="r"))
    assert reply is None and line.startswith("(not pinned: node.pin failed: socket closed")


# ── the commands print what the daemon answered ─────────────────────────────────────────────────────────────────

def plain_node(handle):
    return ancestors((VAULT, "Root", None), (ROOT, "[ap:PROGRM] Program #prog-root", VAULT),
                     ("n-" + handle, f"{handle} ⚖️ DECISION · a decision", ROOT))


def test_freeze_prints_frozen_and_refused_rows(capsys):
    detail = {"success": False, "register": "E:/state/freeze-register.jsonl",
              "frozen": [{"handle": "[ap:AAAAAA]", "root": "r1", "ap_id": "[ap:AAAAAA]", "program_root": ROOT,
                          "node_count": 4, "fingerprint": "f", "already": False,
                          "frozen_at": "2026-11-25T16:00:00.000Z", "registered": True},
                         {"handle": "[ap:BBBBBB]", "root": "r2", "already": True,
                          "frozen_at": "2026-11-20T10:00:00.000Z", "basis": "accepted"}],
              "refused": [{"handle": "[ap:CCCCCC]", "root": "r3", "reason": "pinned",
                           "detail": "a pin beats a freeze: the subtree holds the pinned page P", "pins": ["p1"]}]}
    daemon = Daemon({("node", "ancestors"): lambda p: plain_node(p["node_handle"]),
                     ("node", "freeze"): ack("node.freeze", detail)})
    args = F.parser().parse_args(["freeze", "[ap:AAAAAA]", "[ap:BBBBBB]", "[ap:CCCCCC]", "--basis",
                                  "accepted_final", "--basis-ref", "[ap:FINAL1]", "--by", "conductor"])
    assert run(F.run(args, daemon)) == 1
    sent = [c for c in daemon.calls if c[1] == "freeze"][0][2]
    assert sent == {"handles": ["[ap:AAAAAA]", "[ap:BBBBBB]", "[ap:CCCCCC]"], "basis": "accepted_final",
                    "basis_ref": "[ap:FINAL1]", "by": "conductor"}
    out = capsys.readouterr().out
    assert "❄️ frozen [ap:AAAAAA] → [ap:AAAAAA] · 4 nodes · at 2026-11-25T16:00:00.000Z" in out
    assert "❄️ frozen [ap:BBBBBB] → r2 (already frozen)" in out
    assert "⛔ refused [ap:CCCCCC]: pinned: a pin beats a freeze: the subtree holds the pinned page P (p1)" in out


@pytest.mark.parametrize("name", ["[ap:WNOTES] 📁 Working notes · Program #wfy-ns--local",
                                  "📁 Working notes · U21 · the scope's notes",
                                  "[ap:DOCPTR] 📚 Doctrine pointers · Program"])
def test_freeze_refuses_a_program_placement_before_calling_the_daemon(capsys, name):
    daemon = Daemon({("node", "ancestors"): ancestors((VAULT, "Root", None),
                                                      (ROOT, "[ap:PROGRM] Program #prog-root", VAULT),
                                                      ("wn", name, ROOT))})
    args = F.parser().parse_args(["freeze", "[ap:WNOTES]", "--basis", "backfill"])
    assert run(F.run(args, daemon)) == 1
    assert not [c for c in daemon.calls if c[1] == "freeze"]
    assert "placement: a program's" in capsys.readouterr().out


def test_a_working_notes_title_below_the_root_is_no_placement():
    daemon = Daemon({("node", "ancestors"): ancestors((VAULT, "Root", None), (ROOT, "Program #prog-root", VAULT),
                                                      ("u", "📁 Unit A", ROOT), ("wn", "📁 Working notes", "u"))})
    assert run(F.placement(daemon, "wn")) is None


def test_unfreeze_pin_unpin_and_release_print_the_answers(capsys):
    daemon = Daemon({
        ("node", "unfreeze"): ack("node.unfreeze", {"success": False, "thawed": [
            {"handle": "[ap:AAAAAA]", "root": "r1", "mark_removed": True, "thawed_at": "t", "registered": True}],
            "refused": [{"handle": "[ap:INSIDE]", "root": "i", "reason": "not_frozen_root",
                         "detail": "this node carries no freeze mark: it is inside the frozen page R",
                         "frozen_roots": ["r9"]}]}),
        ("node", "pin"): ack("node.pin", {"success": True, "pinned": [{"handle": "[ap:P]", "node": "p", "already": False}],
                                          "refused": []}),
        ("node", "unpin"): ack("node.unpin", {"success": True, "unpinned": [{"handle": "[ap:P]", "node": "p",
                                                                             "already": True}], "refused": []}),
        ("node", "freeze.release"): {"operation": "node.freeze.release", "success": True, "event": "release",
                                     "program": ROOT, "at": "2026-11-25T17:00:00.000Z",
                                     "release": {"released": True}},
    })
    assert run(F.run(F.parser().parse_args(["unfreeze", "[ap:AAAAAA]", "[ap:INSIDE]", "--reason", "continues",
                                            "--by", "w"]), daemon)) == 1
    assert run(F.run(F.parser().parse_args(["pin", "[ap:P]", "--reason", "resumes", "--by", "c"]), daemon)) == 0
    assert run(F.run(F.parser().parse_args(["unpin", "[ap:P]", "--reason", "done", "--by", "c"]), daemon)) == 0
    assert run(F.run(F.parser().parse_args(["release", "[ap:PROGRM]", "--by", "Dan", "--reason", "parked"]),
                     daemon)) == 0
    out = capsys.readouterr().out
    assert "💧 unfrozen [ap:AAAAAA] → r1" in out
    assert "⛔ refused [ap:INSIDE]: not_frozen_root: this node carries no freeze mark: it is inside the frozen page R (r9)" in out
    assert "📌 pinned [ap:P] → p" in out and "unpinned [ap:P] → p (already)" in out
    assert "📝 release recorded for " + ROOT in out
    assert daemon.calls[-1] == ("node", "freeze.release", {"program": "[ap:PROGRM]", "by": "Dan", "reason": "parked"})


def test_a_command_on_a_daemon_without_the_verbs_says_so_and_changes_nothing(monkeypatch, capsys):
    daemon = Daemon(live=False)

    class Context:
        async def __aenter__(self):
            return daemon

        async def __aexit__(self, *args):
            pass
    import oc_common
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", Context)
    assert F.main(["unfreeze", "[ap:AAAAAA]", "--reason", "continues", "--by", "w"]) == 1
    err = capsys.readouterr().err
    assert "the daemon has no node.unfreeze yet" in err and "nothing was changed" in err
    assert daemon.calls == [("node", "unfreeze", {"handles": ["[ap:AAAAAA]"], "reason": "continues", "by": "w"})]


@pytest.mark.parametrize("via", ["app:desktop", "app:phone"])
@pytest.mark.parametrize("revoke", [False, True])
def test_release_json_uses_the_seal_reply_and_stamps_dans_device(via, revoke, capsys):
    verb = "freeze.release_revoked" if revoke else "freeze.release"
    daemon = Daemon({("node", verb): {"success": True, "event": "release_revoked" if revoke else "release",
                                     "program": ROOT, "at": "2026-12-01T09:00:00Z", "release": {}}})
    args = F.parser().parse_args(["release", "PROGRM", "--by", "Dan", "--via", via, "--reason",
                                  "pressed Release in the Manager App", "--json"] + (["--revoke"] if revoke else []))
    assert run(F.run(args, daemon)) == 0
    out, err = capsys.readouterr()
    assert len(out.splitlines()) == 1
    answer = json.loads(out)
    assert answer["ok"] is True and answer["refusal"] is None and answer["via"] == via
    assert answer["action"] == ("release_revoke" if revoke else "release")
    assert answer["core"] == "PROGRM" and answer["star"] is None
    assert "Release" in answer["message"] and "Release" in err
    assert daemon.calls == [("node", verb, {"program": "[ap:PROGRM]", "by": "Dan via " + via,
                                           "reason": "pressed Release in the Manager App"})]


@pytest.mark.parametrize("failure,cls", [("unknown", "unavailable"), ("account", "account"),
                                        ("refusal", "transient"), ("lost", "uncertain"), ("malformed", "uncertain")])
def test_release_json_refuses_without_a_traceback(failure, cls, capsys):
    class Broken(Daemon):
        async def call(self, family, verb, params=None):
            if failure == "lost":
                raise OSError("connection closed before the reply")
            if failure == "malformed":
                return "not JSON"
            return await super().call(family, verb, params)

    daemon = Broken({("node", "freeze.release"): {"success": False, "error": {
        "code": "account_write_blocked" if failure == "account" else "freeze_register_unavailable",
        "message": "Account writes are blocked WFB(3)" if failure == "account" else "register unavailable"}}},
        live=failure != "unknown")
    if failure == "unknown":
        daemon.replies.clear()
    args = F.parser().parse_args(["release", "[ap:PROGRM]", "--by", "Dan", "--reason", "parked", "--json"])
    assert run(F.run(args, daemon)) == 1
    out, err = capsys.readouterr()
    answer = json.loads(out)
    assert len(out.splitlines()) == 1 and answer["ok"] is False
    assert answer["refusal"]["class"] == cls and answer["message"]
    assert "Traceback" not in out + err


def test_release_json_main_redirects_client_noise_and_reports_connection_failure(monkeypatch, capsys):
    import oc_common

    class Context:
        async def __aenter__(self):
            print("client connection transcript")
            raise OSError("daemon unavailable")

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", Context)
    assert F.main(["release", "[ap:PROGRM]", "--by", "Dan", "--reason", "parked", "--json"]) == 1
    out, err = capsys.readouterr()
    assert len(out.splitlines()) == 1 and json.loads(out)["refusal"]["class"] == "uncertain"
    assert "client connection transcript" in err and "Traceback" not in out + err


def test_oc_sh_routes_the_six_names_to_oc_freeze(tmp_path):
    from test_published_source_fixture import write_bound_snapshot_manifest

    here = Path(F.__file__).resolve().parent
    snap = tmp_path / "snap"
    scripts = snap / "scripts"
    scripts.mkdir(parents=True)
    write_bound_snapshot_manifest(snap)
    (scripts / "oc.sh").write_text((here / "oc.sh").read_text(encoding="utf-8"), encoding="utf-8")
    (scripts / "_oc_cli_run.py").write_text((here / "_oc_cli_run.py").read_text(encoding="utf-8"), encoding="utf-8")
    (scripts / "_oc_wsl_env.sh").write_text("PY=python3\n", encoding="utf-8")
    (scripts / "oc_freeze.py").write_text("import sys, json\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    for name in ("freeze", "unfreeze", "frozen", "pin", "unpin", "release"):
        done = subprocess.run(["bash", str(scripts / "oc.sh"), name, "[ap:X]", "--reason", "r"],
                              capture_output=True, text=True, timeout=30, env={**os.environ, "OC_PY": "python3"})
        assert json.loads(done.stdout) == [name, "[ap:X]", "--reason", "r"], done.stderr
    listing = subprocess.run(["bash", str(scripts / "oc.sh")], capture_output=True, text=True, timeout=30)
    assert "freeze also answers as: unfreeze, frozen, pin, unpin, release" in listing.stdout


# ── control records and the work-day reader (§5.2-§5.4) ────────────────────────────────────────────────────────

def T(text):
    return F._epoch(text)


def program_rows():
    def row(identifier, name, parent, created=None, note=""):
        return inventory_row({"id": identifier, "name": name, "note": note, "parent_id": parent,
                              "createdAt": created})
    return [
        row(ROOT, "[ap:PROGRM] 🧊 PROGRAM · P #prog-root", VAULT),
        row("state", "[ap:STATE1] ⚙️ ConductorState · v3", ROOT, note="```yaml\nconductor_state:\n  stage: x\n```"),
        row("hist", "⚙️ ConductorState · history", "state"),
        row("stage", "[ap:STAGE1] ⚙️ StageConfiguration · P · rev 1", ROOT),
        row("dev", "[ap:DEVART] 🧹 Development artifacts · P", ROOT),
        row("report", "[ap:REPORT] Conductor Report · 001 #prog-report--expand", ROOT),
        row("wn", "[ap:WNOTES] 📁 Working notes · P #wfy-ns--local", ROOT),
        row("sock", "[ap:SOCKET] ⚡ job", "wn", created=T("2026-11-24T15:00:00Z")),
        row("qa", "[ap:QANDA1] 💬 Q&A · a question #prog-steer--expand", "sock", created=T("2026-11-24T16:00:00Z")),
        row("dec", "[ap:DECIDE] ⚖️ DECISION · done #frozen", ROOT),
        row("deckid", "a child of the decision", "dec"),
    ]


def line(t, kind, *, target=None, parent=None, ancestors=(), verb="node.edit", outcome="accepted", tags=None,
         parent_ancestors=None):
    out = {"t": t, "verb": verb, "seam": verb, "kind": kind, "outcome": outcome, "target": target,
           "parent": parent, "ancestors": list(ancestors), "tags": tags, "caller": None, "v": 1}
    if parent_ancestors is not None:
        out["parent_ancestors"] = list(parent_ancestors)
    return out


FROZEN = [{"root": "dec", "status": "frozen", "frozen_at": "2026-11-20T12:00:00.000Z"}]


@pytest.mark.parametrize("entry, reason", [
    (line("2026-11-24T15:00:00Z", "edit", target="state", ancestors=[VAULT, ROOT, "state"]), "control"),
    (line("2026-11-24T15:00:00Z", "edit", target="hist", ancestors=[VAULT, ROOT, "state", "hist"]), "control"),
    (line("2026-11-24T15:00:00Z", "edit", target="stage", ancestors=[VAULT, ROOT, "stage"]), "control"),
    (line("2026-11-24T15:00:00Z", "edit", target="dev", ancestors=[VAULT, ROOT, "dev"]), "control"),
    (line("2026-11-24T15:00:00Z", "edit", target="report", ancestors=[VAULT, ROOT, "report"]), "control"),
    (line("2026-11-24T15:00:00Z", "edit", target="wn", ancestors=[VAULT, ROOT, "wn"], tags=[]), "control"),
    (line("2026-11-24T16:00:30Z", "create", parent="sock", ancestors=[VAULT, ROOT, "wn", "sock"],
          verb="anchor.point.capture"), "steer"),
    (line("2026-11-24T17:00:00Z", "edit", target="qa", ancestors=[VAULT, ROOT, "wn", "sock", "qa"],
          tags=["prog-steer--expand"]), "steer"),
    (line("2026-11-24T17:00:00Z", "edit", target=ROOT, ancestors=[VAULT, ROOT]), "program_root"),
    (line("2026-11-24T17:00:00Z", "move", target=ROOT, ancestors=[VAULT, ROOT], verb="node.move",
          parent_ancestors=[VAULT, "other"]), "program_root"),
    (line("2026-11-24T17:00:00Z", "tags", target="sock", ancestors=[VAULT, ROOT, "wn", "sock"], verb="node.freeze",
          tags=["frozen"]), "freeze_family"),
    (line("2026-11-24T17:00:00Z", "move", target="dec", ancestors=[VAULT, ROOT, "dec"], verb="node.move",
          tags=["frozen"], parent_ancestors=[VAULT, "earlier"]), "frozen_root_moved"),
    (line("2026-11-24T17:00:00Z", "complete", target="deckid", ancestors=[VAULT, ROOT, "dec", "deckid"],
          verb="workflowy_complete_node", tags=[]), "frozen_page"),
    (line("2026-11-24T17:00:00Z", "edit", target="sock", ancestors=[VAULT, ROOT, "wn", "sock"],
          outcome="refused"), "not_accepted"),
    (line("2026-11-24T17:00:00Z", "create", parent="sock", ancestors=[VAULT, ROOT, "wn", "sock"]), "unknown"),
    (line("2026-11-24T17:00:00Z", "delete", target="gone", ancestors=[VAULT, ROOT, "wn", "gone"],
          verb="node.delete"), "delete"),
    (line("2026-11-24T17:00:00Z", "edit", target="gone", ancestors=[VAULT, ROOT, "wn", "gone"]), "unknown"),
    (line("2026-11-24T17:00:00Z", "edit", target="sock", ancestors=[VAULT, ROOT, "wn", "sock"], tags=[]), None),
    (line("2026-11-24T15:00:20Z", "create", parent="wn", ancestors=[VAULT, ROOT, "wn"]), None),
])
def test_each_journal_line_is_classified_as_section_5_2_says(entry, reason):
    facts = F._Facts(program_rows(), ROOT, FROZEN, "frozen")
    assert F.line_reason(entry, facts) == reason


def test_control_records_cover_fixtures_stage_configuration_development_artifacts_and_reports():
    control = F.control_records(program_rows(), ROOT)
    assert control == {"state": "subtree", "stage": "subtree", "dev": "subtree", "report": "subtree",
                       "wn": "connective"}


def test_work_days_are_calendar_days_in_the_zone_with_a_work_write():
    lines = [
        line("2026-11-24T03:30:00Z", "edit", target="sock", ancestors=[VAULT, ROOT, "wn", "sock"], tags=[]),
        line("2026-11-24T15:00:20Z", "create", parent="wn", ancestors=[VAULT, ROOT, "wn"]),
        line("2026-11-25T15:00:00Z", "edit", target="state", ancestors=[VAULT, ROOT, "state"]),
        line("2026-11-24T16:00:30Z", "create", parent="sock", ancestors=[VAULT, ROOT, "wn", "sock"]),
    ]
    got = F.work_days(lines, program_rows(), ROOT, zone="America/New_York", frozen_roots=FROZEN)
    assert got == {"days": ["2026-11-23", "2026-11-24"], "counted": 2, "excluded": {"control": 1, "steer": 1},
                   "lines": 4, "last": F._epoch("2026-11-24T15:00:20Z"), "last_unknown": None, "untimed": 0}


def test_the_window_counts_complete_work_days_after_the_freeze_day_and_never_today():
    days = ["2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25"]
    frozen = T("2026-11-22T16:00:00Z")
    assert F.waited(frozen, days, zone="America/New_York", now=T("2026-11-25T18:00:00Z")) == 2
    assert F.waited(frozen, [], zone="America/New_York", now=T("2026-11-30T18:00:00Z")) == 0
    # 01:00Z on the 23rd is still the 22nd in New York: the freeze day itself.
    assert F.waited(T("2026-11-23T01:00:00Z"), days, zone="America/New_York", now=T("2026-11-25T18:00:00Z")) == 2


def test_frozen_lists_each_root_with_the_work_days_it_has_waited(monkeypatch, capsys):
    rows = program_rows()

    async def read_rows(wf, program):
        return rows[0], rows
    monkeypatch.setattr(F, "read_rows", read_rows)
    status = {"operation": "node.freeze.status", "success": True,
              "settings": {"freeze_tag": "frozen", "pin_tag": "pinned"},
              "register": {"path": "E:/state/freeze-register.jsonl", "readable": True, "events": 3, "malformed": 0},
              "journal": {"path": "E:/state/activity-2026-11.jsonl", "exists": True}, "node": ROOT,
              "frozen_roots": [{"root": "dec", "handle": "[ap:DECIDE]", "title": "⚖️ DECISION · done", "marked": True,
                                "registered": True, "status": "frozen", "frozen_at": "2026-11-22T16:00:00.000Z",
                                "basis": "accepted", "basis_ref": "[ap:FINAL1]", "by": "conductor",
                                "program_root": ROOT, "contested": False, "contest": None}],
              "registered_without_mark": [], "enclosing_frozen_roots": [],
              "pins": [{"node": "sock", "handle": "[ap:SOCKET]", "title": "⚡ job"}], "release": None}
    work = [line("2026-11-23T15:00:00Z", "edit", target="sock", ancestors=[VAULT, ROOT, "wn", "sock"], tags=[]),
            line("2026-11-24T15:00:00Z", "edit", target="state", ancestors=[VAULT, ROOT, "state"])]
    daemon = Daemon({("node", "freeze.status"): status,
                     ("node", "activity"): {"operation": "node.activity", "success": True, "program": ROOT,
                                            "journal": "E:/state", "files": ["activity-2026-11.jsonl"],
                                            "count": 2, "truncated": 0, "malformed": 0, "lines": work}})
    data = run(F.frozen_report(daemon, "[ap:PROGRM]", now=T("2026-11-25T18:00:00Z")))
    assert [r["waited"] for r in data["roots"]] == [1] and data["problems"] == []
    assert ("node", "activity", {"program": "[ap:PROGRM]", "since": "2026-11-21T16:00:00Z",
                                 "limit": F.ACTIVITY_LIMIT}) in daemon.calls
    F.print_frozen(data)
    out = capsys.readouterr().out
    assert "[ap:DECIDE] ⚖️ DECISION · done · frozen 2026-11-22 11:00 (accepted, by conductor, ref [ap:FINAL1])" \
           " · waited 1/2 work days" in out
    assert "📌 [ap:SOCKET] ⚡ job" in out and "work days: 2026-11-23" in out and "control 1" in out


def test_an_unreadable_register_or_journal_is_a_named_problem():
    status = {"success": True, "register": {"path": "E:/r", "readable": False}, "frozen_roots": [
        {"root": "dec", "status": "frozen", "frozen_at": "2026-11-22T16:00:00.000Z"}],
              "registered_without_mark": [], "pins": [], "release": None, "settings": {}}
    daemon = Daemon({("node", "freeze.status"): status,
                     ("node", "activity"): {"success": True, "journal": None, "lines": [], "truncated": 5,
                                            "malformed": 2}})
    facts = run(F.program_facts(daemon, "[ap:PROGRM]", program_rows(), ROOT))
    assert facts["readable"] is False
    assert facts["problems"] == ["register unreadable: E:/r", "journal unavailable: the daemon has no archive folder",
                                 "journal truncated: the oldest 5 lines were not read",
                                 "journal: 2 malformed lines skipped"]


def test_program_facts_reads_journal_from_earlier_of_standing_release_and_earliest_freeze():
    status = {"success": True, "register": {"path": "E:/r", "readable": True}, "frozen_roots": [
        {"root": "dec", "status": "frozen", "frozen_at": "2026-11-22T16:00:00.000Z"}],
              "registered_without_mark": [], "pins": [],
              "release": {"released": True, "at": "2026-11-18T12:00:00.000Z", "by": "Dan"}, "settings": {}}
    daemon = Daemon({("node", "freeze.status"): status,
                     ("node", "activity"): {"success": True, "journal": "E:/state", "lines": [], "truncated": 0,
                                            "malformed": 0}})
    run(F.program_facts(daemon, "[ap:PROGRM]", program_rows(), ROOT))
    assert ("node", "activity", {"program": "[ap:PROGRM]", "since": "2026-11-17T12:00:00Z",
                                 "limit": F.ACTIVITY_LIMIT}) in daemon.calls
    status["release"] = {"released": False, "at": "2026-11-18T12:00:00.000Z", "by": "Dan"}
    daemon.calls.clear()
    run(F.program_facts(daemon, "[ap:PROGRM]", program_rows(), ROOT))
    assert ("node", "activity", {"program": "[ap:PROGRM]", "since": "2026-11-21T16:00:00Z",
                                 "limit": F.ACTIVITY_LIMIT}) in daemon.calls


def test_print_frozen_dedups_ap_id_caps_ripe_shows_anomalies_and_supports_all():
    def mk(i, waited, *, contested=False):
        ap = f"[ap:F{i:05d}]"
        return {"root": f"r{i}", "handle": ap, "title": f"{ap} Steer page {i}", "marked": True, "registered": True,
                "status": "frozen", "frozen_at": f"2026-12-01T00:{i:02d}:00.000Z", "basis": "write_once",
                "basis_ref": ap, "by": "oc.sh steer", "contested": contested,
                "contest": {"event": "hand_edit", "at": "2026-12-05", "verb": ""} if contested else None,
                "waited": waited, "window": 2}

    roots = ([mk(0, 1, contested=True)] + [mk(i, 3) for i in range(1, 26)] + [mk(i, 1) for i in range(30, 34)])
    data = {"program": "[ap:PROGRM]", "title": "P", "root": ROOT,
            "settings": {"day_zone": "America/New_York", "window_work_days": 2},
            "roots": roots, "pins": [], "release": None,
            "work": {"days": ["2026-12-06"], "lines": 10, "counted": 2, "excluded": {}}, "problems": []}
    lines = []
    F.print_frozen(data, out=lines.append)
    out = "\n".join(lines)
    assert "30 total · 25 ripe (≥2 work days) · 4 waiting (4 at 1/2) · 1 need attention" in out
    assert "[ap:F00000] [ap:F00000]" not in out
    assert "[ap:F00000] Steer page 0" in out and "contested (" in out
    assert "ref [ap:F00001]" not in out  # self-ref omitted
    assert "+5 more ripe roots · --all" in out
    assert "+4 more waiting roots · --all" in out
    assert "[ap:F00025]" not in out and "[ap:F00030]" not in out

    all_lines = []
    F.print_frozen(data, out=all_lines.append, show_all=True)
    all_out = "\n".join(all_lines)
    assert "[ap:F00025]" in all_out and "[ap:F00033]" in all_out and "+5 more ripe" not in all_out


def test_read_rows_suppresses_scry_cleanup_and_keystone_id_noise_but_keeps_real_warnings(monkeypatch, capsys):
    import oc_archive_cut
    import oc_archive_inventory

    async def fake_scry(wf, program):
        print("WARN: keystone identification: 0 new byte-identical matches; nothing deleted")
        print("KEYSTONE: /tmp/foo (reply: C:\\foo)")
        print("CLEANUP: removed 39739338 B (scry 39739338 B; keystones 0 B)")
        print("WARN: scry cleanup failed: /tmp/x: PermissionError")
        return {"root": {"id": ROOT, "name": "P"}}, None, None

    monkeypatch.setattr(oc_archive_cut, "scry_source", fake_scry)
    monkeypatch.setattr(oc_archive_inventory, "inventory_from_scry",
                        lambda reply, tags=None, terrain=None: {"root": {"id": ROOT}, "rows": []})
    root, rows = run(F.read_rows(None, "[ap:PROGRM]"))
    assert root == {"id": ROOT} and rows == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "keystone identification" not in captured.err and "CLEANUP:" not in captured.err
    assert "WARN: scry cleanup failed: /tmp/x: PermissionError" in captured.err

