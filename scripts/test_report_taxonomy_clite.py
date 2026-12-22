"""Failing-first and contract proofs for HTML report paths Step 2 (Option C-lite, [ap:T97NBK] rev 2).

Covers P1 (state v20 & immutable programs.folder_name), P2 (prog.reports v2, Desk veto NULL history,
floors 2/1), P5 (strengthened --kind beacon_slice & MemoryWriter JSON/kind/drain seam), P9 (floor-aware
oc.sh engine schema-apply for state [20, 20, 19] and prog.reports [2, 2, 1]), P10 (one repository
population across oc.sh export dir, open --reuse, land, and phone_links_server for --repo other),
and P11 (ReportsStore owner-enforced immutability for direct callers and historical NULLs).

Private tmp_path stores and repositories only; zero live touches.
"""
from __future__ import annotations

import asyncio
import functools
import http.client
import http.server
import json
from pathlib import Path
import sqlite3
import subprocess
import threading
import tomllib
from types import SimpleNamespace

import pytest

from engine.identity import DEFAULT_OWNERSHIP_CONFIG
from engine.prog import reports as reports_mod
from engine.prog.reports import ReportsStore
from engine.room import Room
from engine.state import StateRefused, programs as state_programs, schema as state_schema
import engine.store as engine_store
from engine.store import ProgConflict, ProgInvalidRecord, StaleBuildError, Store
from memory import gitwriter
import oc_engine
import oc_export
import oc_export_git
from oc_export_git import Repo
import oc_html as H
import phone_links_server

T0 = 1796126400.0  # 2026-12-01 12:00:00 UTC (07:00 Eastern)


def _init_git_repo(path: Path) -> Repo:
    repo = Repo(path)
    repo.init()
    for key, value in (("user.name", "C-lite Test"), ("user.email", "clite@example.invalid")):
        subprocess.run(["git", "-C", str(repo.path), "config", key, value], check=True)
    return repo


def _seed_session(tx, sid: str, *, role: str = "worker", seat: str | None = None,
                  holds_seat: int = 0, socket: str | None = None) -> None:
    tx.execute(
        "INSERT INTO sessions(id, engine, role, socket, seat, holds_seat, covered_seq, close_on_done, live_state) "
        "VALUES (?, 'opencode', ?, ?, ?, ?, 0, 0, 'running')",
        (sid, role, socket, seat, holds_seat),
    )


class _SimplePages:
    def __init__(self) -> None:
        self.notes: dict[str, str] = {}
        self.names: dict[str, str] = {}
        self.parents: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict]] = []
        self.minted = 0

    async def call(self, family: str, verb: str, params: dict) -> str:
        self.calls.append((family, verb, dict(params)))
        if (family, verb) == ("anchor", "point.capture"):
            self.minted += 1
            ap = f"[ap:CLT{self.minted:03d}]"
            self.parents[ap] = params["parent_handle"]
            self.names[ap] = params["name"]
            self.notes[ap] = params.get("content") or ""
            return json.dumps({"success": True, "detail": {"ap_id": ap}})
        handle = params["node_handle"]
        if (family, verb) == ("node", "read"):
            return f"[name: not editable] {self.names.get(handle, handle)}\n\n{self.notes[handle]}"
        if (family, verb) == ("node", "edit"):
            if "note" in params:
                self.notes[handle] = params["note"]
                return json.dumps({"success": True})
            search, replace = params["note_search"], params["note_replace"]
            matched = search in self.notes[handle]
            if matched:
                self.notes[handle] = self.notes[handle].replace(search, replace, 1)
            return json.dumps({"success": True, "edit_results": [{"matched": matched}]})
        if (family, verb) == ("node", "append_note"):
            self.notes[handle] += params.get("separator", "\n") + params["text"]
            return json.dumps({"success": True})
        raise AssertionError((family, verb, params))


async def _noop_cards_sync(wf, program, *, caller):
    return None


# ----------------------------------------------------------------------------- P1: state v20 & programs.folder_name

