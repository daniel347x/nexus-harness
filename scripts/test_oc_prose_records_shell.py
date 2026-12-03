"""Prose records: memory claims, Manager Ledger curation and sub-sessions, standing titles, timer labels, the
posture page, the published cockpit and the hand-over request.

Each command registers its prose through oc_common.prose_flag over read_text_source, so the file form (- for
stdin) reaches the same parser destination and the same domain writer as direct argv. The launcher tests below
prove, through real oc.sh with a quoted heredoc and a private offline transport, that Dan's $58, $0.19, backtick
and apostrophe stay literal in the stored record. No live service or live Manager state is reachable.
"""
from __future__ import annotations

import sys
import textwrap

import pytest

import oc_handoff
import oc_mem
import oc_session
import oc_standing
import oc_timer
from prose_shell_test_support import WORDS, run_prose_command


def setup_text(template: str, root) -> str:
    """Dedent a setup body and fill its two placeholders."""
    return textwrap.dedent(template).replace("«ROOT»", repr(str(root))).replace("«WORDS»", repr(WORDS))


def words_file(tmp_path):
    path = tmp_path / "words.md"
    path.write_text(WORDS + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- parser pairs

def test_claim_revoke_reason_and_the_search_text_flags_take_a_file(tmp_path):
    source = words_file(tmp_path)
    parser = oc_mem.build_parser()
    assert parser.parse_args(["claim", "revoke", "CLM-1", "--reason-file", str(source)]).reason == WORDS
    assert parser.parse_args(["claim", "revoke", "CLM-1", "--reason", "short"]).reason == "short"
    with pytest.raises(SystemExit):
        parser.parse_args(["claim", "revoke", "CLM-1"])
    with pytest.raises(SystemExit):
        parser.parse_args(["claim", "revoke", "CLM-1", "--reason", "x", "--reason-file", str(source)])
    args = parser.parse_args(["search", "the fix", "--exact-file", str(source), "--also-file", str(source)])
    assert args.exact == [WORDS] and args.also == [WORDS]
    assert parser.parse_args(["search", "the fix"]).question == "the fix"
    assert parser.parse_args(["search", "--question-file", str(source)]).question == WORDS
    assert parser.parse_args(["verify", "the words here"]).quotation == "the words here"
    assert parser.parse_args(["verify", "--quotation-file", str(source)]).quotation == WORDS
    with pytest.raises(SystemExit):
        parser.parse_args(["search"])
    with pytest.raises(SystemExit):
        parser.parse_args(["search", "the fix", "--question-file", str(source)])


def test_a_ledger_fate_keeps_its_meaningful_blank_and_its_bundle_name_pair(monkeypatch, tmp_path):
    seen = {}

    async def command(ctx, args):
        seen.clear()
        seen.update(vars(args))
        return 0

    monkeypatch.setattr(oc_session, "cmd_ledgers", command)
    blank = tmp_path / "blank.md"
    blank.write_text("", encoding="utf-8")
    source = words_file(tmp_path)
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "ledgers", "curate", "--program", "[ap:P]",
                                      "--ids", "BR-01", "--fate-file", str(blank)])
    assert oc_session.main() == 0
    assert seen["fate"] == ""
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "ledgers", "bundle", "--program", "[ap:P]",
                                      "--ids", "BR-01", "--parent", "[ap:D]",
                                      "--name-file", str(source)])
    assert oc_session.main() == 0
    assert seen["name"] == WORDS
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "ledgers", "curate", "--program", "[ap:P]",
                                      "--ids", "BR-01", "--fate", "x", "--fate-file", str(source)])
    with pytest.raises(SystemExit):
        oc_session.main()


def test_a_sub_session_topic_takes_a_file(monkeypatch, tmp_path):
    seen = {}

    async def command(ctx, args):
        seen.clear()
        seen.update(vars(args))
        return 0

    monkeypatch.setattr(oc_session, "cmd_sub", command)
    source = words_file(tmp_path)
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "sub", "--topic-file", str(source)])
    assert oc_session.main() == 0
    assert seen["topic"] == WORDS
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "sub", "--topic", "x", "--topic-file", str(source)])
    with pytest.raises(SystemExit):
        oc_session.main()


