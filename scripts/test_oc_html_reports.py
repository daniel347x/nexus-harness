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
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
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
    extra.setdefault("trigger", "request" if extra.get("program") is None else "stop")
    return asyncio.run(H.open_report(wf, about="[ap:ABOUT1]", name="Report words", brief="The brief",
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
    """Named expected-red: Unit 2 F4 must supply programs.export_opt_out (O27)."""
    store, repo, wf = world
    opened(world, program=P)
    folder = html_file(repo)
    with store.write("state") as tx:
        tx.execute("UPDATE programs SET export_opt_out = 1 WHERE id = ?", (P,))
    before_revs = subprocess.run(
        ["git", "-C", str(repo.path), "rev-list", "--all"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    out = asyncio.run(
        H.land_report(
            wf,
            R,
            by=S,
            store=store,
            repo=repo,
            no_commit=False,
            cards_sync=no_card_write,
        )
    )
    after_revs = subprocess.run(
        ["git", "-C", str(repo.path), "rev-list", "--all"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "commit   none" in out
    assert after_revs == before_revs
    lead_path = folder / "lead.json"
    assert lead_path.is_file()
    lead_data = json.loads(lead_path.read_text(encoding="utf-8"))
    assert lead_data["markdown"] == "The lead."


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
    # [ap:40QKKD] rev 5 §2.1/§4.1/§8.1: close_requested_at and check_caller's close refusal are retired;
    # prove every mutator enforces check_caller inside its transaction via an unrecorded caller (no_session_row).
    missing_caller = "ses_missing_report_writer"
    for act in (
        lambda: reports.open_report("[ap:OTHER1]", caller=missing_caller, title="No"),
        lambda: reports.add_link(R, "[ap:OTHER1]", caller=missing_caller, link_kind="human_page"),
        lambda: reports.land_report(R, caller=missing_caller, artifact_path="changed.html", html_sha256="b" * 64),
    ):
        with pytest.raises(StateRefused, match="no_session_row"):
            act()
    assert calls == [S, S, S, missing_caller, missing_caller, missing_caller]
    assert reports.get_report(store, R) == before
    assert reports.get_report(store, "[ap:OTHER1]") is None


def test_reports_schema_has_no_report_kind(world):
    store, _, _ = world
    assert "report_kind" not in {r["name"] for r in store.read("PRAGMA table_info(prog_reports)")}


def test_open_and_land_default_cards_sync_uses_explicit_store(world, tmp_path, monkeypatch):
    """WO-2: open_report and land_report forward store= into _refresh_cards when cards_sync=None, leaving OC_ENGINE_DIR untouched."""
    store_a, repo, wf = world
    default_dir = tmp_path / "default_engine"
    default_dir.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(default_dir))

    with Store.open(default_dir / "engine.sqlite3", create=True) as store_b:
        schema.ensure(store_b)
        CardsStore(store_b)
        ReportsStore(store_b)
        with store_b.write("state") as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, title, started_at, lifecycle) "
                "VALUES (?, 'full', 'Default B program', 1700000000.0, 'open')",
                (P,),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
                "VALUES (?, 'opencode', 'worker', 0, 0, 0)",
                (S,),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
                "VALUES ('ses_html_prim', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
            )
        CardsStore(store_b).upsert_card(
            P,
            caller="ses_html_prim",
            env={"OPENCODE_SESSION_ID": "ses_html_prim"},
            card_ap="[ap:CARDB1]",
            purpose_text="Default store B purpose",
        )

    with store_a.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions(id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_html_prim', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
        )
    CardsStore(store_a).upsert_card(
        P,
        caller="ses_html_prim",
        env={"OPENCODE_SESSION_ID": "ses_html_prim"},
        card_ap="[ap:CARDA1]",
        purpose_text="Explicit store A purpose",
    )

    # 1. open_report with home program=P and default cards_sync=None refreshes only store A's card page.
    out_open = asyncio.run(
        H.open_report(
            wf,
            about="[ap:ABOUT1]",
            name="Store A report",
            trigger="stop",
            brief="The brief",
            program=P,
            by=S,
            store=store_a,
            repo=repo,
        )
    )
    assert not any("card_sync_failed" in line for line in out_open)
    card_edits = [p for _, v, p in wf.calls if v == "edit" and p["node_handle"] in ("[ap:CARDA1]", "[ap:CARDB1]")]
    assert len(card_edits) == 1
    assert card_edits[0]["node_handle"] == "[ap:CARDA1]"
    assert "Explicit store A purpose" in card_edits[0]["note"]
    assert "Store A report" in card_edits[0]["note"]

    # 2. open_report + land_report via --also [P] with default cards_sync=None refreshes only store A's card page.
    R2 = "[ap:REPT02]"
    orig_call = wf.call

    async def capture_r2(family, verb, params):
        if verb == "point.capture":
            wf.calls.append((family, verb, dict(params)))
            wf.notes[R2] = params["content"]
            return json.dumps(dict(success=True, detail=dict(ap_id=R2)))
        return await orig_call(family, verb, params)

    wf.calls.clear()
    wf.call = capture_r2
    out_open2 = asyncio.run(
        H.open_report(
            wf,
            about="[ap:ABOUT1]",
            name="Also report",
            trigger="request",
            brief="Also brief",
            also=[P],
            by=S,
            store=store_a,
            repo=repo,
        )
    )
    assert not any("card_sync_failed" in line for line in out_open2)
    folder2 = H.oc_export.artifact_dir(repo.path, "REPT02")
    (folder2 / "index.html").write_text('<title>Also</title><h1>[ap:REPT02]</h1><section id="lead">Also lead.</section>')
    wf.calls.clear()
    out_land2 = asyncio.run(
        H.land_report(
            wf,
            R2,
            by=S,
            store=store_a,
            repo=repo,
            no_commit=True,
        )
    )
    assert not any("card_sync_failed" in line for line in out_land2)
    land_card_edits = [p for _, v, p in wf.calls if v == "edit" and p["node_handle"] in ("[ap:CARDA1]", "[ap:CARDB1]")]
    assert len(land_card_edits) == 1
    assert land_card_edits[0]["node_handle"] == "[ap:CARDA1]"
    assert "Explicit store A purpose" in land_card_edits[0]["note"]
    assert "Also report" in land_card_edits[0]["note"]

    from engine.room import Room

    with Store.reader(default_dir / "engine.sqlite3") as reader_b:
        assert CardsStore.get_card(reader_b, P)["card_ap"] == "[ap:CARDB1]"
        assert Room.over(reader_b).reports(program=P, include_also=True)["items"] == []


# ----------------------------------------------------------------------------- Step 1 placement proofs ([ap:Z1UFJ7] §1.6)

def _commit_unit_manifest(repo: Repo, *, kind: str, core: str, folder: str, node_uuid: str,
                          profile: str | None = None, title: str = "Unit") -> None:
    import oc_export_manifest as M

    unit_manifest = {
        "schema": M.UNIT_SCHEMA,
        "unit_id": f"[ap:{core}]",
        "unit_core": core,
        "node_uuid": node_uuid,
        "unit_kind": kind,
        "program_profile": ("full" if profile is None else profile) if kind == "program" else None,
        "layout_mode": "book",
        "folder": folder,
        "card_path": None,
        "title": title,
        "created_day_ny": "2026-10-28" if kind == "program" else None,
        "updated_at": "2026-10-28T12:00:00Z",
        "records": [],
        "docks": [],
        "artifacts": [],
    }
    index = (
        M.load_index_manifest(repo.path)
        if (repo.path / "manifest.json").is_file()
        else M.empty_index_manifest("2026-10-28T12:00:00Z")
    )
    M.upsert_index_entry(index, unit_manifest, updated_at="2026-10-28T12:00:00Z")
    with repo.bulk():
        repo.write(f"{folder}/manifest.json", M.dump_manifest(unit_manifest))
        repo.write("manifest.json", M.dump_manifest(index))
        repo.add([f"{folder}/manifest.json", "manifest.json"])
        repo.commit(f"Seed manifest for {kind} {core}\n")


def test_proof1_legacy_null_started_at_program_resolves_from_manifest(world):
    """Proof 1 ([ap:Z1UFJ7] §1.6): legacy program with started_at=NULL resolves via manifest.json."""
    store, repo, wf = world
    leg = "[ap:LEG001]"
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle, export_opt_out) "
            "VALUES (?, 'full', 'Sample Swarm', NULL, NULL, NULL)",
            (leg,),
        )
    _commit_unit_manifest(
        repo,
        kind="program",
        core="LEG001",
        folder="programs/2026/10/28--LEG001--sample-swarm",
        node_uuid="11111111-1111-4111-8111-111111111111",
        profile="full",
        title="Sample Swarm",
    )
    out = asyncio.run(
        H.open_report(
            wf,
            about=leg,
            name="Legacy report",
            trigger="stop",
            brief="Legacy brief",
            program=leg,
            by=S,
            store=store,
            repo=repo,
            cards_sync=no_card_write,
        )
    )
    expected = repo.path / "programs/2026/10/28--LEG001--sample-swarm/artifacts/REPT01"
    assert expected.is_dir()
    assert f"folder   {expected}" in out
    assert all(v not in ("ancestors", "scry") for _, v, _ in wf.calls)


def test_proof2_retitle_and_promotion_keep_manifest_recorded_folder(world):
    """Proof 2 ([ap:Z1UFJ7] §1.6): manifest.json folder wins over retitled/re-dated Room program."""
    store, repo, wf = world
    with store.write("state") as tx:
        tx.execute(
            "UPDATE programs SET title = 'Retitled later', started_at = 1795904842.0, kind = 'full' WHERE id = ?",
            (P,),
        )
    _commit_unit_manifest(
        repo,
        kind="program",
        core="HTML01",
        folder="programs/2026/10/15--HTML01--original-birth-name",
        node_uuid="22222222-2222-4222-8222-222222222222",
        profile="full",
        title="Original birth name",
    )
    asyncio.run(
        H.open_report(
            wf,
            about=P,
            name="After retitle",
            trigger="stop",
            brief="Stable path",
            program=P,
            by=S,
            store=store,
            repo=repo,
            cards_sync=no_card_write,
        )
    )
    expected = repo.path / "programs/2026/10/15--HTML01--original-birth-name/artifacts/REPT01"
    assert expected.is_dir()
    assert H.oc_export.artifact_dir(repo.path, "REPT01") == expected
    assert not list((repo.path / "programs").glob("2026/11/*HTML01*"))


def test_proof3_unexported_null_started_at_program_fails_closed_before_capture(world):
    """Proof 3 ([ap:Z1UFJ7] §1.6): unexported program with started_at=NULL refuses before capture or DB write."""
    store, repo, wf = world
    unexp = "[ap:UNEX01]"
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle, export_opt_out) "
            "VALUES (?, 'full', NULL, NULL, 'open', 0)",
            (unexp,),
        )
    wf.calls.clear()
    with pytest.raises(H.oc_export.ExportFailed) as exc_info:
        asyncio.run(
            H.open_report(
                wf,
                about=unexp,
                name="Should refuse",
                trigger="stop",
                brief="Refuse before capture",
                program=unexp,
                by=S,
                store=store,
                repo=repo,
                cards_sync=no_card_write,
            )
        )
    assert exc_info.value.code == "program_folder_not_recorded"
    assert not any(v == "point.capture" for _, v, _ in wf.calls)
    assert store.read("SELECT COUNT(*) FROM prog_reports")[0][0] == 0


