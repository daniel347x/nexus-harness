"""nexus-data's export (oc_export, oc_export_layout, oc_export_git, oc_export_manifest) against Destination 2 U9-P4.

A fake daemon (records, renders, ancestors), contract Room stand-in, and a real Git repository in a temporary folder;
no live Workflowy, no live nexus-data, no live engine.sqlite3.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

import oc_export as E
import oc_export_layout as L
import oc_export_manifest as M
from oc_export_git import Repo
from test_oc_export_no_record_kind_or_journal import FakeRoom

T0 = 1795904842.0           # 2026-11-28 22:27:22 UTC (17:27 Eastern)


# ----------------------------------------------------------------------------- a fake daemon

class FakeSource:
    def __init__(self):
        self.nodes: dict[str, dict] = {}
        self.renders = 0

    def add(self, node_id, name, parent=None, note="", created=T0, priority=None, completed=False):
        siblings = [n for n in self.nodes.values() if n["parent_id"] == parent]
        self.nodes[node_id] = {"id": node_id, "name": name, "note": note, "parent_id": parent,
                               "priority": priority if priority is not None else 100 * (len(siblings) + 1),
                               "createdAt": created, "modifiedAt": created, "completed": completed}
        return node_id

    def subtree(self, root):
        out, stack = [], [root]
        while stack:
            nid = stack.pop()
            out.append(self.nodes[nid])
            stack += [n["id"] for n in self.nodes.values() if n["parent_id"] == nid]
        return out

    async def records(self, handle):
        if handle.startswith("[ap:"):
            target = handle[4:-1].upper()
            match = next((n["id"] for n in self.nodes.values() if L.ap_of(n["name"]) == target), None)
            if match is None:
                raise E.ExportFailed(f"node.export {handle}: Node not found", code="not_found",
                                     error={"code": "not_found", "message": "Node not found"})
            handle = match
        if handle not in self.nodes:
            raise E.ExportFailed(f"node.export {handle}: Node not found", code="not_found",
                                 error={"code": "not_found", "message": "Node not found"})
        return [dict(n) for n in self.subtree(handle)]

    def md(self, nid, depth=1):
        node = self.nodes[nid]
        lines = [f"{'#' * min(depth, 6)} {node['name']}"] + ([node["note"]] if node["note"] else [])
        kids = sorted((n for n in self.nodes.values() if n["parent_id"] == nid and not n["completed"]),
                      key=lambda n: n["priority"])
        for kid in kids:
            lines.append(self.md(kid["id"], depth + 1))
        return "\n\n".join(lines)

    async def render(self, node_id, *, alone=False):
        self.renders += 1
        node = self.nodes[node_id]
        if alone:
            return f"# {node['name']}" + (f"\n\n{node['note']}" if node["note"] else "")
        return self.md(node_id)

    async def ancestors(self, handle):
        if handle.startswith("[ap:"):
            target = handle[4:-1].upper()
            handle = next((n["id"] for n in self.nodes.values() if L.ap_of(n["name"]) == target), "")
        chain, nid = [], handle
        while nid in self.nodes:
            chain.append({"id": nid, "name": self.nodes[nid]["name"]})
            nid = self.nodes[nid]["parent_id"]
        return list(reversed(chain))


def uid(n):
    return f"{n:08x}-0000-4000-8000-000000000000"


@pytest.fixture
def world(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    room = FakeRoom(
        cards={
            "EU5RD2": {
                "program": "[ap:EU5RD2]",
                "purpose_text": "A Git history.",
                "owed": {"items": []},
                "reports": [],
            }
        }
    )
    room.add_program("EU5RD2", kind="quick", export_opt_out=0)
    settings = E.Settings(repository=repo.path, cap=4000, configured=True)
    clock = {"now": T0 + 10_000}
    cut_ledger = tmp_path / "cuts.jsonl"
    exporter = E.Exporter(repo, src, settings, room=room, clock=lambda: clock["now"],
                          log=lambda *a: None, cut_ledger_path=cut_ledger)
    return {"repo": repo, "src": src, "ex": exporter, "clock": clock, "room": room, "cut_ledger": cut_ledger}


def program(src, core="EU5RD2", created=T0, title="QUICK PROGRAM · Program data on disk: a policy"):
    src.add(uid(0), "Manager-Session-336 #wfy-ns--local")
    src.nodes[uid(0)]["parent_id"] = None
    root = src.add(uid(1), f"[ap:{core}] ⚡ {title} #wfy-ns--local", parent=uid(0), note="program root note", created=created)
    src.add(uid(2), "[ap:CRD001] 📇 Card · Program data on disk", parent=root, note="Workflowy card note", created=created + 30)
    src.add(uid(3), "[ap:QC9R2T] ⚡ QUICK · the job", parent=root, note="the contract", created=created + 60)
    return root


def run(coro):
    return asyncio.run(coro)


def commits(repo):
    return int(repo.git("rev-list", "--count", "HEAD").strip())


def export(world, **kw):
    unit = E.Unit("program", uid(1), "EU5RD2")
    return run(world["ex"].export_unit(unit, reason=kw.pop("reason", "test"), **kw))


# ----------------------------------------------------------------------------- the layout and the date rule

def test_program_folder_uses_the_roots_creation_day_in_eastern_time():
    late = 1795923000.0  # 2026-11-29 03:30 UTC = 2026-11-28 22:30 Eastern
    assert L.program_folder(late, "EU5RD2", "[ap:EU5RD2] ⚡ QUICK PROGRAM · Program data on disk: x",
                            quick=True) == "programs/2026/11/quick/28--EU5RD2--program-data-on-disk"
    assert L.program_folder(late, "RT86BM", "PROGRAM · Claude host architecture — redesign", quick=False) \
        == "programs/2026/11/28--RT86BM--claude-host-architecture"
    assert L.promoted_folder("programs/2026/11/quick/28--RT86BM--x") == "programs/2026/11/28--RT86BM--x"


def test_folder_is_found_by_ap_id_never_by_todays_title(world):
    src = world["src"]
    program(src)
    first = export(world)
    assert first.folder == "programs/2026/11/quick/28--EU5RD2--program-data-on-disk"
    src.nodes[uid(1)]["name"] = "[ap:EU5RD2] ⚡ QUICK PROGRAM · Renamed entirely #wfy-ns--local"
    again = export(world)
    assert again.folder == first.folder


def test_slug_titles_and_idents():
    assert L.slug("Ünïcode — Stuff & things!", 32) == "unicode-stuff-things"
    assert len(L.slug("a" * 50, L.TITLE_CUT)) == 32
    assert L.ident(uid(9), "📇 Card") == "00000009"
    assert L.ident(uid(9), "[ap:qc9r2t] x") == "QC9R2T"
    assert L.ident_in("20261128-0840--DLGX8Z--the-job.md") == "DLGX8Z"
    assert L.ident_in("working-notes--GUBBSL") == "GUBBSL"
    assert L.ident_in("20261128-0840--3e03f393--card.md") == "3e03f393"
    assert L.is_dock("📁 Working notes #wfy-ns--local") and not L.is_dock("x #wfy-ns--deprecated")
    assert L.tags_of("a #b c #d #e-f") == ["d", "e-f"]


# ----------------------------------------------------------------------------- book or chapters

def test_small_program_is_a_book_with_card_from_room_and_header(world):
    src, repo = world["src"], world["repo"]
    program(src)
    out = export(world)
    assert out.error is None and out.commits == 1
    book = (repo.path / out.folder / "PROGRAM.md").read_text(encoding="utf-8")
    head = L.parse_header(book)
    assert head == {"node": uid(1), "ap": "EU5RD2", "program": "EU5RD2", "created": "2026-11-28T22:27:22Z",
                    "state": "live"}
    assert book.endswith("\n") and not book.endswith("\n\n")
    card = (repo.path / out.folder / "CARD.md").read_text(encoding="utf-8")
    assert card.startswith("---\nprogram: EU5RD2\ntitle: ⚡ QUICK PROGRAM · Program data on disk: a policy\nkind: quick\n"
                           "created: 2026-11-28\nnode: " + uid(1) + "\n---\n")
    assert "Purpose: A Git history." in card and L.CARD_FOOTER not in card
    assert not (repo.path / out.folder / "README.md").exists()


def test_past_the_cap_a_book_becomes_chapters_in_one_commit_and_never_goes_back(world):
    src, repo = world["src"], world["repo"]
    program(src)
    export(world)
    before = commits(repo)
    for n in range(10, 16):
        src.add(uid(n), f"[ap:R{n}AAA] ⚖️ RESULT · leg {n}", parent=uid(1), note="x" * 700,
                created=T0 + n * 60)
    out = export(world)
    assert commits(repo) == before + 1
    files = repo.ls_files(out.folder)
    assert f"{out.folder}/PROGRAM.md" not in files and f"{out.folder}/README.md" in files
    records = [f for f in files if f.rsplit("/", 1)[1][:8].isdigit()]
    assert len(records) == 8   # every visible direct child renders normally; CARD.md comes from Room.card(P)
    for n in range(10, 16):
        src.nodes.pop(uid(n))
    small = export(world)
    assert f"{small.folder}/PROGRAM.md" not in repo.ls_files(small.folder)  # one way


def test_a_dock_inside_is_a_folder_with_its_own_readme(world):
    src, repo = world["src"], world["repo"]
    program(src)
    world["ex"].settings.cap = 10
    src.add(uid(20), "📁 Working notes #wfy-ns--local", parent=uid(1))
    src.add(uid(21), "[ap:HELPER] ⚡ HELPER · H1 · the composer", parent=uid(20), note="found", created=T0 + 300)
    out = export(world)
    files = repo.ls_files(out.folder)
    assert f"{out.folder}/working-notes--00000014/README.md" in files
    assert any(f.startswith(f"{out.folder}/working-notes--00000014/") and "--HELPER--" in f for f in files)
    readme = (repo.path / out.folder / "README.md").read_text(encoding="utf-8")
    assert "(<working-notes--00000014/README.md>)" in readme and "## Index" in readme


# ----------------------------------------------------------------------------- names fixed at birth

def test_a_record_keeps_its_birth_name_when_retitled(world):
    src, repo = world["src"], world["repo"]
    program(src)
    world["ex"].settings.cap = 10
    out = export(world)
    job = [f for f in repo.ls_files(out.folder) if "--QC9R2T--" in f]
    assert len(job) == 1 and job[0].endswith("--QC9R2T--quick-the-job.md")
    src.nodes[uid(3)]["name"] = "[ap:QC9R2T] ⚖️ RESULT · the job, now a result"
    export(world)
    assert [f for f in repo.ls_files(out.folder) if "--QC9R2T--" in f] == job
    text = (repo.path / job[0]).read_text(encoding="utf-8")
    assert "now a result" in text


def test_the_path_length_cut_at_250():
    deep = "programs/2026/11/28--RT86BM--claude-host-architecture/" + "/".join(["working-notes-xxxxxxx--GUBBSL"] * 4)
    name = L.record_file_name(T0, uid(5), "[ap:ABCDEF] " + "a long title " * 8, parent_path=deep,
                              repo_windows=r"E:\__daniel347x\__Dan_Root\__repos\nexus-data")
    full = r"E:\__daniel347x\__Dan_Root\__repos\nexus-data" + "\\" + deep.replace("/", "\\") + "\\" + name
    assert len(full) <= 250 and name.startswith("20261128-1727--ABCDEF")


# ----------------------------------------------------------------------------- commits & housekeeping

def test_a_run_that_changed_nothing_makes_no_commit(world):
    src, repo = world["src"], world["repo"]
    program(src)
    export(world)
    before = commits(repo)
    out = export(world)
    assert out.commits == 0 and commits(repo) == before


def test_a_killed_run_repeats_cleanly(world, monkeypatch):
    src, repo = world["src"], world["repo"]
    program(src)
    world["ex"].settings.cap = 10
    calls = {"n": 0}
    real = src.render

    async def dies(node_id, *, alone=False):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("killed")
        return await real(node_id, alone=alone)

    monkeypatch.setattr(src, "render", dies)
    before = commits(repo)
    out = export(world)
    assert out.error and commits(repo) == before and not repo.staged()
    monkeypatch.setattr(src, "render", real)
    again = export(world)
    assert again.error is None and commits(repo) == before + 1
    assert not list(repo.path.rglob("*.nexus-tmp"))


def test_the_commit_message_has_reason_and_no_journal_through(world):
    src, repo = world["src"], world["repo"]
    program(src)
    export(world, reason="now: first look")
    message = repo.head_message()
    assert message.startswith("EU5RD2 · Program data on disk · ")
    assert "Reason: now: first look" in message
    assert "Journal-Through:" not in message


@pytest.mark.parametrize("auto", [True, False])
def test_housekeeping_runs_idle_priority_with_ref_lock_timeouts_and_no_writer_lock(tmp_path, monkeypatch, auto):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("oc_export_git.subprocess.run", fake_run)
    repo.housekeeping(auto=auto)
    assert len(seen) == 1
    cmd, kwargs = seen[0]
    assert "gc" in cmd and ("--auto" in cmd) is auto and "--quiet" in cmd
    assert "core.filesRefLockTimeout=10000" in cmd and "core.packedRefsTimeout=10000" in cmd
    assert "timeout" not in kwargs
    assert repo._lock is None and repo._run_lock is None


def test_plain_housekeeping_packs_a_small_view_without_changing_gc_auto(world):
    repo = world["repo"]
    program(world["src"])
    export(world)
    head = repo.head()
    assert "\npacks: 0\n" in repo.git("count-objects", "-v")
    repo.housekeeping(auto=False)
    after = dict(line.split(": ", 1) for line in repo.git("count-objects", "-v").splitlines())
    assert int(after["packs"]) > 0 and int(after["count"]) == 0
    assert repo.head() == head and repo.git("config", "--get", "gc.auto").strip() == "0"


@pytest.mark.parametrize("with_view", [False, True])
@pytest.mark.parametrize("sweep", [False, True])
def test_cmd_run_housekeeping_covers_both_repositories_only_after_sweep_unlocks(
    world, tmp_path, monkeypatch, with_view, sweep,
):
    repo, ex = world["repo"], world["ex"]
    view = tmp_path / "view" if with_view else None
    ex.settings.view_repository = view
    seen = []

    async def no_work(*args):
        return []

    async def with_source(repo, settings, body, **_kwargs):
        return await body(ex)

    def housekeeping(target, *, auto=True):
        assert repo._run_lock is None and repo._lock is None
        seen.append((target.path, auto))

    monkeypatch.setattr(E, "load_settings", lambda _path=None: ex.settings)
    monkeypatch.setattr(E, "open_repo", lambda settings, *, create, settings_file=None: repo)
    monkeypatch.setattr(E, "_memory_state_for_repo", lambda repo: None)
    monkeypatch.setattr(E, "with_source", with_source)
    monkeypatch.setattr(E, "publish_view", lambda *args, **kwargs: None)
    monkeypatch.setattr(E, "write_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(ex, "tick", no_work)
    monkeypatch.setattr(ex, "sweep", no_work)
    monkeypatch.setattr(ex, "sweep_due", lambda: False)
    monkeypatch.setattr(Repo, "housekeeping", housekeeping)
    assert E.cmd_run(SimpleNamespace(sweep=sweep)) == 0
    expected = [(repo.path, True)] + ([(view, False)] if with_view else [])
    assert seen == (expected if sweep else [])


def test_housekeeping_returns_with_a_pack_in_a_small_fixture(world):
    repo = world["repo"]
    blobs = []
    candidate = 0
    while len(blobs) < 32:
        text = f"housekeeping fixture {candidate}\n"
        candidate += 1
        data = text.encode("utf-8")
        digest = hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()
        if digest.startswith("17"):
            assert repo.git("hash-object", "-w", "--stdin", input_text=text).strip() == digest
            blobs.append(digest)
    tree = repo.git("mktree", input_text="".join(
        f"100644 blob {blob}\tfixture-{index:02d}\n" for index, blob in enumerate(blobs))).strip()
    commit = repo.git("commit-tree", tree, "-p", repo.head(), input_text="housekeeping fixture\n").strip()
    repo.git("update-ref", "HEAD", commit)
    before = repo.git("count-objects", "-v")
    assert "\npacks: 0\n" in before
    repo.housekeeping()
    after = dict(line.split(": ", 1) for line in repo.git("count-objects", "-v").splitlines())
    assert int(after["packs"]) > 0 and int(after["in-pack"]) >= len(blobs)
    assert repo.head() == commit


# ----------------------------------------------------------------------------- the promotion move

def test_a_promotion_makes_one_commit_of_renames_only(world):
    src, repo = world["src"], world["repo"]
    program(src)
    world["ex"].settings.cap = 10
    first = export(world)
    assert "/quick/" in first.folder
    head = repo.head()
    world["room"].add_program("EU5RD2", kind="full", export_opt_out=0)
    src.nodes[uid(1)]["name"] = "[ap:EU5RD2] PROGRAM · Program data on disk: a policy #wfy-ns--local"
    out = export(world)
    assert out.commits == 2 and "/quick/" not in out.folder
    move = repo.git("log", "--format=%H", f"{head}..HEAD").split()[-1]
    status = repo.git("show", "--format=", "--name-status", "-M", move).split("\n")
    assert status and all(line.startswith("R100") for line in status if line and "manifest.json" not in line)
    assert {line.split("\t")[-1] for line in status if "manifest.json" in line} == {"manifest.json", out.folder + "/manifest.json"}
    assert "Moved-From: " + first.folder in repo.git("log", "-1", "--format=%B", move)


def test_a_promotion_keeps_frozen_records_and_docks_in_the_manifest(world):
    """promote() commits the remapped manifest, and publish_manifests keeps carried-over frozen records & docks."""
    src, repo = world["src"], world["repo"]
    program(src)
    world["ex"].settings.cap = 10
    src.add(uid(20), "📁 Working notes #wfy-ns--local", parent=uid(1), note="where the work lives")
    src.add(uid(21), "[ap:HELPER] ⚡ HELPER · H1 · the composer #frozen", parent=uid(20), note="found", created=T0 + 300)
    src.add(uid(31), "[ap:FROZ01] 📨 Steer · finished #frozen", parent=uid(1), created=T0 + 500)
    first = export(world)
    assert first.error is None and "/quick/" in first.folder
    quick = json.loads((repo.path / first.folder / "manifest.json").read_text(encoding="utf-8"))
    frozen = next(record for record in quick["records"] if record["ap_id"] == "[ap:FROZ01]")
    helper = next(record for record in quick["records"] if record["ap_id"] == "[ap:HELPER]")
    dock = next(entry for entry in quick["docks"] if entry["path"].endswith("/working-notes--00000014"))
    for node_id in (uid(31), uid(20), uid(21)):
        src.nodes.pop(node_id)
    before = repo.head()
    world["room"].add_program("EU5RD2", kind="full", export_opt_out=0)
    src.nodes[uid(1)]["name"] = "[ap:EU5RD2] PROGRAM · Program data on disk: a policy #wfy-ns--local"
    out = export(world)
    assert out.error is None and out.commits == 2 and "/quick/" not in out.folder
    made = repo.git("log", "--format=%H", f"{before}..HEAD").split()
    assert len(made) == 2
    applied, promotion = made[0], made[1]

    def remap(path: str) -> str:
        return out.folder + path[len(first.folder):]

    for sha in (promotion, applied):
        unit = json.loads(repo.git("show", f"{sha}:{out.folder}/manifest.json"))
        by_path = {record["path"]: record for record in unit["records"]}
        for old in (frozen, helper):
            path = remap(old["path"])
            assert path in by_path and "/quick/" not in path
            assert by_path[path]["export_state"] == old["export_state"]
            assert by_path[path]["node_uuid"] == old["node_uuid"]
        assert [entry["path"] for entry in unit["docks"]] == [remap(dock["path"])]
        assert unit["folder"] == out.folder and unit["program_profile"] == "full"
    files = repo.ls_files(out.folder)
    assert remap(frozen["path"]) in files and remap(helper["path"]) in files
    assert not repo.ls_files(first.folder)


# ----------------------------------------------------------------------------- policy & removals

def test_export_opt_out_skips_a_program(world):
    src, repo = world["src"], world["repo"]
    program(src)
    world["room"].add_program("EU5RD2", kind="quick", export_opt_out=1)
    before = commits(repo)
    out = export(world)
    assert out.skipped == "export_opt_out" and commits(repo) == before


def test_absent_unfrozen_unarchived_record_is_removed_while_frozen_stays(world):
    src, repo = world["src"], world["repo"]
    program(src)
    world["ex"].settings.cap = 10
    src.add(uid(30), "[ap:GONE01] 💬 Q&A · garbage", parent=uid(1), created=T0 + 400)
    src.add(uid(31), "[ap:FROZ01] 📨 Steer · finished #frozen", parent=uid(1), created=T0 + 500)
    out = export(world)
    src.nodes.pop(uid(30))
    src.nodes.pop(uid(31))
    export(world)
    files = repo.ls_files(out.folder)
    assert not any("--GONE01--" in f for f in files)
    assert any("--FROZ01--" in f for f in files)
    readme = (repo.path / out.folder / "README.md").read_text(encoding="utf-8")
    assert "No longer in Workflowy here" in readme and "FROZ01" in readme


@pytest.mark.parametrize(("code", "message", "final"), [
    ("not_found", "handle absent", True),
    ("archived_node_read_only", "The source cannot be exported", True),
    ("operation_failed", "Node not found: did not resolve", False),
    ("temporarily_unavailable", "The source cannot be exported", False),
    ("frozen_target", "The source cannot be exported", False),
])
def test_cmd_run_forgets_archived_programs_but_reports_other_failures(world, tmp_path, monkeypatch, code, message, final):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    run(ex.now(uid(1), "before the archive deletes it", leaving=True, archive="program-EU5RD2.json"))
    head = repo.head()
    files = {path: repo.show(path) for path in repo.ls_files("programs")}
    renders = src.renders

    class Reply:
        async def call(self, family, verb, params):
            return json.dumps({"success": False, "error": {"code": code, "message": message}})

    source = E.Source(Reply(), repo.state_dir() / "render")
    monkeypatch.setattr(src, "records", source.records)
    settings_file = tmp_path / "export.json"
    status_file = tmp_path / "status.json"
    E.save_settings(ex.settings, settings_file)
    monkeypatch.setattr(ex, "sweep_due", lambda: False)

    async def fake_with_source(repo_arg, settings_arg, body, **_kw):
        return await body(ex)

    monkeypatch.setattr(E, "with_source", fake_with_source)
    rc = E.cmd_run(
        SimpleNamespace(sweep=False),
        settings_file=settings_file,
        status_file=status_file,
        memory_state_dir=tmp_path / "mem",
        send_notice=lambda **kw: ({"id": 1}, True),
    )
    assert rc == (0 if final else 1)
    assert (uid(1) not in ex.units()) is final
    assert repo.head() == head and src.renders == renders and not repo.staged()
    assert {path: repo.show(path) for path in repo.ls_files("programs")} == files


def test_sweep_forgets_an_archived_unit_and_keeps_files(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    first = export(world)
    head = repo.head()
    unit = ex.units()[uid(1)]

    async def archived(handle):
        raise E.ExportFailed("node.export: archived", code="archived_node_read_only",
                             error={"code": "archived_node_read_only", "message": "archived"})

    async def discover():
        return [unit]

    monkeypatch.setattr(src, "records", archived)
    monkeypatch.setattr(ex, "discover", discover)
    monkeypatch.setattr(ex, "write_starred", lambda: E.Outcome("STARRED.md"))
    monkeypatch.setattr(repo, "housekeeping", lambda: None)
    outcomes = run(ex.sweep())
    assert all(out.error is None for out in outcomes) and outcomes[0].skipped
    assert uid(1) not in ex.units()
    assert repo.head() == head and repo.ls_files(first.folder)


# ----------------------------------------------------------------------------- artifacts and dir

def test_non_report_artifacts_are_committed_with_their_program(world):
    src, repo = world["src"], world["repo"]
    program(src)
    out = export(world)
    path = repo.path / out.folder / "artifacts" / "diagrams"
    path.mkdir(parents=True)
    (path / "diagram.svg").write_text("<svg/>", encoding="utf-8")
    again = export(world)
    assert again.commits == 1 and f"{out.folder}/artifacts/diagrams/diagram.svg" in repo.ls_files(out.folder)


def test_dir_outside_any_program_is_a_reports_folder_of_its_own(world):
    src, repo = world["src"], world["repo"]
    src.add(uid(0), "Manager-Session-336 #wfy-ns--local")
    src.add(uid(50), "[ap:TODO01] a to-do", parent=uid(0))
    path = run(world["ex"].folder_for(uid(50)))
    assert path == repo.path / "reports/2026/11/TODO01" and path.is_dir()


@pytest.mark.parametrize("with_manifest", [False, True], ids=["pre-manifest", "unexported-units"])
def test_artifact_dir_finds_a_folder_by_its_name_under_each_kind_of_unit(tmp_path, with_manifest):
    repo = tmp_path / "nexus-data"
    made = {"FULL01": "programs/2026/11/28--RT86BM--claude-host/artifacts/FULL01",
            "QUICK1": "programs/2026/11/quick/28--EU5RD2--program-data/artifacts/QUICK1",
            "DOCK01": "docks/DOCKAA--research-notes-demo/artifacts/DOCK01",
            "LOOSE1": "reports/2026/11/LOOSE1",
            "3e03f393": "programs/2026/11/28--RT86BM--claude-host/artifacts/3e03f393"}
    for rel in made.values():
        (repo / rel).mkdir(parents=True)
    if with_manifest:
        (repo / "manifest.json").write_bytes(M.dump_manifest(M.empty_index_manifest("2026-12-12T00:00:00Z")))
    (repo / "programs/2026/11/28--RT86BM--claude-host/working-notes--GUBBSL/artifacts/NESTED").mkdir(parents=True)
    for ident, rel in made.items():
        assert E.artifact_dir(repo, ident) == repo / rel
    assert E.artifact_dir(repo, "ZZZZZZ") is None
    assert E.artifact_dir(repo, "NESTED") is None
    for bad in ("../x", "abc123", "ABCDEFG", "[ap:FULL01]", "", "FULL0/", None):
        with pytest.raises(ValueError):
            E.artifact_dir(repo, bad)
    (repo / "programs/2026/11/quick/28--RT86BM--claude-host/artifacts/FULL01").mkdir(parents=True)
    assert E.artifact_dir(repo, "FULL01") == repo / made["FULL01"]


def test_dir_with_a_token_names_the_folder_and_finds_it_again_wherever_the_page_is(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    path = run(ex.folder_for(uid(3), token="RPT001"))
    assert path == repo.path / "programs/2026/11/quick/28--EU5RD2--program-data-on-disk/artifacts/RPT001"
    src.add(uid(40), "[ap:RPT001] 🖼️ HTML report · the design", parent=uid(0))
    assert run(ex.folder_for(uid(40))) == path
    assert run(ex.folder_for("[ap:RPT001]", token="RPT001")) == path

    async def archived(handle):
        raise AssertionError("an existing folder named by the token needs no daemon call")
    monkeypatch.setattr(src, "ancestors", archived)
    assert run(ex.folder_for("[ap:RPT001]", token="RPT001")) == path
    with pytest.raises(ValueError):
        run(ex.folder_for(uid(3), token="../../x"))


def test_the_folder_is_found_not_recomputed_after_a_promotion(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    world["ex"].settings.cap = 10
    path = run(ex.folder_for(uid(3), token="RPT001"))
    (path / "index.html").write_text("<title>x</title> [ap:RPT001]", encoding="utf-8")
    with repo.foreground():
        ex.commit_artifact(path, title="A landed report", reason="Before promotion")
    export(world)
    world["room"].add_program("EU5RD2", kind="full", export_opt_out=0)
    out = export(world)
    assert "/quick/" not in out.folder and not path.exists()

    async def unreachable(handle):
        raise AssertionError("found by its name, never recomputed")
    monkeypatch.setattr(src, "ancestors", unreachable)
    again = run(ex.folder_for("[ap:RPT001]", token="RPT001"))
    assert again == repo.path / out.folder / "artifacts/RPT001" and (again / "index.html").is_file()


def test_commit_artifact_commits_one_folder_only(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    export(world)
    path = run(ex.folder_for(uid(3), token="RPT001"))
    (path / "index.html").write_text("<title>The design</title> [ap:RPT001]", encoding="utf-8")
    (path / "pictures").mkdir()
    (path / "pictures" / "map.svg").write_text("<svg/>", encoding="utf-8")
    (path / ".index.html.nexus-tmp").write_text("half", encoding="utf-8")
    (path / "huge.bin").write_bytes(b"x" * 200)
    monkeypatch.setattr(L, "ARTIFACT_LIMIT", 100)
    other = repo.path / "programs/2026/11/quick/28--EU5RD2--program-data-on-disk/unrelated.md"
    other.write_text("not this commit's", encoding="utf-8")
    repo.add([str(other.relative_to(repo.path))])
    before = commits(repo)
    sha = ex.commit_artifact(path, title="The design:\n edge cases", reason="oc.sh html land")
    assert sha == repo.head() and commits(repo) == before + 1
    rel = str(path.relative_to(repo.path))
    expected = [f"{rel}/index.html", f"{rel}/pictures/map.svg", "manifest.json",
                rel.split("/artifacts/", 1)[0] + "/manifest.json"]
    assert sorted(repo.git("show", "--format=", "--name-only", sha).split()) == sorted(expected)
    message = repo.head_message()
    assert message.startswith("RPT001 · HTML report · The design: edge cases\n\n")
    assert f"a  {rel}/index.html" in message and "Reason: oc.sh html land" in message
    assert "Journal-Through:" not in message
    assert not repo.staged()
    assert ex.commit_artifact(path, title="The design", reason="again") is None and commits(repo) == before + 1


def test_commit_artifact_records_removals_only_inside_its_own_folder(world):
    repo, ex = world["repo"], world["ex"]
    own = repo.path / "reports/2026/11/RPT001"
    other = repo.path / "reports/2026/11/RPT002"
    for folder in (own, other):
        folder.mkdir(parents=True)
        (folder / "index.html").write_text("<title>A report</title>", encoding="utf-8")
        (folder / "lead.json").write_text('{"markdown": "A former lead."}\n', encoding="utf-8")
        with repo.lock():
            ex.commit_artifact(folder, title="A report", reason="The original folder.")
    own_rel, other_rel = (folder.relative_to(repo.path).as_posix() for folder in (own, other))
    (own / "lead.json").unlink()
    (other / "lead.json").unlink()
    repo.remove([f"{other_rel}/lead.json"])
    before = commits(repo)
    with repo.lock():
        sha = ex.commit_artifact(own, title="A report", reason="The lead was removed.")
    assert sha and commits(repo) == before + 1
    assert repo.git("show", "--format=", "--name-status", sha).splitlines() == [f"D\t{own_rel}/lead.json"]
    assert f"{own_rel}/lead.json" not in repo.ls_files(own_rel + "/")
    assert f"{other_rel}/lead.json" in repo.ls_files(other_rel + "/")
    assert not (other / "lead.json").exists() and not repo.staged()
    with repo.lock():
        assert ex.commit_artifact(own, title="A report", reason="Unchanged.") is None


def test_commit_artifact_for_a_page_in_no_program_and_a_program_gone_from_workflowy(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    out = export(world)
    loose = src.add(uid(50), "[ap:LOOSE1] 🖼️ HTML report · a loose page", parent=uid(0))
    nowhere = run(ex.folder_for(loose))
    (nowhere / "index.html").write_text("<title>x</title> [ap:LOOSE1]", encoding="utf-8")
    assert ex.commit_artifact(nowhere, title="a loose page", reason="land") == repo.head()
    assert repo.ls_files("reports") == ["reports/2026/11/LOOSE1/index.html"]
    folder = run(ex.folder_for(uid(3), token="RPT002"))
    (folder / "index.html").write_text("<title>x</title> [ap:RPT002]", encoding="utf-8")

    async def gone(handle):
        raise E.ExportFailed(f"node.export {handle}: Node not found", code="not_found",
                             error={"code": "not_found", "message": "Node not found"})
    monkeypatch.setattr(src, "records", gone)
    assert export(world).skipped.startswith("gone from Workflowy")
    assert ex.commit_artifact(folder, title="the last report", reason="land") == repo.head()
    assert f"{out.folder}/artifacts/RPT002/index.html" in repo.ls_files(out.folder)


def test_commit_artifact_takes_only_an_artifact_folder_inside_the_repository(world, tmp_path):
    repo, ex = world["repo"], world["ex"]
    (tmp_path / "elsewhere" / "RPT001").mkdir(parents=True)
    (repo.path / "programs/2026/11/quick/28--EU5RD2--x/RPT001").mkdir(parents=True)
    for folder in (tmp_path / "elsewhere" / "RPT001", repo.path / "programs/2026/11/quick/28--EU5RD2--x/RPT001",
                   repo.path / "programs" / "2026", repo.path / "programs"):
        with pytest.raises(ValueError):
            ex.commit_artifact(folder, title="x", reason="x")


# ----------------------------------------------------------------------------- manifests fail closed

def test_a_pre_manifest_repository_with_export_content_is_refused_not_read_as_empty(world):
    repo, ex = world["repo"], world["ex"]
    assert ex._load_index() == M.empty_index_manifest(ex._load_index()["updated_at"])
    with repo.bulk():
        legacy = "programs/2026/11/28--OLD001--legacy/README.md"
        repo.write(legacy, b"# [ap:OLD001] A pre-manifest program\n")
        repo.add([legacy])
        repo.commit("Pre-manifest export content\n")
    with pytest.raises(M.ManifestMissingError) as exc_info:
        ex._load_index()
    assert "manifest-backfill" not in str(exc_info.value)


def test_a_missing_advertised_unit_manifest_raises_manifest_missing_error(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    out = export(world)
    with repo.bulk():
        repo.remove([f"{out.folder}/manifest.json"])
        repo.commit("drop unit manifest\n")
    with pytest.raises(M.ManifestMissingError) as exc_info:
        M.load_unit_manifest(repo, out.folder)
    assert "manifest-backfill" not in str(exc_info.value)


# ----------------------------------------------------------------------------- opted-in Docks & nested boundaries

def opted_in_dock(world, dock=uid(60), core="DOCKAA", name="[ap:DOCKAA] 📚 Research Notes Demo docs #wfy-ns"):
    src, ex = world["src"], world["ex"]
    src.add(uid(0), "Workflowy Root")
    src.add(dock, name, parent=uid(0), note="the Dock's description", created=T0)
    src.add(uid(61), "[ap:PAGEAA] The method", parent=dock, note="how it works", created=T0 + 100)
    ex.settings.docks = [d for d in ex.settings.docks if d["root_id"] != dock] + [{"core": core, "root_id": dock}]
    return dock


def test_opted_in_dock_is_kept_under_docks_and_unopted_dock_is_never_exported(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    dock = opted_in_dock(world)
    outcomes = run(ex.now(dock, "explicit export"))
    assert [o.folder for o in outcomes] == ["docks/DOCKAA--research-notes-demo"]
    files = repo.ls_files("docks")
    assert files == ["docks/DOCKAA--research-notes-demo/PROGRAM.md", "docks/DOCKAA--research-notes-demo/manifest.json"]
    assert L.parse_header((repo.path / files[0]).read_text(encoding="utf-8"))["program"] == "DOCKAA"

    unopted = src.add(uid(62), "[ap:DOCKBB] 📚 Notes #wfy-ns", parent=uid(0))
    assert run(ex.now(unopted, "not opted in")) == []


def test_a_program_inside_an_opted_in_dock_and_vice_versa_stay_separate(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    dock = opted_in_dock(world)
    program(src)
    src.nodes[uid(1)]["parent_id"] = dock
    out = run(ex.export_unit(E.Unit("dock", dock, "DOCKAA"), reason="test"))
    files = repo.ls_files(out.folder)
    assert f"{out.folder}/README.md" in files and f"{out.folder}/PROGRAM.md" not in files
    assert not any("EU5RD2" in f or "QC9R2T" in f for f in files)
    assert run(ex.units_for(uid(3)))[0].kind == "program"

    # Opted-in Dock inside a program stays out of the program
    src.nodes[uid(1)]["parent_id"] = uid(0)
    src.add(uid(70), "[ap:SCRTCH] 🧪 scratch #wfy-ns--local", parent=uid(1))
    src.add(uid(71), "[ap:INSIDE] a page in it", parent=uid(70))
    ex.settings.docks.append({"core": "SCRTCH", "root_id": uid(70)})
    p_out = export(world)
    p_files = repo.ls_files(p_out.folder)
    assert f"{p_out.folder}/README.md" in p_files and not any("SCRTCH" in f or "INSIDE" in f for f in p_files)
    assert run(ex.units_for(uid(71)))[0].kind == "dock"


def test_a_unit_gone_from_workflowy_is_forgotten_and_keeps_its_files(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    dock = opted_in_dock(world)
    run(ex.now(dock, "first"))

    async def gone(handle):
        raise E.ExportFailed(f"node.export {handle}: Node not found", code="not_found",
                             error={"code": "not_found", "message": "Node not found"})
    monkeypatch.setattr(src, "records", gone)
    out = run(ex.export_unit(E.Unit("dock", dock, "DOCKAA"), reason="sync"))
    assert out.skipped.startswith("gone from Workflowy") and out.error is None
    assert dock not in ex.units() and repo.ls_files("docks")


def test_export_earlier_commits_pages_alone_only_on_typed_not_found(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    first = export(world)
    dock_id = uid(80)
    src.add(dock_id, "earlier record, cut at -003 #wfy-ns--local", parent=uid(0))
    src.add(uid(81), "[ap:PAGE81] Frozen page #frozen", parent=dock_id, note="archived body", created=T0 + 500)
    unit = E.Unit("earlier", dock_id, "EU5RD2", program_root=uid(1), archive="earlier-003.json",
                  cut_name="earlier record, cut at -003")

    async def prose_only_fail(*args, **kwargs):
        return E.Outcome(unit="EU5RD2", folder=first.folder, error="ExportFailed: Node not found",
                         error_code="operation_failed")
    monkeypatch.setattr(ex, "export_unit", prose_only_fail)
    failed = run(ex.export_earlier(unit, reason="checkpoint"))
    assert failed.error is not None and failed.commits == 0

    async def typed_not_found(*args, **kwargs):
        return E.Outcome(unit="EU5RD2", folder=first.folder, error="ExportFailed: missing", error_code="not_found")
    monkeypatch.setattr(ex, "export_unit", typed_not_found)
    saved = run(ex.export_earlier(unit, reason="checkpoint"))
    assert saved.error is None and saved.commits == 1
    assert any("PAGE81" in f for f in repo.ls_files(first.folder))


# ----------------------------------------------------------------------------- the systemd pair & scratch

def test_render_units_names_the_canonical_stable_entry_and_never_the_snapshot(tmp_path, monkeypatch):
    canonical = E.stable_entry("scripts/oc.sh", origin=E.__file__)
    rendered = E.render_units("dan", "/home/dan")
    for name, text in rendered.items():
        assert "/var/lib/opencode-companion/runtime" not in text and "@" not in text
        if name.endswith(".service"):
            assert f'ExecStart=/bin/bash "{canonical}"' in text

    commit, checkout = "a" * 40, tmp_path / "canonical"
    (checkout / "scripts").mkdir(parents=True)
    snap = tmp_path / "runtime" / "opencode-companion" / commit
    snap.mkdir(parents=True)
    (snap / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": commit, "tree": "b" * 40, "root": str(snap), "checkout": str(checkout)}), encoding="utf-8")
    monkeypatch.setattr(E, "__file__", str(snap / "scripts" / "oc_export.py"))
    bound = E.render_units("dan", "/home/dan")
    for name, text in bound.items():
        assert str(snap) not in text and "/var/lib/opencode-companion/runtime" not in text
        if name.endswith(".service"):
            assert f'ExecStart=/bin/bash "{checkout}/scripts/oc.sh"' in text


def test_timer_x12_registry_derives_manager_preserves_off_by_default_and_refuses_bad_registry(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(E.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(E.os, "geteuid", lambda: 1001)

    calls: list[tuple[str, ...]] = []
    sys_dir = tmp_path / "sys-units"
    sys_dir.mkdir()

    def fake_run(argv, *, input=None, capture_output=False, text=False, **kwargs):
        assert "timeout" not in kwargs
        calls.append(tuple(argv))
        if argv[:3] == ["sudo", "-n", "tee"]:
            Path(argv[3]).write_text(input or "", encoding="utf-8")
        elif argv[:2] == ["systemctl", "is-enabled"] or argv[:3] == ["systemctl", "--user", "is-enabled"]:
            return subprocess.CompletedProcess(argv, 0, "disabled\n", "")
        elif argv[:2] == ["systemctl", "is-active"] or argv[:3] == ["systemctl", "--user", "is-active"]:
            return subprocess.CompletedProcess(argv, 0, "inactive\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(E.subprocess, "run", fake_run)

    # Real registry (manager=system): --install writes units, reloads, and leaves timer OFF (no enable).
    assert E.timer("install", unit_dir=sys_dir) == 0
    assert (sys_dir / "oc-export.service").is_file() and (sys_dir / "oc-export.timer").is_file()
    assert ("sudo", "-n", "systemctl", "daemon-reload") in calls
    assert not any("enable" in c for c in calls)
    assert all("--user" not in c for c in calls)

    calls.clear()
    assert E.timer("on", unit_dir=sys_dir) == 0
    assert E.timer("off", unit_dir=sys_dir) == 0
    assert ("sudo", "-n", "systemctl", "enable", "--now", "oc-export.timer") in calls
    assert ("sudo", "-n", "systemctl", "disable", "--now", "oc-export.timer") in calls

    # Synthetic manager=user registry: installs to ~/.config/systemd/user with zero sudo and uses systemctl --user.
    user_reg = tmp_path / "export-user.toml"
    user_reg.write_text(
        '[[units]]\nunit = "oc-export.service"\nowner_unit = "unit9"\n'
        'manager = "user"\nclass = "timer_job"\ntimer = "oc-export.timer"\nhalt_class = "pause"\n',
        encoding="utf-8",
    )
    calls.clear()
    assert E.timer("install", registry_path=user_reg) == 0
    user_dir = fake_home / ".config" / "systemd" / "user"
    assert (user_dir / "oc-export.service").is_file() and (user_dir / "oc-export.timer").is_file()
    assert all(c[0] != "sudo" for c in calls)
    assert ("systemctl", "--user", "daemon-reload") in calls
    assert not any("enable" in c for c in calls)

    calls.clear()
    assert E.timer("on", registry_path=user_reg) == 0
    assert ("systemctl", "--user", "enable", "--now", "oc-export.timer") in calls

    # Missing timer row, unreadable registry, and target-dir mismatch refuse before any reload/enable.
    calls.clear()
    missing_reg = tmp_path / "export-missing.toml"
    missing_reg.write_text(
        '[[units]]\nunit = "oc-other.service"\nowner_unit = "unit9"\n'
        'manager = "system"\nclass = "timer_job"\ntimer = "oc-other.timer"\nhalt_class = "pause"\n',
        encoding="utf-8",
    )
    out_dir = tmp_path / "never-written"
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        E.timer("install", unit_dir=out_dir, registry_path=missing_reg)
    with pytest.raises(OSError):
        E.timer("on", unit_dir=out_dir, registry_path=tmp_path / "absent.toml")
    assert not out_dir.exists() and calls == []

    bad_dir = tmp_path / "systemd" / "user"
    bad_dir.mkdir(parents=True)
    (bad_dir / "oc-export.timer").write_text("[Timer]\nOnCalendar=daily\n", encoding="utf-8")
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        E.timer("on", unit_dir=bad_dir)
    assert calls == []


def test_render_scratch_dir_selects_windows_visible_path_on_wsl(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "_is_wsl_drive_mount", lambda mount_point=E.WSL_C_DRIVE: True)
    linux_repo = Repo(Path("/home/daniel347x/nexus-data"))
    assert E.render_scratch_dir(linux_repo) == Path("/mnt/c/tmp/oc-export-render")
    tmp_repo = Repo(tmp_path / "nexus-data")
    assert E.render_scratch_dir(tmp_repo) == Path("/mnt/c/tmp/oc-export-render")
    win_repo = Repo(Path("/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data"))
    assert E.render_scratch_dir(win_repo) == win_repo.git_dir / "nexus-export" / "render"

    monkeypatch.setattr(E, "_is_wsl_drive_mount", lambda mount_point=E.WSL_C_DRIVE: False)
    assert E.render_scratch_dir(tmp_repo) == tmp_repo.git_dir / "nexus-export" / "render"

    custom = tmp_path / "custom-render"
    assert E.render_scratch_dir(linux_repo, scratch_dir=custom) == custom


def test_source_records_uses_per_pid_file_and_cleans_up_on_success_and_error(tmp_path):
    from workflowy_invocation import ReplyTooLarge

    scratch = tmp_path / "render-scratch"
    expected_name = f"records-{os.getpid()}.json"
    seen: list[dict] = []

    class LargeWF:
        def __init__(self, mode: str):
            self.mode = mode

        async def call(self, family, verb, params):
            assert (family, verb) == ("node", "export")
            seen.append(dict(params))
            if "output_file" not in params:
                raise ReplyTooLarge("too big")
            target = Path(params["output_file"])
            assert target.parent == scratch and target.name == expected_name
            if self.mode == "ok":
                target.write_text(json.dumps({"nodes": [{"id": uid(1), "name": "root"}]}), encoding="utf-8")
                return json.dumps({"success": True, "output_file": str(target)})
            if self.mode == "daemon_error":
                target.write_text('{"partial": true', encoding="utf-8")
                return json.dumps({"success": False, "error": {"code": "export_failed", "message": "boom"}})
            if self.mode == "bad_json":
                target.write_text("{not valid json", encoding="utf-8")
                return json.dumps({"success": True, "output_file": str(target)})
            raise AssertionError(self.mode)

    rows = run(E.Source(LargeWF("ok"), scratch).records(uid(1)))
    assert rows == [{"id": uid(1), "name": "root"}]
    assert list(scratch.iterdir()) == []
    assert any(p.get("output_file") == str(scratch / expected_name) for p in seen)

    with pytest.raises(E.ExportFailed):
        run(E.Source(LargeWF("daemon_error"), scratch).records(uid(1)))
    assert list(scratch.iterdir()) == []

    with pytest.raises(ValueError):
        run(E.Source(LargeWF("bad_json"), scratch).records(uid(1)))
    assert list(scratch.iterdir()) == []


def test_source_render_cleans_up_temp_file_on_success_and_error(tmp_path):
    scratch = tmp_path / "render-scratch"
    expected_name = f"render-{os.getpid()}.md"

    class RenderWF:
        def __init__(self, mode: str):
            self.mode = mode

        async def call(self, family, verb, params):
            assert (family, verb) == ("glimpse", "run")
            target = Path(params["output_file"])
            assert target.parent == scratch and target.name == expected_name
            if self.mode == "ok":
                target.write_text("# Heading\n\nBody\n", encoding="utf-8")
                return json.dumps({"success": True, "output_file": str(target)})
            if self.mode == "daemon_error":
                target.write_text("partial render output", encoding="utf-8")
                return json.dumps({"success": False, "error": {"code": "glimpse_request_failed", "message": "fail"}})
            if self.mode == "bad_utf8":
                target.write_bytes(b"\xff\xfe\xfd")
                return json.dumps({"success": True, "output_file": str(target)})
            raise AssertionError(self.mode)

    rendered = run(E.Source(RenderWF("ok"), scratch).render(uid(1), alone=True))
    assert rendered == "# Heading\n\nBody"
    assert list(scratch.iterdir()) == []

    with pytest.raises(E.ExportFailed):
        run(E.Source(RenderWF("daemon_error"), scratch).render(uid(1), alone=True))
    assert list(scratch.iterdir()) == []

    with pytest.raises(UnicodeDecodeError):
        run(E.Source(RenderWF("bad_utf8"), scratch).render(uid(1), alone=True))
    assert list(scratch.iterdir()) == []


# ----------------------------------------------------------------------------- Room's program inventory

def test_discover_reads_room_programs_and_skips_export_opt_out(world):
    world["room"].add_program("RT86BM", kind="full", export_opt_out=1)
    world["room"].add_program("SEAL01", kind="full", export_opt_out=0, lifecycle="sealed")
    assert [unit.core for unit in run(world["ex"].discover())] == ["EU5RD2", "SEAL01"]


def test_discover_refuses_an_unreadable_room_inventory(world, monkeypatch):
    def refuse(**_kw):
        return {"ok": False, "code": "unknown_coverage", "message": "store unreadable"}
    monkeypatch.setattr(world["room"], "programs", refuse)
    with pytest.raises(E.ExportFailed, match="unknown_coverage"):
        run(world["ex"].discover())


# ----------------------------------------------------------------------------- shared report-folder locator ([ap:Z1UFJ7])

def _seed_manifest_unit(repo: Repo, *, kind: str, core: str, folder: str, node_uuid: str,
                        profile: str | None = None, title: str = "Seeded unit") -> None:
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
    index = M.load_index_manifest(repo.path) if (repo.path / "manifest.json").is_file() else M.empty_index_manifest("2026-10-28T12:00:00Z")
    M.upsert_index_entry(index, unit_manifest, updated_at="2026-10-28T12:00:00Z")
    with repo.bulk():
        repo.write(f"{folder}/manifest.json", M.dump_manifest(unit_manifest))
        repo.write("manifest.json", M.dump_manifest(index))
        repo.add([f"{folder}/manifest.json", "manifest.json"])
        repo.commit(f"Seed {kind} {core}\n")


def test_unit_folder_and_index_manifest_fail_closed_and_read_manifest(world):
    repo = world["repo"]
    # Empty repo bootstraps cleanly to empty index and returns None.
    assert E.unit_folder(repo, kind="program", core="LEG001", now=T0) is None

    _seed_manifest_unit(
        repo,
        kind="program",
        core="LEG001",
        folder="programs/2026/10/28--LEG001--sample-swarm",
        node_uuid=uid(90),
        profile="full",
        title="Sample Swarm",
    )
    _seed_manifest_unit(
        repo,
        kind="dock",
        core="DOCK01",
        folder="docks/DOCK01--standing-docs",
        node_uuid=uid(91),
        title="Standing docs",
    )
    assert E.unit_folder(repo, kind="program", core="LEG001", now=T0) == "programs/2026/10/28--LEG001--sample-swarm"
    assert E.unit_folder(repo, kind="dock", core="LEG001", now=T0) is None
    assert E.unit_folder(repo, kind="dock", core="DOCK01", now=T0) == "docks/DOCK01--standing-docs"
    assert E.unit_folder(repo, kind="program", core="DOCK01", now=T0) is None
    assert E.unit_folder(repo, kind="program", core="", now=T0) is None

    # Pre-manifest committed export content fails closed with ManifestMissingError.
    (repo.path / "manifest.json").unlink()
    with pytest.raises(M.ManifestMissingError):
        E.unit_folder(repo, kind="program", core="LEG001", now=T0)


def test_match_opted_in_dock_exact_ap_and_uuid_matching(tmp_path):
    dock_uuid = uid(92)
    settings = E.Settings(
        repository=tmp_path / "nexus-data",
        configured=True,
        docks=[{"core": "DOCK01", "root_id": dock_uuid}],
    )
    assert E.match_opted_in_dock(settings, "[ap:DOCK01]") == {"core": "DOCK01", "root_id": dock_uuid}
    assert E.match_opted_in_dock(settings, " [ap:dock01] ") == {"core": "DOCK01", "root_id": dock_uuid}
    assert E.match_opted_in_dock(settings, f" {dock_uuid} ") == {"core": "DOCK01", "root_id": dock_uuid}
    assert E.match_opted_in_dock(settings, "[ap:OTHER1]") is None
    assert E.match_opted_in_dock(settings, "DOCK01") is None
    assert E.match_opted_in_dock(settings, None) is None
    assert E.match_opted_in_dock(None, "[ap:DOCK01]") is None


def test_resolve_report_parent_and_report_folder_manifest_first_opt_out_and_docks(world):
    repo = world["repo"]
    _seed_manifest_unit(
        repo,
        kind="program",
        core="LEG001",
        folder="programs/2026/10/28--LEG001--sample-swarm",
        node_uuid=uid(93),
        profile="full",
        title="Sample Swarm",
    )
    _seed_manifest_unit(
        repo,
        kind="dock",
        core="DOCK01",
        folder="docks/DOCK01--standing-docs",
        node_uuid=uid(94),
        title="Standing docs",
    )

    # 1. Manifested program wins even with NULL started_at and NULL title.
    legacy = {"id": "[ap:LEG001]", "title": None, "started_at": None, "export_opt_out": None}
    assert E.resolve_report_parent(repo, program=legacy, program_kind="full", now=T0) == (
        repo.path / "programs/2026/10/28--LEG001--sample-swarm/artifacts"
    )

    # 2. Opted-out program routes to reports/YYYY/MM even if manifested or NULL started_at.
    opted_out = {"id": "[ap:LEG001]", "title": None, "started_at": None, "export_opt_out": 1}
    assert E.resolve_report_parent(repo, program=opted_out, program_kind="full", now=T0) == (
        repo.path / "reports/2026/11"
    )

    # 3. Unexported program with valid started_at, title, and kind computes L.program_folder.
    fresh = {"id": "[ap:NEW001]", "title": "Fresh Program", "started_at": T0, "export_opt_out": 0}
    assert E.resolve_report_parent(repo, program=fresh, program_kind="quick", now=T0) == (
        repo.path / "programs/2026/11/quick/28--NEW001--fresh-program/artifacts"
    )

    # 4. Unexported program missing started_at, bool started_at, empty title, or bad kind raises program_folder_not_recorded.
    for bad_prog, bad_kind in (
        ({"id": "[ap:BAD001]", "title": "No start", "started_at": None, "export_opt_out": 0}, "full"),
        ({"id": "[ap:BAD001]", "title": "Bool start", "started_at": True, "export_opt_out": 0}, "full"),
        ({"id": "[ap:BAD001]", "title": "NaN start", "started_at": float("nan"), "export_opt_out": 0}, "full"),
        ({"id": "[ap:BAD001]", "title": "  ", "started_at": T0, "export_opt_out": 0}, "full"),
        ({"id": "[ap:BAD001]", "title": "Bad kind", "started_at": T0, "export_opt_out": 0}, "other"),
    ):
        with pytest.raises(E.ExportFailed) as exc_info:
            E.resolve_report_parent(repo, program=bad_prog, program_kind=bad_kind, now=T0)
        assert exc_info.value.code == "program_folder_not_recorded"

    # 5. Opted-in Dock resolves via manifest; unexported Dock fails closed with dock_not_exported.
    assert E.resolve_report_parent(repo, dock={"core": "DOCK01", "root_id": uid(94)}, now=T0) == (
        repo.path / "docks/DOCK01--standing-docs/artifacts"
    )
    with pytest.raises(E.ExportFailed) as dock_exc:
        E.resolve_report_parent(repo, dock={"core": "DOCK99", "root_id": uid(95)}, now=T0)
    assert dock_exc.value.code == "dock_not_exported"

    # 6. Standalone resolves to reports/YYYY/MM.
    assert E.resolve_report_parent(repo, now=T0) == repo.path / "reports/2026/11"

    # 7. report_folder respects create=False, creates on create=True, and prefers existing artifact_dir first.
    no_create = E.report_folder(repo, "RPT101", program=legacy, program_kind="full", now=T0, create=False)
    assert no_create == repo.path / "programs/2026/10/28--LEG001--sample-swarm/artifacts/RPT101"
    assert not no_create.exists()

    created = E.report_folder(repo, "RPT101", program=legacy, program_kind="full", now=T0, create=True)
    assert created == no_create and created.is_dir()

    # Existing artifact_dir wins even when program is now opted out or changed.
    assert E.report_folder(repo, "RPT101", program=opted_out, program_kind="full", now=T0, create=True) == created


def test_p7_repo_move_drops_dash_k_and_fails_closed_on_conflict(world):
    """P7 ([ap:T97NBK] §4): Repo.move drops -k so move collisions raise GitError instead of silently skipping."""
    from oc_export_git import GitError

    repo = world["repo"]
    src = "programs/2026/12/quick/18--P--s"
    dst = "programs/2026/12/18--P--s"
    repo.write(f"{src}/PROGRAM.md", b"# quick program\n")
    repo.write(f"{dst}/PROGRAM.md", b"# colliding destination\n")
    repo.add([f"{src}/PROGRAM.md", f"{dst}/PROGRAM.md"])
    repo.commit("Seed colliding src and dst\n")

    with pytest.raises(GitError):
        repo.move(src, dst)