def test_a_standing_title_and_a_timer_label_are_pairs(tmp_path):
    source = words_file(tmp_path)
    with pytest.raises(SystemExit):
        oc_standing.main(["hand-over", "inbox", "--title", "x", "--title-file", str(source)])
    with pytest.raises(SystemExit):
        oc_timer.main(["1s", "--label", "x", "--label-file", str(source)])
    assert oc_handoff.parser().parse_args(["[ap:P]", "--file", "-"]).file == "-"


# ---------------------------------------------------------------- through the real launcher and a quoted heredoc

def test_the_launcher_keeps_dans_words_in_a_claim_revocation(tmp_path):
    setup = setup_text(
        """
        from pathlib import Path
        import memory.claims as claims
        from memory import formats
        from oc_export_git import Repo

        root = Path(«ROOT»)
        repo = Repo(root / "nexus-data")
        repo.init()
        claim = {"id": "CLM-20261202-001", "topic": "audits-and-findings", "kind": "rule",
                 "scope": "standing", "holds_until": None, "programs": ["[ap:31RYU5]"], "quotes": [],
                 "supersedes": [], "state": "active",
                 "written": {"by": "terminal", "at": "2026-12-02T12:00:00Z", "run": None},
                 "heading": "A claim"}
        topic = {"title": "Audits and findings", "header": "> Header.", "claims": [claim]}
        path = repo.path / "memory/claims/audits-and-findings.md"
        path.parent.mkdir(parents=True)
        path.write_text(formats.render_topic_file(topic), encoding="utf-8")
        repo.add(["memory/claims/audits-and-findings.md"])
        repo.commit("fixture")

        claims.seats.caller_category = lambda: "terminal"
        claims._ingest = lambda levels: None
        cfg = {"nexus_data": str(repo.path), "state_dir": str(root / "state"),
               "index_path": str(root / "index.sqlite3")}
        cli.config.load = lambda: cfg
        assert cli.main() == 0
        text = repo.show("memory/claims/audits-and-findings.md")
        assert «WORDS» in text, text
        """, tmp_path)
    run_prose_command(tmp_path, "mem claim revoke CLM-20261202-001 --reason-file -", setup)


MEMORY_FIXTURE = """
from pathlib import Path
from memory import store
import test_mem_claims as T

root = Path(«ROOT»)
db = store.open_index(root / "index.sqlite3")
T.add_turn(db, "h:test#«KEY»", text=«WORDS»)
db.close()
cli.config.load = lambda: {"index_path": str(root / "index.sqlite3"),
                           "state_dir": str(root / "state"),
                           "nexus_data": str(root / "nexus-data")}
assert cli.main() == 0
"""


def memory_setup(key: str, root) -> str:
    return setup_text(textwrap.dedent(MEMORY_FIXTURE.replace("«KEY»", key)), root)


def test_the_launcher_verifies_a_shell_sensitive_quotation_from_a_file(tmp_path):
    run_prose_command(tmp_path, "mem verify --quotation-file -", memory_setup("quotation", tmp_path))


def test_the_launcher_searches_a_shell_sensitive_question_from_a_file(tmp_path):
    result = run_prose_command(tmp_path, "mem search --question-file - --json --no-vectors --no-live",
                               memory_setup("search", tmp_path))
    assert WORDS in result.stdout, result.stdout


def ledger_note():
    return ("| id | type | class | destination | status |\n|---|---|---|---|---|\n"
            "| BR-01 | HARDENING | summary 1 | open in another column | open — watch |\n")


LEDGER_FAKE = """
import json

class WF:
    def __init__(self):
        self.calls = []
        self.notes = {"led1": ("[name: not editable] [ap:LED1] Ledger #prog-ledger", «LEDGER»)}
    async def __aenter__(self):
        return self
    async def __aexit__(self, *exc):
        pass
    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if (family, verb) == ("glimpse", "run"):
            return json.dumps({"rows": [
                {"uuid": "prog", "name": "[ap:PROG] Test #prog-root", "depth": 0},
                {"uuid": "led1", "name": "[ap:LED1] Ledger #prog-ledger", "depth": 1}]})
        if (family, verb) == ("node", "scry"):
            name, note = self.notes[params["root_handle"]]
            return json.dumps({"success": True, "root": {"id": params["root_handle"],
                                                         "name": name, "note": note}})
        if (family, verb) == ("node", "append_note"):
            return json.dumps({"success": True, "detail": {"appended": 1}})
        if (family, verb) == ("anchor", "point.capture"):
            return json.dumps({"success": True, "detail": {"ap_id": "NEWAP", "uuid": "u" * 8}})
        raise AssertionError((family, verb))

wf = WF()
cli.WorkflowyHTTP = lambda: wf
assert cli.main() == 0
"""


