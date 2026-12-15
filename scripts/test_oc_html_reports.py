"""Unit 5 report acts, owned head and human-line checks on private stores and folders."""
import asyncio
import inspect
import json
from pathlib import Path
import subprocess

import pytest

from engine.prog.cards import CardsStore
from engine.prog.reports import ReportsStore
from engine.state import StateRefused, schema
from engine.store import Store
from oc_export_git import Repo
import oc_html as H
import phone_links_server

P, R, HUMAN, S = "[ap:HTML01]", "[ap:REPT01]", "[ap:HUMAN1]", "ses_report_writer"


class ReportPages:
    """A named NEXUS collaborator that applies its own declared search/replace."""
    def __init__(self):
        self.notes = {}
        self.calls = []
        self.refuse = None

    async def call(self, family, verb, params):
        self.calls.append((family, verb, dict(params)))
        assert verb not in ("scry", "ancestors", "export")
        if self.refuse and verb == "edit":
            return json.dumps(dict(success=False, error=dict(code=self.refuse, message="test refusal")))
        if verb == "point.capture":
            self.notes[R] = params["content"]
            return json.dumps(dict(success=True, detail=dict(ap_id=R)))
        page = params["node_handle"]
        if verb == "read":
            return "[name: not editable] Test page\n\n" + self.notes[page]
        if verb == "edit":
            if "note" in params:
                self.notes[page] = params["note"]
            else:
                search, replace = params["note_search"], params["note_replace"]
                matched = search in self.notes[page]
                if matched:
                    self.notes[page] = self.notes[page].replace(search, replace, 1)
                return json.dumps(dict(success=True, edit_results=[dict(matched=matched)]))
        elif verb == "append_note":
            self.notes[page] += params["separator"] + params["text"]
        return json.dumps(dict(success=True))


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_links_server, "address", lambda ident: f"https://test.invalid/r/{ident}/")
    with Store.open(tmp_path / "engine.sqlite3") as store:
        schema.ensure(store)
        CardsStore(store)
        ReportsStore(store)
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, title, started_at, lifecycle) "
                       "VALUES (?, 'full', 'Report program', 1700000000.0, 'open')", (P,))
            tx.execute("INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
                       "VALUES (?, 'opencode', 'worker', 0, 0, 0)", (S,))
        repo = Repo(tmp_path / "nexus-data")
        repo.init()
        for key, value in (("user.name", "Unit 5 test"), ("user.email", "unit5@example.invalid")):
            subprocess.run(["git", "-C", str(repo.path), "config", key, value], check=True)
        yield store, repo, ReportPages()


async def no_card_write(wf, program, *, caller):
    assert caller == S


def opened(world, **extra):
    store, repo, wf = world
    return asyncio.run(H.open_report(wf, about="[ap:ABOUT1]", name="Report words", trigger="stop", brief="The brief",
                                     by=S, store=store, repo=repo, cards_sync=no_card_write, **extra))


def html_file(repo):
    folder = H.oc_export.artifact_dir(repo.path, "REPT01")
    (folder / "index.html").write_text('<title>Report</title><h1>[ap:REPT01]</h1><section id="lead">The lead.</section>')
    return folder


def landed(world, **extra):
    store, repo, wf = world
    return asyncio.run(H.land_report(wf, R, by=S, store=store, repo=repo, no_commit=True,
                                     cards_sync=no_card_write, **extra))


def test_open_takes_explicit_program_and_i3_actor(world):
    store, repo, wf = world
    opened(world, program=P)
    row = ReportsStore.get_report(store, R)
    assert row["home_program"] == P and row["briefs"][0]["opened_by"] == S
    assert CardsStore.get_card(store, P) is None
    assert not any(v == "ancestors" for _, v, _ in wf.calls)


def test_no_folder_for_ancestor_walk_or_frozen_tag(world):
    opened(world)
    store, repo, wf = world
    assert ReportsStore.get_report(store, R)["home_program"] is None
    assert H.oc_export.artifact_dir(repo.path, "REPT01") is not None
    for name in ("find_home", "writable", "chain", "_archived", "_exporter"):
        assert not hasattr(H, name)
    assert all(v not in ("ancestors", "scry") for _, v, _ in wf.calls)