def test_p1_state_v20_and_immutable_programs_folder_name(tmp_path):
    """P1 ([ap:T97NBK] §4): state v20 [20, 20, 19], immutable programs.folder_name, ensure_folder_name CAS, ownership."""
    assert len(state_schema.STATE_SCHEMA) == 20
    assert (state_schema.MIN_WRITER_VERSION, state_schema.MIN_READER_VERSION) == (20, 19)
    assert engine_store.SCHEMA_CODE_VERSIONS["state"] == (20, "kept")

    db_path = tmp_path / "engine.sqlite3"
    with Store.open(db_path, create=True) as store:
        from engine.purge import schema as purge_schema

        purge_schema.ensure(store)
        # Seed pre-v20 state (v19) with an existing legacy program (started_at=NULL, title='Legacy prog') and a null-title one.
        assert store.schema("state", state_schema.STATE_SCHEMA[:19], min_writer_version=19, min_reader_version=19) == 19
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "ses_lead", role="conductor", seat="program:[ap:BRTH01]", holds_seat=1)
            tx.execute(
                "INSERT INTO programs(id, kind, title, started_at, lifecycle) "
                "VALUES ('[ap:LEG001]', 'full', 'Legacy prog', NULL, 'open')"
            )
            tx.execute(
                "INSERT INTO programs(id, kind, title, started_at, lifecycle) "
                "VALUES ('[ap:NOTITL]', 'full', NULL, NULL, 'open')"
            )

        assert state_schema.ensure(store) == 20
        schema_row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'state'"
        )[0]
        assert tuple(schema_row) == (20, 20, 19)

        # Pre-v20 row keeps folder_name IS NULL (zero backfill).
        assert store.read("SELECT folder_name FROM programs WHERE id = '[ap:LEG001]'")[0]["folder_name"] is None
        assert Room.over(store).program("[ap:LEG001]", live=False)["data"]["folder_name"] is None

        # programs.birth with title sets <CORE>--<birth-slug> immediately; promote with --title leaves it immutable.
        with store.write("state") as tx:
            birthed = state_programs.birth(
                tx,
                id="[ap:BRTH01]",
                kind="quick",
                title="PROGRAM · Quick Birth Title",
                started_by="ses_mgr",
                excluded_families=[],
                now=T0,
            )
            assert birthed["folder_name"] == "BRTH01--quick-birth-title"
            # Birth with title=None keeps folder_name NULL.
            null_birthed = state_programs.birth(
                tx,
                id="[ap:BRTH02]",
                kind="quick",
                title=None,
                started_by="ses_mgr",
                excluded_families=[],
                now=T0,
            )
            assert null_birthed["folder_name"] is None
            # Promote with a new title must NEVER change folder_name.
            state_programs.promote(tx, id="[ap:BRTH01]", title="Renamed full program", caller="ses_lead")
        after_promote = Room.over(store).program("[ap:BRTH01]", live=False)["data"]
        assert after_promote["kind"] == "full"
        assert after_promote["title"] == "Renamed full program"
        assert after_promote["folder_name"] == "BRTH01--quick-birth-title"

        # ensure_folder_name freezes pre-v20 row once via CAS and refuses title_not_recorded when title IS NULL.
        with store.write("state") as tx:
            first = state_programs.ensure_folder_name(tx, id="[ap:LEG001]", caller="ses_mgr")
            second = state_programs.ensure_folder_name(tx, id="[ap:LEG001]", caller="ses_mgr")
        assert first == {"id": "[ap:LEG001]", "folder_name": "LEG001--legacy-prog", "created": True}
        assert second == {"id": "[ap:LEG001]", "folder_name": "LEG001--legacy-prog", "created": False}
        assert Room.over(store).program("[ap:LEG001]", live=False)["data"]["folder_name"] == "LEG001--legacy-prog"

        with pytest.raises(StateRefused) as exc_info:
            with store.write("state") as tx:
                state_programs.ensure_folder_name(tx, id="[ap:NOTITL]", caller="ses_mgr")
        assert exc_info.value.code == "title_not_recorded"

        # CHECK constraint rejects slashes/spaces/dots; UNIQUE partial index enforces uniqueness.
        for bad in ("bad/slash", "bad\\back", "bad..dots", "bad space", "tiny"):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("state") as tx:
                    tx.execute("INSERT INTO programs(id, folder_name) VALUES ('[ap:BADFN1]', ?)", (bad,))
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                tx.execute(
                    "INSERT INTO programs(id, folder_name) VALUES ('[ap:DUPFN1]', 'LEG001--legacy-prog')"
                )

        # config/field_ownership.toml matches programs 23 columns 1:1.
        with DEFAULT_OWNERSHIP_CONFIG.open("rb") as fh:
            ownership = tomllib.load(fh)
        toml_prog_cols = [
            row["column"] for row in ownership["fields"] if row["block"] == "engine.state.programs"
        ]
        sql_prog_cols = [r["name"] for r in store.read("PRAGMA table_info(programs)")]
        assert len(sql_prog_cols) == 23
        assert set(toml_prog_cols) == set(sql_prog_cols)
        assert "folder_name" in toml_prog_cols