def ledger_setup(ending: str, root) -> str:
    """The fake daemon, the real CLI, and one assertion over the recorded transport."""
    body = textwrap.dedent(LEDGER_FAKE.replace("«LEDGER»", repr(ledger_note())))
    return setup_text(body + textwrap.dedent(ending), root)


def test_the_launcher_keeps_dans_words_in_a_ledger_fate(tmp_path):
    setup = ledger_setup(
        """
        texts = [call[2]["text"] for call in wf.calls if call[:2] == ("node", "append_note")]
        assert texts and «WORDS» in texts[0], texts
        """, tmp_path)
    run_prose_command(tmp_path, "session ledgers curate --program '[ap:PROG]' --ids BR-01 "
                                "--actor Manager-Session-999 --fate-file -", setup)


def test_the_launcher_keeps_dans_words_in_a_bundle_name(tmp_path):
    setup = ledger_setup(
        """
        captures = [call[2] for call in wf.calls if call[:2] == ("anchor", "point.capture")]
        assert captures and captures[0]["name"] == «WORDS», captures
        """, tmp_path)
    run_prose_command(tmp_path, "session ledgers bundle --program '[ap:PROG]' --ids BR-01 "
                                "--parent '[ap:D]' --actor Manager-Session-999 --name-file -", setup)


def test_the_launcher_keeps_dans_words_in_a_sub_session_topic(tmp_path):
    setup = setup_text(
        """
        import json

        class WF:
            def __init__(self):
                self.calls = []
            async def __aenter__(self):
                return self
            async def __aexit__(self, *exc):
                pass
            async def call(self, family, verb, params):
                self.calls.append((family, verb, params))
                if (family, verb) == ("anchor", "dock.create"):
                    return json.dumps({"success": True, "detail": {"uuid": "d" * 8}})
                if (family, verb) == ("anchor", "point.capture"):
                    return json.dumps({"success": True, "detail": {"ap_id": "PAGE01", "uuid": "u" * 8}})
                raise AssertionError((family, verb))

        wf = WF()
        cli.Workflowy = lambda: wf
        async def rows(flow, handle, include_completed=False):
            return ([{"uuid": "pdock123", "name": "Manager-Session-084", "completed": False}]
                    if handle == "rootdock" else [])
        async def container(self, flow, required=True):
            return "[ap:CONT]"
        async def pages(self, flow, include_completed=False):
            return []
        cli.rows_of = rows
        cli.Ctx.find_container = container
        cli.Ctx.pages = pages
        assert cli.main() == 0
        captured = [call[2] for call in wf.calls if call[:2] == ("anchor", "point.capture")]
        assert captured and «WORDS» in captured[0]["name"], captured
        """, tmp_path)
    run_prose_command(tmp_path, "session --root rootdock sub --parent 084 --topic-file -", setup)


def test_the_launcher_keeps_dans_words_in_a_standing_title(tmp_path):
    setup = setup_text(
        """
        import os
        os.environ["OC_ENGINE_DIR"] = «ROOT» + "/engine"
        os.environ["OC_ENGINE_SENDS"] = "off"
        from engine.seats import Seats
        before = Seats.open()
        before.hand_over("primary", to="ses_predecessor", page="[ap:OLD]", title="Manager-Session-001",
                         ending="adopted")
        assert cli.main() == 0
        holder = Seats.open().holder("primary")
        assert holder.title == «WORDS», holder
        """, tmp_path)
    run_prose_command(tmp_path, "standing hand-over primary --to ses_successor --page '[ap:NEW]' --title-file -",
                      setup)