def test_proof4_opted_out_program_opens_in_reports_folder_and_skips_commit(world):
    """Proof 4 ([ap:Z1UFJ7] §1.6): export_opt_out=1 opens in reports/YYYY/MM/<ID> even with started_at=NULL."""
    store, repo, wf = world
    opt = "[ap:OPTO01]"
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle, export_opt_out) "
            "VALUES (?, 'full', 'Opted out', NULL, 'open', 1)",
            (opt,),
        )
    asyncio.run(
        H.open_report(
            wf,
            about=opt,
            name="Opted out report",
            trigger="stop",
            brief="Opted out brief",
            program=opt,
            by=S,
            clock=lambda: 1795904842.0,
            store=store,
            repo=repo,
            cards_sync=no_card_write,
        )
    )
    expected = repo.path / "reports/2026/11/REPT01"
    assert expected.is_dir()
    assert not list(repo.path.glob("programs/**/REPT01"))
    folder = html_file(repo)
    assert folder == expected
    out = asyncio.run(
        H.land_report(wf, R, by=S, store=store, repo=repo, no_commit=False, cards_sync=no_card_write)
    )
    assert "commit   none" in out


def test_proof5_opted_in_dock_places_report_under_docks_and_refuses_unexported_dock(world, monkeypatch):
    """Proof 5 ([ap:Z1UFJ7] §1.6): Settings.docks places report under docks/<AP>--<slug>/artifacts/<ID> and refuses unexported Dock."""
    store, repo, wf = world
    dock_uuid = "33333333-3333-4333-8333-333333333333"
    unexp_dock_uuid = "44444444-4444-4444-8444-444444444444"
    _commit_unit_manifest(
        repo,
        kind="dock",
        core="DOCK01",
        folder="docks/DOCK01--standing-docs",
        node_uuid=dock_uuid,
        title="Standing docs",
    )
    dock_settings = H.oc_export.Settings(
        repository=repo.path,
        configured=True,
        docks=[
            {"core": "DOCK01", "root_id": dock_uuid},
            {"core": "DOCK99", "root_id": unexp_dock_uuid},
        ],
    )
    monkeypatch.setattr(H.oc_export, "load_settings", lambda *_a, **_kw: dock_settings)

    asyncio.run(
        H.open_report(
            wf,
            about="[ap:DOCK01]",
            under="[ap:DOCK01]",
            name="Dock report",
            trigger="request",
            brief="Explain standing docs.",
            program=None,
            by=S,
            clock=lambda: 1795904842.0,
            store=store,
            repo=repo,
            cards_sync=no_card_write,
        )
    )
    expected = repo.path / "docks/DOCK01--standing-docs/artifacts/REPT01"
    assert expected.is_dir()
    assert H.oc_export.artifact_dir(repo.path, "REPT01") == expected
    assert all(v not in ("ancestors", "scry") for _, v, _ in wf.calls)

    # Unexported opted-in Dock refuses dock_not_exported BEFORE capture.
    wf.calls.clear()
    rows_before = store.read("SELECT COUNT(*) FROM prog_reports")[0][0]
    with pytest.raises(H.oc_export.ExportFailed) as exc_info:
        asyncio.run(
            H.open_report(
                wf,
                about="[ap:DOCK99]",
                under="[ap:DOCK99]",
                name="Unexported dock report",
                trigger="request",
                brief="Must refuse before capture.",
                program=None,
                by=S,
                clock=lambda: 1795904842.0,
                store=store,
                repo=repo,
                cards_sync=no_card_write,
            )
        )
    assert exc_info.value.code == "dock_not_exported"
    assert not any(v == "point.capture" for _, v, _ in wf.calls)
    assert store.read("SELECT COUNT(*) FROM prog_reports")[0][0] == rows_before