# ----------------------------------------------------------------------------- P2: prog.reports v2 & Desk veto

def test_p2_prog_reports_v2_migration_desk_veto_and_floors(tmp_path, monkeypatch):
    """P2 ([ap:T97NBK] §4): prog.reports v2 [2, 2, 1], NULL history (Desk veto [ap:NPRLVP]), CHECKs, floors."""
    assert len(reports_mod.REPORTS_SCHEMA) == 2
    assert (reports_mod.MIN_WRITER_VERSION, reports_mod.MIN_READER_VERSION) == (2, 1)
    assert engine_store.SCHEMA_CODE_VERSIONS["prog.reports"] == (2, "kept")

    db_path = tmp_path / "engine.sqlite3"
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        assert store.schema(reports_mod.SCHEMA_NAME, reports_mod.REPORTS_SCHEMA[:1]) == 1
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, about_ref, trigger_kind, state, created_at, version) "
                "VALUES ('[ap:HIST01]', 'Old loose', NULL, '[ap:SUBJ01]', 'request', 'open', ?, 1)",
                (T0,),
            )
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, about_ref, trigger_kind, state, created_at, version) "
                "VALUES ('[ap:HIST02]', 'Old homed', '[ap:PROGAA]', '[ap:PROGAA]', 'stop', 'open', ?, 1)",
                (T0,),
            )

        assert reports_mod.ensure(store) == 2
        row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'prog.reports'"
        )[0]
        assert tuple(row) == (2, 2, 1)

        # Both historical rows retain NULL across all four new columns; Room projects report_kind == 'not_recorded'.
        for ap in ("[ap:HIST01]", "[ap:HIST02]"):
            sql_row = store.read(
                "SELECT report_kind, repository, socket_ap, session_id FROM prog_reports WHERE report_ap = ?",
                (ap,),
            )[0]
            assert tuple(sql_row) == (None, None, None, None)
            room_ans = Room.over(store).report(ap)
            assert room_ans["ok"] is True
            assert room_ans["data"]["report_kind"] == "not_recorded"
            assert room_ans["data"]["repository"] is None
            assert room_ans["data"]["socket_ap"] is None
            assert room_ans["data"]["session_id"] is None

        # SQL cross-column CHECK enforces program <-> home_program NOT NULL and standalone <-> home_program NULL.
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("prog") as tx:
                tx.execute(
                    "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, created_at, version, report_kind) "
                    "VALUES ('[ap:BADK01]', 'Bad', NULL, 'request', 'open', ?, 1, 'program')",
                    (T0,),
                )
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("prog") as tx:
                tx.execute(
                    "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, created_at, version, report_kind) "
                    "VALUES ('[ap:BADK02]', 'Bad', '[ap:PROGAA]', 'request', 'open', ?, 1, 'standalone')",
                    (T0,),
                )

    # Floors [2, 2, 1]: simulated v1 writer raises StaleBuildError; simulated v1 reader succeeds.
    monkeypatch.setitem(engine_store.SCHEMA_CODE_VERSIONS, "prog.reports", (1, "kept"))
    with Store.reader(db_path, raise_on_stale=True) as reader:
        reader.check_reader_floors()
        assert Room.over(reader).report("[ap:HIST01]")["data"]["report_kind"] == "not_recorded"
    with pytest.raises(StaleBuildError):
        with Store.open(db_path):
            pass


# ----------------------------------------------------------------------------- P5 (strengthened): beacon_slice & MemoryWriter