def test_the_launcher_keeps_dans_words_in_the_predecessor_carry(tmp_path):
    setup = setup_text(
        """
        import os
        os.environ["OC_ENGINE_DIR"] = «ROOT» + "/engine"
        os.environ["OC_ENGINE_SENDS"] = "off"
        from engine.seats import handover, Seats
        Seats.open().hand_over("allocator", to="cc-11111111-1111-4111-8111-111111111111",
                               page="[ap:OLD]")
        pages = []
        class Starter:
            def pick(self, role):
                return "quick-test", "a test row"
            def template(self, role):
                return "You are {number}; page {page}; predecessor {predecessor}."
            def page(self, role, title, text):
                pages.append(text)
                return "[ap:NEW77]"
            def start(self, role, page, title, agent, *, explicit):
                return "ses_successor0002"
        handover.RealStarter = Starter
        assert cli.main() == 0
        assert pages and «WORDS» in pages[0], pages
        """, tmp_path)
    run_prose_command(tmp_path, "standing hand-over allocator --carry -", setup)


def test_the_launcher_keeps_dans_words_in_a_timer_label(tmp_path):
    result = run_prose_command(tmp_path, "timer 1s --label-file -",
                               "assert cli.main() == 0\n")
    assert WORDS in result.stdout, result.stdout


def test_the_launcher_keeps_dans_words_in_the_posture_page(tmp_path):
    setup = setup_text(
        """
        from pathlib import Path
        import usage_db_store
        usage_db_store.connect(Path(«ROOT») / "usage.sqlite").close()
        seen = {}
        def fake_build(conn, *, now, replay, queue, queue_source, queue_error, view, view_error, **kwargs):
            seen["queue"], seen["source"], seen["error"] = queue, queue_source, queue_error
            return {"queue": {"source": queue_source, "entries": len(queue["entries"]),
                              "error": queue_error, "current_page": True}}
        cli.build_posture = fake_build
        cli.read_seals = lambda now: set()
        assert cli.main() == 0
        assert seen["queue"]["entries"][0]["note"] == «WORDS», seen
        """, tmp_path)
    queue = textwrap.dedent("""\
        ```yaml
        allocator_queue:
          - program: "[ap:MDQ6N8]"
            words: seat allocator
            class: ordinary
            note: Dan's $58 and $0.19 stay literal; `printf unexpected` stays text.
        spikes: []
        ```
        """)
    run_prose_command(tmp_path, f"posture --json --db {tmp_path / 'usage.sqlite'} --queue-file - "
                                "--at 2026-11-18T05:00:19Z", setup, stdin=queue)


def test_the_launcher_keeps_dans_words_in_the_published_cockpit(tmp_path):
    setup = setup_text(
        """
        import test_oc_allocator_statements as T
        class Client(T.FakeWorkflowy):
            async def __aenter__(self):
                return self
            async def __aexit__(self, *exc):
                pass
        wf = Client({"cockpit": "Old cockpit."})
        cli.Workflowy = lambda: wf
        cli._settings = lambda configured=None: {"cockpit_node": "cockpit"}
        assert cli.main() == 0
        assert wf.notes["cockpit"] == «WORDS» + "\\n", wf.notes
        """, tmp_path)
    run_prose_command(tmp_path, "allocator_statements publish --file -", setup)


def test_the_launcher_keeps_dans_words_in_the_handover_request(tmp_path):
    setup = setup_text(
        """
        import oc_seal
        class Client:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *exc):
                pass
        oc_seal.SealClient = Client
        seen = {}
        async def plan(program, request, *, runtime):
            seen["program"], seen["request"] = program, request
            return {"outcome": "completed"}
        cli.plan_handoff = plan
        cli.render = lambda receipt: ""
        assert cli.main() == 0
        assert seen["request"]["reason"] == «WORDS», seen
        """, tmp_path)
    request = textwrap.dedent("""\
        handoff_request:
          schema_version: 1
          id: handoff-003
          session_number: 3
          occasion: handoff
          reason: Dan's $58 and $0.19 stay literal; `printf unexpected` stays text.
          stopped_at: "[ap:OLD] · The Result was recorded."
          next_step: Collect the current worker.
          next_reads: ["[ap:SPEC]"]
          waits: []
          unhandled_returns: []
          chat_only_notes: []
          tidy: {inventory: {}, keep: [], retire: []}
          report:
            summary: The parser landed.
            observed_state: in_progress
            deliverables: []
            evidence: ["[ap:OLD]"]
            direct_worker_steers: []
            allocator_lines: []
            human: Integration remains.
          tethers: []
          development_artifacts: []
          card: {progress: "~40% · Integration remains."}
        """)
    run_prose_command(tmp_path, "handoff '[ap:PROG]' --file - --dry-run", setup, stdin=request)