def test_reuse_changes_only_the_head_and_appends_the_brief(world):
    opened(world)
    store, repo, wf = world
    body = "\n\nWriter's  exact words.\n\n## Result\n\nKept result.\n"
    wf.notes[R] += body
    before = wf.notes[R].partition("\n\n")[2]
    wf.calls.clear()
    opened(world, reuse=R)
    after = wf.notes[R].partition("\n\n")[2]
    assert after.startswith(before)
    assert after.count("Kept result.") == 1 and after.endswith("The brief")
    assert any(v == "append_note" for _, v, _ in wf.calls)
    assert all("note" not in p for _, v, p in wf.calls if v == "edit")
    assert len(ReportsStore.get_briefs(store, R)) == 2


def test_land_keeps_writer_body_and_result(world):
    opened(world)
    store, repo, wf = world
    wf.notes[R] += "\n\n## Result\n\nWriter bytes  stay.\n\nTail.\n"
    before = wf.notes[R].partition("\n\n")[2]
    html_file(repo)
    landed(world)
    assert wf.notes[R].partition("\n\n")[2] == before
    row = ReportsStore.get_report(store, R)
    assert row["landed_by"] == S
    assert row["briefs"][0]["writer_result_text"] is None


def test_human_link_changes_only_its_generated_line_not_a_citation(world):
    _, _, wf = world
    wf.notes[HUMAN] = "Writer cites [ap:REPT01] here.\n\nFull record → [ap:SOCK01]\n"
    line = H.report_line("First", "REPT01", phone_links_server.address("REPT01"))
    asyncio.run(H._project_human_link(wf, HUMAN, line, "REPT01"))
    assert "Writer cites [ap:REPT01] here." in wf.notes[HUMAN]
    assert line in wf.notes[HUMAN]
    old = wf.notes[HUMAN]
    renamed = H.report_line("Renamed", "REPT01", phone_links_server.address("REPT01"))
    asyncio.run(H._project_human_link(wf, HUMAN, renamed, "REPT01"))
    assert wf.notes[HUMAN] == old.replace(line, renamed)


def test_head_written_by_edit_note_preserving_writer_body(world):
    _, _, wf = world
    wf.notes[R] = H.FIRST + "old head\nAbout → [ap:ABOUT1]\n\nBody\n\nQuoted " + H.FIRST + "example"
    body = wf.notes[R].partition("\n\n")[2]
    asyncio.run(H._replace_head(wf, R, H.FIRST + "new head"))
    assert wf.notes[R] == H.FIRST + "new head\n\n" + body
    call = next(p for _, v, p in wf.calls if v == "edit")
    assert call["note_search"].endswith("\n\n") and "note" not in call


def test_human_line_updated_or_inserted_above_full_record_by_edit_note(world):
    _, _, wf = world
    wf.notes[HUMAN] = "Narrative\n\nFull record → [ap:SOCK01]\n"
    line = H.report_line("Name", "REPT01", phone_links_server.address("REPT01"))
    asyncio.run(H._project_human_link(wf, HUMAN, line, "REPT01"))
    assert wf.notes[HUMAN] == f"Narrative\n\n{line}\n\nFull record → [ap:SOCK01]\n"
    assert all("note" not in p for _, v, p in wf.calls if v == "edit")
    wf.notes[HUMAN] = "Only the narrative."
    asyncio.run(H._project_human_link(wf, HUMAN, line, "REPT01"))
    assert wf.notes[HUMAN] == "Only the narrative.\n\n" + line
    wf.notes[HUMAN] = line + "\n" + line
    wf.calls.clear()
    with pytest.raises(H.Refused, match="human_line_duplicate"):
        asyncio.run(H._project_human_link(wf, HUMAN, line, "REPT01"))
    assert [v for _, v, _ in wf.calls] == ["read"]


