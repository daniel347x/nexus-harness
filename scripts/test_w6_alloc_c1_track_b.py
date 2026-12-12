"""W6-Alloc Chain 1 Track 1b: migrate, render, Room and loop remediation proofs.

Everything here runs standalone on the Chain 1 base ``@7d8bb843``: Track 1a's ``store.py`` persistence is never
assumed, so the WO-10 proofs read what ``perform_look`` passes into the writer and what the readers restore, and the
end-to-end two-look fresh-process round trip stays with the Track 1d Join.

Only external observations are replaced (a Workflowy read stub, the slow mirror push, the solver's choice). SQLite,
file locks, the journal reader and the git snapshot resolution are real.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import re
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest

from test_w6_alloc_p1_store import (
    NOW, P, Q, R, api, commit, database, fingerprint, foreign_key_check, hold, insert, live_mail, need,
    queue, rows,
)
from test_w6_alloc_p2_room_cli import finish, import_notes, legacy_files, queue_note, unwrap


# --------------------------------------------------------------------------- WO-1 · published runtime snapshot


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
                          timeout=120)


def _temp_checkout(tmp_path: Path) -> tuple[Path, str, str]:
    """A real git repository holding the pre-cutover crunch file, and its commit/tree."""
    repo = tmp_path / "checkout"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "fixture@example.invalid")
    _git(repo, "config", "user.name", "fixture")
    (repo / "config").mkdir()
    (repo / "config" / "claude-crunch.json").write_text(
        json.dumps({"seat_ladders": {"boom-ladder": {"preferred": ["fixture-seat"]}}}), encoding="utf-8")
    _git(repo, "add", "config/claude-crunch.json")
    _git(repo, "commit", "-q", "-m", "fixture")
    return (repo, _git(repo, "rev-parse", "HEAD").stdout.strip(),
            _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip())


def _materialized_snapshot(tmp_path: Path, repo: Path, commit: str, tree: str) -> Path:
    snap = tmp_path / "runtime" / "opencode-companion" / commit / "opencode-companion"
    snap.mkdir(parents=True)
    (snap / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": commit, "tree": tree, "root": str(snap), "checkout": str(repo)}), encoding="utf-8")
    return snap


def test_materialized_snapshot_resolves_commit_and_git_repo_for_drain_and_crunch(tmp_path):
    migrate = api("engine.alloc.migrate")
    repo, commit_sha, tree = _temp_checkout(tmp_path)
    snap = _materialized_snapshot(tmp_path, repo, commit_sha, tree)
    assert not (snap / ".git").exists()
    current, git_repo, error = need(migrate, "_resolve_git_context")(snap)
    assert error is None and current == commit_sha and Path(git_repo) == repo
    errors: list = []
    crunch = need(migrate, "_load_crunch")(crunch_git_rev=commit_sha, root=snap, errors=errors)
    assert errors == [] and "boom-ladder" in crunch
    blocking = need(migrate, "check_cutover_drain")(repo_root=snap)
    assert not any("current commit" in line for line in blocking), blocking


# --------------------------------------------------------------------------- WO-1 · actions.sqlite3 + live steers


def _journal(path: Path, entries) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE journal (event TEXT, look TEXT, slot INTEGER, payload TEXT)")
        conn.executemany("INSERT INTO journal(event, look, slot, payload) VALUES (?,?,?,?)", entries)


def test_real_actions_journal_and_live_steers_import_check_safe(tmp_path):
    _, ladders_file, crunch_file = legacy_files(tmp_path)
    state = tmp_path / "legacy"
    (state / "looks").mkdir(parents=True)
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        commit(writer)
        message_id = rows(store, "msg_messages")[0]["id"]
        messages_before = len(rows(store, "msg_messages"))
        (state / "looks" / "old.json").write_text(json.dumps({"look": NOW - 30, "actions": [
            {"id": "look-steer-p", "kind": "steer", "program": P, "at": NOW - 30, "attempted": True,
             "receipt": {"delivery_state": "sent", "message_id": message_id}, "after": {"lines": 2},
             "why": "The legacy steer.", "text": "Run two lines."},
            {"id": "look-steer-q", "kind": "steer", "program": Q, "at": NOW - 30, "attempted": True,
             "receipt": {"delivery_state": "delivered"}, "why": "A pre-Mail steer."},
        ]}), encoding="utf-8")
        _journal(state / "actions.sqlite3", [
            ("steer-r", "J1", 0, json.dumps({"id": "journal-steer-r", "kind": "steer", "program": R,
                                             "at": NOW - 20, "attempted": True,
                                             "receipt": {"delivery_state": "sent",
                                                         "message_id": message_id}})),
            ("start-1", "J1", 0, json.dumps({"id": "journal-start-1", "kind": "start", "program": P,
                                             "at": NOW - 20, "attempted": True})),
            ("duplicate", "J2", 0, json.dumps({"id": "journal-steer-r", "kind": "steer", "program": R,
                                               "at": NOW - 20, "attempted": True,
                                               "receipt": {"delivery_state": "sent",
                                                           "message_id": message_id}})),
        ])
        report = import_notes(store, queue_note((P, Q, R)), ladders_file.read_text(), crunch_file,
                              dry_run=False, state_dir=state)
        assert not report.get("errors"), report
        directives = {row["directive_id"]: row for row in rows(store, "alloc_directives")}
        actuations = {row["actuation_id"]: row for row in rows(store, "alloc_actuations")}
        mailed = actuations["look-steer-p"]
        assert mailed["kind"] == "steer" and mailed["message_id"] == str(message_id)
        assert mailed["directive_id"] == "legacy-directive:look-steer-p"
        assert directives[mailed["directive_id"]]["disposition"] == "superseded"
        assert len(directives[mailed["directive_id"]]["payload_sha256"]) == 64
        premail = actuations["look-steer-q"]
        assert (premail["kind"], premail["directive_id"], premail["message_id"]) == ("policy_sync", None, None)
        legacy = json.loads(premail["detail_json"])
        assert legacy["legacy_kind"] == "steer" and legacy["legacy"]["why"] == "A pre-Mail steer."
        journaled = actuations["journal-steer-r"]
        assert journaled["message_id"] == str(message_id)
        assert directives[journaled["directive_id"]]["disposition"] == "effective"
        assert sum(1 for row in rows(store, "alloc_actuations") if row["actuation_id"] == "journal-steer-r") == 1
        slots = {row["slot"] for row in rows(store, "alloc_actuations", "WHERE look_id='J1'")}
        assert slots == {0, 1}
        assert len(rows(store, "msg_messages")) == messages_before
        assert foreign_key_check(store) == []


def test_actions_journal_malformed_payload_is_zero_writes(tmp_path):
    q, ladders_file, crunch_file = legacy_files(tmp_path)
    state = tmp_path / "legacy"
    (state / "looks").mkdir(parents=True)
    _journal(state / "actions.sqlite3", [("bad", "J", 0, "{not json")])
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        before = fingerprint(store)
        report = import_notes(store, q.read_text(), ladders_file.read_text(), crunch_file,
                              dry_run=False, state_dir=state)
        assert any("actions.sqlite3" in error for error in report.get("errors") or ()), report
        assert fingerprint(store) == before


# --------------------------------------------------------------------------- WO-1 · state.json field map


def test_state_json_migrates_loop_dwell_credit_and_unrooted_queue_rows(tmp_path):
    _, ladders_file, crunch_file = legacy_files(tmp_path)
    state = tmp_path / "legacy"
    (state / "looks").mkdir(parents=True)
    unrooted = "queue:" + "0123456789abcdef"
    (state / "state.json").write_text(json.dumps({
        "mode": "acting", "last_look_at": NOW - 60, "last_look_id": "look:legacy",
        "chatgpt_edge_anchor": NOW - 900, "chatgpt_edge_reset_at": NOW + 900,
        "openrouter_dollars_a_day": 12.5,
        "programs": {
            P: {"window_ledger": {"window-1": {"spent": 3}}, "demand_exposure": [[NOW - 30, 1]],
                "stand_since": NOW - 3600, "last_steer_at": NOW - 7200, "line_change_at": NOW - 1200,
                "line_credit_initialized": True, "started_root": P, "start_attempted": True},
            unrooted: {"stand_since": NOW - 7200, "line_credit_initialized": 0},
        }}), encoding="utf-8")
    (state / "settings.json").write_text(json.dumps({"claude_reserve_points_a_day": 4.5}), encoding="utf-8")
    note = ("```yaml\nallocator_queue:\n"
            f'  - program: "{P}"\n    words: "{P}"\n'
            f'  - program: "{unrooted}"\n    words: "an unrooted queue row"\n```\n')
    with database(tmp_path / "engine.sqlite3") as (store, _):
        report = import_notes(store, note, ladders_file.read_text(), crunch_file, dry_run=False, state_dir=state)
        assert not report.get("errors"), report
        look = rows(store, "alloc_look_state", "WHERE scope='*'")[0]
        assert look["last_look_id"] == "look:legacy"
        assert (look["chatgpt_edge_anchor"], look["chatgpt_edge_reset_at"]) == (NOW - 900, NOW + 900)
        assert (look["openrouter_dollars_a_day"], look["claude_reserve_points_a_day"]) == (12.5, 4.5)
        rooted = rows(store, "alloc_queue", "WHERE queue_key=?", (P,))[0]
        assert (rooted["stand_since"], rooted["last_steer_at"], rooted["line_change_at"]) == (
            NOW - 3600, NOW - 7200, NOW - 1200)
        assert rooted["line_credit_initialized"] == 1 and rooted["start_attempted"] == 1
        assert rooted["started_root"] == P
        assert json.loads(rooted["window_ledger_json"])["window-1"]["spent"] == 3
        unrooted_row = rows(store, "alloc_queue", "WHERE queue_key=?", (unrooted,))[0]
        assert unrooted_row["program"] is None
        assert (unrooted_row["stand_since"], unrooted_row["line_credit_initialized"]) == (NOW - 7200, 0)


@pytest.mark.parametrize("programs", [
    {"not-a-handle": {"stand_since": NOW}},
    {P: {"started_root": "PROG01"}},
    {P: {"stand_since": "soon"}},
], ids=["invalid-key", "invalid-started-root", "invalid-dwell"])
def test_state_json_invalid_handles_fail_closed_with_zero_writes(tmp_path, programs):
    _, ladders_file, crunch_file = legacy_files(tmp_path)
    state = tmp_path / "legacy"
    (state / "looks").mkdir(parents=True)
    (state / "state.json").write_text(json.dumps({"programs": programs}), encoding="utf-8")
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        before = fingerprint(store)
        report = import_notes(store, queue_note((P,)), ladders_file.read_text(), crunch_file,
                              dry_run=False, state_dir=state)
        assert report.get("errors"), report
        assert fingerprint(store) == before


def test_invalid_queue_and_spike_handles_append_errors_instead_of_raising(tmp_path):
    _, ladders_file, crunch_file = legacy_files(tmp_path)
    broken_queue = '```yaml\nallocator_queue:\n  - program: "PROG1"\n```\n'
    broken_spike = ('```yaml\nallocator_queue:\n  - program: "PROG01"\nspikes:\n'
                    '  - {from: "2026-12-11T00:00:00Z", release_by: "2026-12-12T00:00:00Z", pace: 0.5,'
                    '     for: ["NOTACORE"]}\n```\n')
    with database(tmp_path / "engine.sqlite3", old=True) as (store, _):
        for note in (broken_queue, broken_spike):
            before = fingerprint(store)
            report = import_notes(store, note, ladders_file.read_text(), crunch_file, dry_run=False)
            assert report.get("errors"), report
            assert fingerprint(store) == before


# --------------------------------------------------------------------------- WO-1 · anti-clobber + ladders_revision


def test_anti_clobber_keeps_post_cutover_edits_and_skipped_ladder_rungs(tmp_path):
    q, ladders_file, crunch_file = legacy_files(tmp_path)
    source = queue_note((P, Q))
    with database(tmp_path / "engine.sqlite3") as (store, _):
        first = import_notes(store, source, ladders_file.read_text(), crunch_file, dry_run=False)
        assert not first.get("errors"), first

        def revision():
            return rows(store, "alloc_look_state", "WHERE scope='*'")[0]["ladders_revision"]

        assert revision() >= 1
        before = fingerprint(store)
        again = import_notes(store, source, ladders_file.read_text(), crunch_file, dry_run=False)
        assert fingerprint(store) == before and not again.get("skipped_newer_in_db")
        assert revision() == 1
        grown = ladders_file.read_text().replace("acceptable: [ds41go-flash]",
                                                 "acceptable: [ds41go-flash, ds41ollama-flash]")
        moved = import_notes(store, source, grown, crunch_file, dry_run=False)
        assert not moved.get("errors"), moved
        assert revision() == 2
        assert "ds41ollama-flash" in [row["agent"] for row in
                                      rows(store, "alloc_ladder_rungs", "WHERE tier='acceptable'")]
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_queue SET note='Newer Dan edit', version=version+1, updated_at=?",
                       (NOW + 100000,))
            tx.execute("UPDATE alloc_queue SET note='Operator edit', updated_by='operator', "
                       "version=version+1, updated_at=? WHERE program=?", (NOW, Q))
        clobber = import_notes(store, queue_note((P, Q)), ladders_file.read_text(), crunch_file, dry_run=False)
        assert rows(store, "alloc_queue", "WHERE program=?", (P,))[0]["note"] == "Newer Dan edit"
        assert rows(store, "alloc_queue", "WHERE program=?", (Q,))[0]["note"] == "Operator edit"
        assert "alloc_queue" in json.dumps(clobber["skipped_newer_in_db"])
        # A rung-only post-cutover edit is not wiped by the original source's rung set.
        with store.write("alloc") as tx:
            tx.execute("DELETE FROM alloc_ladder_rungs WHERE ladder_id='global:*:implementers'")
            tx.execute("INSERT INTO alloc_ladder_rungs(ladder_id,tier,ordinal,agent,model,effort,account,"
                       "route_pool,cash_route_ok,banned) VALUES "
                       "('global:*:implementers','preferred',0,'operator-seat','','','','',0,0)")
            tx.execute("UPDATE alloc_ladders SET updated_by='operator', updated_at=?, version=version+1 "
                       "WHERE ladder_id='global:*:implementers'", (NOW,))
        before_rungs = revision()
        blocked = import_notes(store, queue_note((P, Q)), ladders_file.read_text(), crunch_file, dry_run=False)
        assert [row["agent"] for row in rows(store, "alloc_ladder_rungs", "WHERE ladder_id="
                                             "'global:*:implementers' AND tier='preferred'")] == ["operator-seat"]
        assert "alloc_ladders:global:*:implementers" in blocked["skipped_newer_in_db"]
        assert revision() == before_rungs


# --------------------------------------------------------------------------- WO-1 · live-input helpers


def test_live_input_helpers_resolve_and_fail_closed(tmp_path, monkeypatch):
    migrate = api("engine.alloc.migrate")
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "custom"))
    assert need(migrate, "default_state_dir")() == tmp_path / "custom"
    monkeypatch.delenv("OC_ALLOCATOR_STATE")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert need(migrate, "default_state_dir")() == tmp_path / "xdg" / "opencode-companion" / "allocator"

    class Stub:
        def __init__(self, *, fail=False, note="```yaml\nallocator_queue: []\n``` &amp; more"):
            self.fail, self.note, self.calls = fail, note, []

        async def read_note(self, handle):
            self.calls.append(handle)
            if self.fail:
                raise OSError("Workflowy is offline")
            return ("page", self.note)

    stub = Stub()
    queue_text, ladders_text = need(migrate, "read_live_notes")(wf=stub)
    assert queue_text.startswith("```yaml") and queue_text.endswith("& more")
    assert ladders_text.startswith("```yaml") and stub.calls == ["[ap:153CP4]", "[ap:UM3CSW]"]
    for broken in (Stub(fail=True), Stub(note=None)):
        with pytest.raises(api().CoverageError):
            need(migrate, "read_live_notes")(wf=broken)

    explicit = need(migrate, "resolve_live_inputs")(queue_file="q", ladders_file="l")
    assert explicit == {"queue_note": "q", "ladders_note": "l", "state_dir": None,
                        "used_live_workflowy": False}
    live_stub = Stub()
    live = need(migrate, "resolve_live_inputs")(wf=live_stub)
    assert live["used_live_workflowy"] is True and live["queue_note"].endswith("& more")
    assert live["state_dir"] == tmp_path / "xdg" / "opencode-companion" / "allocator"
    one_file = need(migrate, "resolve_live_inputs")(queue_file="q", wf=Stub())
    assert one_file["used_live_workflowy"] is True and one_file["queue_note"] == "q"
    assert one_file["ladders_note"].startswith("```yaml")
    offline = need(migrate, "resolve_live_inputs")(allow_offline_test=True)
    assert offline["used_live_workflowy"] is False and offline["state_dir"] is None


# --------------------------------------------------------------------------- WO-2 · report spikes + active holds


def test_allocator_report_groups_spikes_and_keeps_only_active_holds(tmp_path):
    from engine.room import Room
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store, program=P)
        insert(store, "alloc_spikes", spike_id="spike-1", label="boom", starts_at=NOW, release_by=NOW + 3600,
               pace=0.5, note="", updated_at=NOW, updated_by="fixture")
        insert(store, "alloc_spike_programs", spike_id="spike-1", program=P)
        insert(store, "alloc_spike_families", spike_id="spike-1", family="claude")
        hold(store, release_kind="sealed", reason_text="Wait for both blockers")
        for blocker in (Q, R):
            insert(store, "alloc_hold_blockers", hold_id="hold-1", blocker_program=blocker)
        report = unwrap(need(Room.over(store), "allocator_report")())
        assert report["schema"] == "allocator_report/1"
        assert report["spikes"][0]["programs"] == [P] and report["spikes"][0]["families"] == ["claude"]
        program = report["programs"][0]
        assert program["active_hold"]["hold_id"] == "hold-1"
        assert sorted(program["active_hold"]["blockers"]) == sorted([Q, R])
        assert report["generation"]["hold_versions"] == {"hold-1": 1}
        writer.lift_hold(hold_id="hold-1", reason="Dan lifted it", now=NOW + 10)
        lifted = unwrap(need(Room.over(store), "allocator_report")())
        assert lifted["programs"][0]["active_hold"] is None
        assert lifted["generation"]["hold_versions"] == {}


# --------------------------------------------------------------------------- WO-6 · mirror flock + generation


def test_mirror_flock_is_held_through_the_push_and_generation_matches_the_yaml(tmp_path, monkeypatch):
    from engine.store import Store
    render = api("engine.alloc.render")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "engine.sqlite3"
    with database(path) as (store, _):
        queue(store, note="generation one")
    entered, release, log = threading.Event(), threading.Event(), []

    class SlowMirror:
        def __init__(self, name, owner):
            self.name, self.owner = name, owner

        async def edit_note(self, handle, *args, **kwargs):
            assert not self.owner.db.in_transaction, "The mirror push ran inside a SQLite transaction"
            log.append((self.name, "push-start"))
            if self.name == "A":
                entered.set()
                assert release.wait(20), "The slow writer never finished"
            log.append((self.name, "pushed", kwargs.get("note", args[-1] if args else "")))
            return {"success": True}

    results: dict = {}

    def writer(name, store):
        results[name] = finish(need(render, "sync_queue_mirror")(store, SlowMirror(name, store)))

    with Store.open(path) as store_a, Store.open(path) as store_b:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(writer, "A", store_a)
            assert entered.wait(20), "Writer A never reached its push"
            with store_b.write("alloc") as tx:
                tx.execute("UPDATE alloc_queue SET note='generation two', version=version+1")
            second = pool.submit(writer, "B", store_b)
            time.sleep(0.5)
            assert not any(entry[0] == "B" for entry in log), "Writer B pushed while A held the page flock"
            release.set()
            first.result(timeout=30)
            second.result(timeout=30)
    assert [entry[0] for entry in log if entry[1] == "pushed"] == ["A", "B"]
    assert results["A"]["mirror_synced"] and results["B"]["mirror_synced"]
    text_a = next(entry[2] for entry in log if entry[:2] == ("A", "pushed"))
    text_b = next(entry[2] for entry in log if entry[:2] == ("B", "pushed"))
    assert "generation one" in text_a and "generation two" in text_b
    assert int(re.search(r"mirror_generation: (\d+)", text_a).group(1)) == results["A"]["mirror_generation"]
    assert int(re.search(r"mirror_generation: (\d+)", text_b).group(1)) == results["B"]["mirror_generation"]
    assert results["A"]["mirror_generation"] != results["B"]["mirror_generation"]


# --------------------------------------------------------------------------- WO-7 · banned rungs, roles, overlays


def test_ladders_exclude_banned_rungs_keep_inherited_roles_and_filter_overlay_scope(tmp_path):
    from engine.room import Room
    render = api("engine.alloc.render")
    ladder = "global:*:implementers"
    with database(tmp_path / "engine.sqlite3") as (store, _):
        insert(store, "alloc_ladders", ladder_id=ladder, scope_kind="global", scope_key="*",
               ladder_name="implementers", roles_json=json.dumps(["implementer"]), updated_at=NOW,
               updated_by="fixture", source="dan")
        for tier, ordinal, agent, cash, banned in (("preferred", 0, "banned-seat", 0, 1),
                                                   ("acceptable", 0, "good-seat", 0, 0),
                                                   ("preferred", 1, "cash-seat", 1, 1)):
            insert(store, "alloc_ladder_rungs", ladder_id=ladder, tier=tier, ordinal=ordinal, agent=agent,
                   cash_route_ok=cash, banned=banned)
        program_ladder = f"program:{P}:implementers"
        insert(store, "alloc_ladders", ladder_id=program_ladder, scope_kind="program", scope_key=P,
               ladder_name="implementers", roles_json="[]", updated_at=NOW, updated_by="fixture", source="dan")
        insert(store, "alloc_ladder_rungs", ladder_id=program_ladder, tier="preferred", ordinal=0,
               agent="program-seat")
        boom = "crunch_overlay:boom:implementers"
        insert(store, "alloc_ladders", ladder_id=boom, scope_kind="crunch_overlay", scope_key="boom",
               ladder_name="implementers", roles_json="[]", updated_at=NOW, updated_by="fixture", source="dan")
        insert(store, "alloc_ladder_rungs", ladder_id=boom, tier="preferred", ordinal=0, agent="boom-seat",
               cash_route_ok=1)
        room = Room.over(store)
        resolved = unwrap(need(room, "allocator_ladders")(program=P, resolved=True))
        entry = resolved["ladders"]["implementers"]
        assert entry["preferred"] == ["program-seat"]
        assert entry["roles"] == ["implementer"], "An empty program roles list must inherit the global roles"
        assert "banned-seat" not in json.dumps(resolved) and "cash-seat" not in json.dumps(resolved)
        assert resolved["cash_routes"] == []
        overlays = unwrap(need(room, "allocator_ladders")(overlay_scope="boom"))
        assert [item["ladder_id"] for item in overlays["items"]] == [boom]
        mirror = render.render_ladders_mirror(render._ladders_snapshot(store))
        assert "banned-seat" not in mirror and "good-seat" in mirror


# --------------------------------------------------------------------------- WO-10 · perform_look forwarding


def test_perform_look_records_the_actuation_and_every_program_ledger(tmp_path, monkeypatch):
    import oc_allocator_loop as loop
    from test_w6_alloc_p5_loop_cockpit import look_inputs, state_from_room
    f, _fallback = look_inputs("steer")
    allocated = f["programs"]["programs"][0]
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store, words=allocated["words"])
        writer.set_policy(P, lines_cap=1, source="seed", updated_by="fixture", now=NOW - 900)
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET loop_mode='acting',acting_on_json='[\"*\"]',"
                       "spend_cursor_at=?,spend_started_at=NULL,spend_seen_json=?,look_at=? WHERE scope='*'",
                       (NOW - 900, json.dumps({"already-charged": NOW - 1000}), NOW - 900))
        writer.mail = live_mail(store)
        state = state_from_room(store)
        state["programs"][P].update(since=NOW - 3000, last_steer_at=NOW - 7200, line_change_at=NOW - 1200,
                                    line_credit_initialized=True,
                                    window_ledger={"window-1": {"spent": 3}})

        def decision(problem, previous, **kwargs):
            result = loop.greedy_fill(problem)
            for row in result["programs"]:
                row.update(state="running", lines=2, wait=None, why="The deterministic acceptance choice.")
            return result

        monkeypatch.setattr(loop, "decide", decision)
        monkeypatch.setattr(loop, "_launch", lambda *a, **k: {"exit_code": 0, "stdout": "{}", "stderr": "",
                                                             "error": None})
        f["prices"].pop("spend", None)
        f["prices"]["priced_cells"] = [
            {"id": "already-charged", "timestamp": NOW - 1000, "program": P, "cost": 3,
             "pool": "zai:main", "unit": "credits", "role": "implementer"},
        ]
        seen = {"directive": [], "checkpoint": []}
        actual_directive = api().Allocator.commit_directive_and_notify

        def observe_directive(self, *args, **kw):
            seen["directive"].append(dict(kw))
            return actual_directive(self, *args, **kw)

        monkeypatch.setattr(api().Allocator, "commit_directive_and_notify", observe_directive)
        actual_checkpoint = api().Allocator.commit_look_checkpoint

        def observe_checkpoint(self, *args, **kw):
            seen["checkpoint"].append(dict(kw))
            return actual_checkpoint(self, *args, **kw)

        monkeypatch.setattr(api().Allocator, "commit_look_checkpoint", observe_checkpoint)
        record, finished_state, cockpit = loop.perform_look(
            f["windows"], f["programs"], f["prices"], f["running"], state, tmp_path / "artifacts", NOW,
            allocator=writer)
        assert seen["directive"], "perform_look committed no steer at all"
        call = seen["directive"][0]
        actuation = call.get("actuation")
        assert isinstance(actuation, api().ActuationRecord), "The steer must carry its own ActuationRecord"
        assert (actuation.actuation_id, actuation.look_id, actuation.slot) == (
            call["actuation_id"], call["look_id"], call["slot"])
        assert (actuation.kind, actuation.subject, actuation.mode) == ("steer", P, "live")
        assert actuation.line_changed == 1 and actuation.seat_changed in (0, 1)
        assert isinstance(actuation.credit_at_change, dict)
        assert isinstance(actuation.line_credit_at_change, dict)
        assert actuation.detail["why"] and actuation.detail["loop_mode"] == "acting"
        checkpoint = seen["checkpoint"][0]["programs"]
        entry = checkpoint[P]
        live_program = finished_state["programs"][P]
        assert live_program["since"] in (NOW - 3000, NOW)
        assert entry["stand_since"] == live_program["since"]
        assert entry["last_steer_at"] == live_program["last_steer_at"] == NOW
        assert entry["line_change_at"] == live_program["line_change_at"] == NOW
        assert entry["line_credit_initialized"] == 1
        assert entry["window_ledger"] == {"window-1": {"spent": 3}}
        assert "demand_exposure" not in entry, "This fixture programs no demand; the dwell ledger still travels"


def test_loop_state_readers_restore_dwell_and_credit_fields(tmp_path):
    from engine.room import Room
    from engine.store import Store
    import oc_allocator_loop as loop
    path = tmp_path / "engine.sqlite3"
    with database(path) as (store, _):
        queue(store, program=P)
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_queue SET stand_since=?, last_steer_at=?, line_change_at=?, "
                       "line_credit_initialized=1 WHERE queue_key=?", (NOW - 100, NOW - 200, NOW - 300, P))
    with Store.reader(path) as reader:
        room = Room.over(reader)
        programs = unwrap(need(room, "allocator_loop_state")())["programs"]
        assert (programs[P]["stand_since"], programs[P]["last_steer_at"],
                programs[P]["line_change_at"]) == (NOW - 100, NOW - 200, NOW - 300)
        assert programs[P]["line_credit_initialized"] == 1
        restored = loop._load_loop_state(reader)["programs"][P]
        assert (restored["since"], restored["last_steer_at"], restored["line_change_at"]) == (
            NOW - 100, NOW - 200, NOW - 300)
        assert restored["line_credit_initialized"] is True


# --------------------------------------------------------------------------- WO-12 · compose_steer closed families


def test_compose_steer_emits_closed_families_for_records_and_raw_rows():
    from engine.alloc.models import DirectiveRecord
    compose = need(api("engine.alloc.render"), "compose_steer")
    record = DirectiveRecord(directive_id="directive-1", payload_sha256="a" * 64, look_id="look-1",
                             program=P, verb="run", disposition="effective", has_closed_families=1,
                             closed_families=("claude", "chatgpt"))
    assert "closed families: claude, chatgpt" in compose(record)
    raw = {"program": P, "verb": "run", "has_closed_families": 1,
           "closed_families_json": json.dumps(["claude", "chatgpt"])}
    assert "closed families: claude, chatgpt" in compose(raw)
    assert "closed families" not in compose({**raw, "has_closed_families": 0})