def test_p5_beacon_slice_memory_writer_json_dispatch_and_zero_db_rows(tmp_path, monkeypatch, capsys):
    """P5 ([ap:T97NBK] rev 2 R7): --kind beacon_slice through real MemoryWriter, zero DB/Workflowy, extensible TOML."""
    import report_taxonomy

    nexus = _init_git_repo(tmp_path / "nexus-data")
    other = _init_git_repo(tmp_path / "other-repo")
    mem_state = tmp_path / "memory-state"

    settings = oc_export.Settings(repository=nexus.path, configured=True)
    monkeypatch.setattr(oc_export, "load_settings", lambda *_a, **_kw: settings)
    import memory.config as mem_cfg
    monkeypatch.setattr(mem_cfg, "load", lambda *_a, **_kw: {"state_dir": str(mem_state)})

    # 1. Prove VALID_KINDS / PURE_GIT_KINDS and zero Store / Workflowy calls.
    assert "repo_report" in gitwriter.VALID_KINDS
    assert "repo_report" in gitwriter.PURE_GIT_KINDS

    def forbid(*_a, **_kw):
        raise AssertionError("oc.sh html file must NEVER open Store or Workflowy")

    monkeypatch.setattr(Store, "open", staticmethod(forbid))
    monkeypatch.setattr(Store, "reader", staticmethod(forbid))
    monkeypatch.setattr(H.oc_seal, "client", forbid)

    src_html = tmp_path / "slice.html"
    src_html.write_text("<!doctype html><title>Slice</title><p>Beacon slice body</p>\n", encoding="utf-8")

    # Hold writer.lock first to prove Queued exit 4 + JSON request persistence on disk (UTF-8 html_text) + subsequent drain.
    orig_complete = gitwriter.MemoryWriter.complete
    with monkeypatch.context() as mp:
        mp.setattr(
            gitwriter.MemoryWriter,
            "complete",
            lambda self, req_id, **kw: orig_complete(self, req_id, wait=False, **kw),
        )
        with Repo(nexus.path).foreground():
            rc = H.main([
                "file", "--kind", "beacon_slice", "--file", "sub/slice.html",
                "--source", str(src_html), "--reason", "Test queued slice",
            ])
        assert rc == 4
        assert "queued" in capsys.readouterr().out

    active_files = sorted(gitwriter.active_dir(mem_state).glob("*.json"))
    assert len(active_files) == 1
    req = json.loads(active_files[0].read_text(encoding="utf-8"))
    assert req["kind"] == "repo_report"
    assert req["payload"]["html_text"] == src_html.read_text(encoding="utf-8")
    assert req["payload"]["rel_path"] == "beacon-slices/sub/slice.html"

    # Drain commits beacon-slices/sub/slice.html with Request trailer, moves to done, leaves manifest.json untouched.
    drained = gitwriter.MemoryWriter(nexus.path, mem_state).drain_now()
    assert len(drained) == 1 and drained[0]["state"] == "done"
    sha = drained[0]["commit"]
    assert sha and sha != "noop"
    assert (nexus.path / "beacon-slices/sub/slice.html").read_text(encoding="utf-8") == src_html.read_text(encoding="utf-8")
    assert not (nexus.path / "manifest.json").exists()
    assert f"Request: {req['id']}" in nexus.head_message()
    assert nexus.git("show", "--format=", "--name-only", sha).splitlines() == ["beacon-slices/sub/slice.html"]
    done_files = sorted(gitwriter.done_dir(mem_state).glob("*.json"))
    done_reqs = [json.loads(p.read_text(encoding="utf-8")) for p in done_files]
    assert any(r["id"] == req["id"] and r["state"] == "done" for r in done_reqs)

    # 2. Ancestry idempotency: re-injecting the same req_id as pending does not double-commit.
    count_before = int(nexus.git("rev-list", "--count", "HEAD"))
    replay_rec = dict(req, state="pending", commit=None, finished_at=None)
    replay_path = gitwriter.active_dir(mem_state) / gitwriter._req_filename(99, req["id"])
    gitwriter._write_json_atomic(replay_path, replay_rec, fsync=True)
    replay_out = gitwriter.MemoryWriter(nexus.path, mem_state).drain_now()
    assert replay_out[0]["commit"] == sha
    assert int(nexus.git("rev-list", "--count", "HEAD")) == count_before

    # 3. _paths() memory-path invariant untouched; bad payloads fail closed in CLI & drain().
    with pytest.raises(ValueError, match="memory path required"):
        gitwriter._paths(nexus, ["beacon-slices/sub/slice.html"])

    bad_utf8 = tmp_path / "bad.html"
    bad_utf8.write_bytes(b"\xff\xfe<html>")
    for argv in (
        ["file", "--kind", "beacon_slice", "--file", "../escape.html", "--source", str(src_html)],
        ["file", "--kind", "beacon_slice", "--file", "notes.md", "--source", str(src_html)],
        ["file", "--kind", "program", "--file", "sub/a.html", "--source", str(src_html)],
        ["file", "--kind", "unknown_kind", "--file", "sub/a.html", "--source", str(src_html)],
        ["file", "--kind", "beacon_slice", "--file", "sub/a.html", "--repo", "unknown_repo", "--source", str(src_html)],
        ["file", "--kind", "beacon_slice", "--file", "sub/bad.html", "--source", str(bad_utf8)],
    ):
        assert H.main(argv) == 1
        capsys.readouterr()

    # Invalid payload pushed directly into MemoryWriter transitions to failed in drain().
    bad_req = gitwriter.MemoryWriter(nexus.path, mem_state).submit(
        "repo_report",
        "repo_report:bad",
        {"report_kind": "beacon_slice", "rel_path": "programs/escape.html", "html_text": "<p>no</p>", "reason": "bad"},
    )
    bad_drain = gitwriter.MemoryWriter(nexus.path, mem_state).drain_now()
    assert any(r["id"] == bad_req["id"] and r["state"] == "failed" for r in bad_drain)

    # 4. Extensible TOML routes --kind arch --repo other --file map.html to <other>/arch-reports/map.html cleanly.
    custom_toml = tmp_path / "report_taxonomy.toml"
    custom_toml.write_text(
        'schema_version = 1\n\n[repo_kinds]\nbeacon_slice = "beacon-slices"\narch = "arch-reports"\n\n'
        f'[repos]\nother = "{other.path.as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(report_taxonomy, "DEFAULT_PATH", custom_toml)
    nexus_head_before = nexus.head()
    mem_done_before = len(list(gitwriter.done_dir(mem_state).glob("*.json")))
    rc_other = H.main([
        "file", "--kind", "arch", "--repo", "other", "--file", "map.html",
        "--source", str(src_html), "--reason", "Other repo arch map",
    ])
    assert rc_other == 0
    capsys.readouterr()
    assert (other.path / "arch-reports/map.html").read_text(encoding="utf-8") == src_html.read_text(encoding="utf-8")
    assert other.git("show", "--format=", "--name-only", other.head()).splitlines() == ["arch-reports/map.html"]
    assert nexus.head() == nexus_head_before
    assert len(list(gitwriter.done_dir(mem_state).glob("*.json"))) == mem_done_before


# ----------------------------------------------------------------------------- P9: floor-aware oc.sh engine schema-apply

def test_p9_engine_schema_apply_state_v20_and_prog_reports_v2(tmp_path, monkeypatch, capsys):
    """P9 ([ap:T97NBK] rev 2 R5/R7): schema-apply supports state [20, 20, 19] and prog.reports [2, 2, 1] + store_in_use."""
    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))

    # Seed state at v19 and prog.reports at v1.
    with Store.open(db_path, create=True) as store:
        assert store.schema("state", state_schema.STATE_SCHEMA[:19], min_writer_version=19, min_reader_version=19) == 19
        assert store.schema(reports_mod.SCHEMA_NAME, reports_mod.REPORTS_SCHEMA[:1]) == 1

    # 1. Apply state -> v20 [20, 20, 19] (non-equal floors).
    assert oc_engine.main(["schema-apply", "state", "--json"]) == 0
    receipt_state = json.loads(capsys.readouterr().out)
    assert receipt_state["outcome"] == "v20"
    assert receipt_state["row"] == [20, 20, 19]
    assert receipt_state["foreign_keys"] == 1

    # 2. Holding Store.reader() causes store_in_use with zero changes on prog.reports.
    with Store.reader(db_path):
        assert oc_engine.main(["schema-apply", "prog.reports", "--json"]) == 1
        busy = json.loads(capsys.readouterr().out)
        assert busy["outcome"] == "store_in_use"

    # 3. Apply prog.reports -> v2 [2, 2, 1].
    assert oc_engine.main(["schema-apply", "prog.reports", "--json"]) == 0
    receipt_reports = json.loads(capsys.readouterr().out)
    assert receipt_reports["outcome"] == "v2"
    assert receipt_reports["row"] == [2, 2, 1]
    assert receipt_reports["foreign_keys"] == 1