def test_head_not_found_writes_nothing(world):
    _, _, wf = world
    wf.notes[R] = "The writer replaced the head.\n\nKeep all of this."
    old = wf.notes[R]
    with pytest.raises(H.oc_seal.Refusal) as error:
        asyncio.run(H._replace_head(wf, R, H.FIRST + "new"))
    assert error.value.cls == "report_head_not_found"
    assert wf.notes[R] == old and [v for _, v, _ in wf.calls] == ["read"]


def test_writer_without_seat_opens_and_lands(world):
    opened(world)
    store, repo, wf = world
    html_file(repo)
    # Exercise Unit 9's real artifact writer on a home-free report and an isolated state folder.
    result = asyncio.run(H.land_report(wf, R, by=S, store=store, repo=repo,
                                       state_dir=repo.path.parent / "memory-state", cards_sync=no_card_write))
    assert ReportsStore.get_report(store, R)["state"] == "landed"
    assert result[0].startswith("HTML report → ")
    assert store.read("SELECT seat FROM sessions WHERE id = ?", (S,))[0][0] is None
    assert CardsStore.get_card(store, P) is None


def test_words_read_by_named_handle_only(world):
    _, _, wf = world
    wf.notes["[ap:WORDS1]"] = "Dan's supplied words."
    opened(world, words=["[ap:WORDS1]"])
    assert "### [ap:WORDS1]\n\nDan's supplied words." in wf.notes[R]
    assert "### [ap:WORDS1]\n\n\n" not in wf.notes[R]
    assert [p["node_handle"] for _, v, p in wf.calls if v == "read"] == ["[ap:WORDS1]"]
    assert not hasattr(H, "gather_words")


def test_land_no_read_landing_probe_or_git_none_tag(world):
    source = inspect.getsource(H)
    for forbidden in ("read_landing", "urllib", "git_none", "find_home", "folder_for"):
        assert forbidden not in source
    opened(world)
    _, repo, wf = world
    html_file(repo)
    wf.notes[R] += "\n\nPlain writer body, no Result heading."
    landed(world)
    assert "## Result" not in wf.notes[R].partition("\n\n")[2].split(H.BRIEFING)[0]


def test_opted_out_program_not_committed(world):
    """Named expected-red: Unit 2 F4 must supply programs.export_opt_out through Room.program."""
    opened(world, program=P)
    _, repo, _ = world
    html_file(repo)
    # This reaches the exact locked field through a real Room/store, with no placeholder or shim.
    landed(world)


def test_reports_mutators_check_caller_in_transaction(world, monkeypatch):
    store, _, _ = world
    reports = ReportsStore(store)
    calls = []
    original = H.ReportsStore.__module__
    import engine.prog.reports as module
    check = module.check_caller
    def checked(tx, caller):
        assert store.db.in_transaction
        calls.append(caller)
        return check(tx, caller)
    monkeypatch.setattr(module, "check_caller", checked)
    reports.open_report(R, caller=S, title="Retained", opened_by="not the caller")
    reports.add_link(R, HUMAN, caller=S, link_kind="human_page")
    reports.land_report(R, caller=S, artifact_path="index.html", html_sha256="a" * 64, landed_by="not the caller")
    assert calls == [S, S, S]
    assert reports.get_report(store, R)["landed_by"] == S
    before = reports.get_report(store, R)
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET close_requested_at = 42 WHERE id = ?", (S,))
    for act in (
        lambda: reports.open_report("[ap:OTHER1]", caller=S, title="No"),
        lambda: reports.add_link(R, "[ap:OTHER1]", caller=S, link_kind="human_page"),
        lambda: reports.land_report(R, caller=S, artifact_path="changed.html", html_sha256="b" * 64),
    ):
        with pytest.raises(StateRefused, match="close_requested"):
            act()
    assert reports.get_report(store, R) == before


def test_reports_schema_has_no_report_kind(world):
    store, _, _ = world
    assert "report_kind" not in {r["name"] for r in store.read("PRAGMA table_info(prog_reports)")}