# ----------------------------------------------------------------------------- P10: one repo population (--repo other)

def test_p10_one_repository_population_across_all_readers_for_other_repo(tmp_path, monkeypatch, capsys):
    """P10 ([ap:T97NBK] rev 2 R2/R7): --repo other consistent across export dir, open --reuse, land, and /r/<ID>/."""
    import report_taxonomy

    nexus = _init_git_repo(tmp_path / "nexus-data")
    other = _init_git_repo(tmp_path / "other-repo")
    custom_toml = tmp_path / "report_taxonomy.toml"
    custom_toml.write_text(
        'schema_version = 1\n\n[repo_kinds]\nbeacon_slice = "beacon-slices"\n\n'
        f'[repos]\nother = "{other.path.as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(report_taxonomy, "DEFAULT_PATH", custom_toml)

    settings_file = tmp_path / "export.json"
    settings_file.write_text(json.dumps({"repository": str(nexus.path)}), encoding="utf-8")
    monkeypatch.setattr(oc_export, "DEFAULT_SETTINGS_PATH", settings_file)
    monkeypatch.setattr(
        oc_export, "load_settings",
        lambda *_a, **_kw: oc_export.Settings(repository=nexus.path, configured=True),
    )
    monkeypatch.setattr(phone_links_server, "address", lambda ident: f"https://test.invalid:8505/r/{ident}/")

    engine_dir = tmp_path / "engine"
    engine_dir.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    db_path = engine_dir / "engine.sqlite3"
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        ReportsStore(store)
        with store.write("state") as tx:
            _seed_session(tx, "ses_taker", socket="[ap:SOCK01]")
            state_programs.birth(
                tx,
                id="[ap:PROGAA]",
                kind="quick",
                title="Other Repo Program",
                started_by="ses_taker",
                excluded_families=[],
                now=T0,
            )

        pages = _SimplePages()

        # Open standalone + program reports in --repo other.
        asyncio.run(
            H.open_report(
                pages,
                about="[ap:SUBJ01]",
                name="Other standalone",
                trigger="request",
                brief="Standalone in other repo.",
                kind="standalone",
                repo_name="other",
                by="ses_taker",
                clock=lambda: T0,
                store=store,
                cards_sync=_noop_cards_sync,
            )
        )
        asyncio.run(
            H.open_report(
                pages,
                about="[ap:PROGAA]",
                name="Other program report",
                trigger="stop",
                brief="Program report in other repo.",
                kind="program",
                program="[ap:PROGAA]",
                repo_name="other",
                by="ses_taker",
                clock=lambda: T0,
                store=store,
                cards_sync=_noop_cards_sync,
            )
        )

        std_expected = other.path / "reports/standalone/202612/CLT001"
        prg_expected = other.path / "reports/programs/PROGAA--other-repo-program/202612/CLT002"
        assert std_expected.is_dir() and prg_expected.is_dir()
        assert not list(nexus.path.glob("reports/**"))
        assert "File → reports/standalone/202612/CLT001/index.html, in other" in pages.notes["[ap:CLT001]"]
        assert "File → reports/programs/PROGAA--other-repo-program/202612/CLT002/index.html, in other" in pages.notes["[ap:CLT002]"]

        # 1. oc.sh export dir (cmd_dir AND Exporter.folder_for, including by raw UUID) returns other.path, NOT nexus.path.
        capsys.readouterr()
        assert oc_export.cmd_dir(SimpleNamespace(handle="[ap:CLT001]"), settings_file=settings_file, store=store) == 0
        assert Path(capsys.readouterr().out.strip()) == std_expected
        assert oc_export.cmd_dir(SimpleNamespace(handle="[ap:CLT002]"), settings_file=settings_file, store=store) == 0
        assert Path(capsys.readouterr().out.strip()) == prg_expected

        class _UUIDSource:
            async def ancestors(self, handle):
                return [{"id": handle, "name": "[ap:CLT002] 🖼️ HTML report · Other program report"}]

        exporter = oc_export.Exporter(
            nexus, _UUIDSource(), oc_export.Settings(repository=nexus.path, configured=True), store=store
        )
        assert asyncio.run(exporter.folder_for("11111111-1111-4111-8111-111111111111")) == prg_expected
        assert asyncio.run(exporter.folder_for("[ap:CLT001]")) == std_expected

        # 2. --reuse omitting --repo preserves repository='other' and writes ', in other'; --repo nexus-data refuses conflict.
        asyncio.run(
            H.open_report(
                pages,
                about="[ap:SUBJ01]",
                name="Other standalone",
                trigger="request",
                brief="Reuse brief.",
                reuse="[ap:CLT001]",
                by="ses_taker",
                clock=lambda: T0 + 60,
                store=store,
                cards_sync=_noop_cards_sync,
            )
        )
        assert ReportsStore.get_report(store, "[ap:CLT001]")["repository"] == "other"
        assert "File → reports/standalone/202612/CLT001/index.html, in other" in pages.notes["[ap:CLT001]"]

        pages.calls.clear()
        with pytest.raises(H.Refused, match="repository_conflict"):
            asyncio.run(
                H.open_report(
                    pages,
                    about="[ap:SUBJ01]",
                    name="Other standalone",
                    trigger="request",
                    brief="Conflicting repo.",
                    reuse="[ap:CLT001]",
                    repo_name="nexus-data",
                    by="ses_taker",
                    clock=lambda: T0 + 120,
                    store=store,
                    cards_sync=_noop_cards_sync,
                )
            )
        assert not pages.calls

        # 3. oc.sh html land commits ONLY inside other-repo (zero commits and zero manifest.json in nexus-data).
        nexus_head_before = nexus.head()
        for ident, folder in (("CLT001", std_expected), ("CLT002", prg_expected)):
            (folder / "index.html").write_text(
                f"<!doctype html><title>Other {ident}</title><h1>[ap:{ident}]</h1>"
                f'<section id="lead">Lead for {ident}.</section>',
                encoding="utf-8",
            )
            lines = asyncio.run(
                H.land_report(
                    pages,
                    f"[ap:{ident}]",
                    by="ses_taker",
                    clock=lambda: T0 + 200,
                    store=store,
                    cards_sync=_noop_cards_sync,
                )
            )
            assert any(line.startswith("commit   ") and line != "commit   none" for line in lines)
            assert (folder / "lead.json").is_file()
        assert nexus.head() == nexus_head_before
        assert not (nexus.path / "manifest.json").exists()
        assert not (other.path / "manifest.json").exists()

    # 4. phone_links_server GET /r/<ID>/ serves 200 OK from other-repo!
    old_dir = tmp_path / "phone-links"
    old_dir.mkdir()
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(phone_links_server.Handler, directory=str(old_dir))
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        for ident in ("CLT001", "CLT002"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request("GET", f"/r/{ident}/")
                resp = conn.getresponse()
                body = resp.read().decode("utf-8")
                assert resp.status == 200
                assert f"[ap:{ident}]" in body
            finally:
                conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


# ----------------------------------------------------------------------------- P11: owner-enforced immutability in ReportsStore

def test_p11_reports_store_enforces_immutability_for_direct_callers_and_historical_nulls(tmp_path):
    """P11 ([ap:T97NBK] rev 2 R3/R7): ReportsStore enforces required fields on INSERT and immutability on reuse/land."""
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        state_schema.ensure(store)
        reports = ReportsStore(store)
        with store.write("state") as tx:
            _seed_session(tx, "ses_direct", socket="[ap:SOCK99]")

        # 1. New open_report missing artifact_path, report_kind, repository, or bad path raises ProgInvalidRecord (0 rows).
        for bad_kwargs in (
            dict(report_kind="standalone", repository="nexus-data"),  # missing artifact_path
            dict(repository="nexus-data", artifact_path="reports/standalone/202612/BAD001/index.html"),  # missing report_kind
            dict(report_kind="standalone", artifact_path="reports/standalone/202612/BAD001/index.html"),  # missing repository
            dict(report_kind="standalone", repository="nexus-data", artifact_path="index.html"),  # bare filename
            dict(report_kind="standalone", repository="nexus-data", artifact_path="../escape.html"),  # traversal
            dict(report_kind="standalone", repository="nexus-data", artifact_path="/abs/path/index.html"),
            dict(report_kind="program", repository="nexus-data", artifact_path="reports/programs/P--a/202612/BAD001/index.html"),  # missing home_program
            dict(report_kind="standalone", home_program="[ap:PROG01]", repository="nexus-data", artifact_path="reports/standalone/202612/BAD001/index.html"),
        ):
            with pytest.raises(ProgInvalidRecord):
                reports.open_report("[ap:BAD001]", caller="ses_direct", title="Bad", trigger_kind="request", **bad_kwargs)
        assert store.read("SELECT COUNT(*) FROM prog_reports")[0][0] == 0

        # Valid post-v2 INSERT records all five immutable columns + provenance from check_caller.
        p_path = "reports/programs/PROG01--demo/202612/IMM001/index.html"
        created = reports.open_report(
            "[ap:IMM001]",
            caller="ses_direct",
            title="Immutable report",
            home_program="[ap:PROG01]",
            trigger_kind="stop",
            report_kind="program",
            repository="nexus-data",
            artifact_path=p_path,
            now=T0,
        )
        assert (
            created["report_kind"],
            created["repository"],
            created["artifact_path"],
            created["socket_ap"],
            created["session_id"],
            created["home_program"],
            created["version"],
        ) == ("program", "nexus-data", p_path, "[ap:SOCK99]", "ses_direct", "[ap:PROG01]", 1)

        # 2. Reuse passing differing artifact_path, report_kind, repository, or home_program raises ProgConflict (0 writes).
        for conflict_kwargs in (
            dict(artifact_path="reports/programs/PROG01--demo/202701/IMM001/index.html"),
            dict(report_kind="standalone"),
            dict(repository="other"),
            dict(home_program="[ap:OTHER1]"),
            dict(home_program=None),
        ):
            with pytest.raises(ProgConflict):
                reports.open_report(
                    "[ap:IMM001]",
                    caller="ses_direct",
                    title="Conflict",
                    trigger_kind="wave",
                    state="writing",
                    expected_version=1,
                    **conflict_kwargs,
                )
        assert ReportsStore.get_report(store, "[ap:IMM001]")["version"] == 1

        # Reuse omitting them succeeds and preserves all immutable columns; passing exact equal values also succeeds.
        reused1 = reports.open_report(
            "[ap:IMM001]", caller="ses_direct", title="Immutable report", trigger_kind="wave",
            state="writing", expected_version=1, now=T0 + 10,
        )
        assert reused1["version"] == 2 and reused1["home_program"] == "[ap:PROG01]"
        assert reused1["artifact_path"] == p_path and reused1["report_kind"] == "program"
        reused2 = reports.open_report(
            "[ap:IMM001]", caller="ses_direct", title="Immutable report", home_program="[ap:PROG01]",
            trigger_kind="wave", state="writing", report_kind="program", repository="nexus-data",
            artifact_path=p_path, expected_version=2, now=T0 + 20,
        )
        assert reused2["version"] == 3 and reused2["socket_ap"] == "[ap:SOCK99]" and reused2["session_id"] == "ses_direct"

        # 3. land_report on post-v2 row rejects differing artifact_path; equal or None lands and relands cleanly.
        with pytest.raises(ProgConflict):
            reports.land_report(
                "[ap:IMM001]",
                caller="ses_direct",
                artifact_path="reports/programs/PROG01--demo/202701/IMM001/index.html",
                html_sha256="a" * 64,
                now=T0 + 30,
            )
        assert ReportsStore.get_report(store, "[ap:IMM001]")["version"] == 3
        landed1 = reports.land_report("[ap:IMM001]", caller="ses_direct", artifact_path=p_path, html_sha256="a" * 64, now=T0 + 40)
        assert landed1["state"] == "landed" and landed1["artifact_path"] == p_path and landed1["version"] == 4
        landed2 = reports.land_report("[ap:IMM001]", caller="ses_direct", artifact_path=None, html_sha256="b" * 64, now=T0 + 50)
        assert landed2["state"] == "landed" and landed2["artifact_path"] == p_path and landed2["version"] == 5

        # 4. Seeded pre-v2 historical open row (report_kind=NULL, repository=NULL, artifact_path=NULL).
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, created_at, version) "
                "VALUES ('[ap:OLD001]', 'Historical open', '[ap:PROG01]', 'stop', 'open', ?, 1)",
                (T0 - 1000,),
            )
        # Reuse omitting all three keeps all three NULL.
        hist_reused = reports.open_report(
            "[ap:OLD001]", caller="ses_direct", title="Historical open", trigger_kind="stop",
            state="writing", expected_version=1, now=T0 + 60,
        )
        assert (hist_reused["report_kind"], hist_reused["repository"], hist_reused["artifact_path"]) == (None, None, None)
        assert hist_reused["version"] == 2
        # Reuse supplying non-None report_kind or artifact_path raises ProgConflict (zero backfill).
        for bad_reuse in (
            dict(report_kind="program"),
            dict(artifact_path="programs/2026/12/01--P--x/artifacts/OLD001/index.html"),
            dict(repository="other"),
        ):
            with pytest.raises(ProgConflict):
                reports.open_report(
                    "[ap:OLD001]", caller="ses_direct", title="Historical open", trigger_kind="stop",
                    state="writing", expected_version=2, **bad_reuse,
                )
        # land_report(artifact_path=None) refuses ProgInvalidRecord when artifact_path IS NULL.
        with pytest.raises(ProgInvalidRecord):
            reports.land_report("[ap:OLD001]", caller="ses_direct", artifact_path=None, html_sha256="c" * 64)
        # First land stamps artifact_path once; second land with different path refuses ProgConflict.
        old_path = "programs/2026/12/01--P--x/artifacts/OLD001/index.html"
        hist_landed = reports.land_report("[ap:OLD001]", caller="ses_direct", artifact_path=old_path, html_sha256="c" * 64, now=T0 + 70)
        assert hist_landed["artifact_path"] == old_path and hist_landed["report_kind"] is None and hist_landed["repository"] is None
        with pytest.raises(ProgConflict):
            reports.land_report(
                "[ap:OLD001]",
                caller="ses_direct",
                artifact_path="programs/2026/12/02--P--x/artifacts/OLD001/index.html",
                html_sha256="d" * 64,
                now=T0 + 80,
            )
