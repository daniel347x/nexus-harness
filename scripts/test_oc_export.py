"""nexus-data's export (oc_export, oc_export_layout, oc_export_git) against the contract, plan.html §4 of [ap:EU5RD2].

A fake daemon (records, renders, ancestors) and a real Git repository in a temporary folder; no Workflowy, no tab.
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
from oc_export_git import Repo

T0 = 1795904842.0           # 2026-11-28 22:27:22 UTC (17:27 Eastern)
POLICY_QUICK = "```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n```"
POLICY_FULL = "```yaml\npolicy:\n  profile: full\nquick_history:\n  state: promoted\n```"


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
        if handle.startswith("[ap:"):   # the daemon resolves an AP-ID handle to its node
            handle = next(n["id"] for n in self.nodes.values() if L.ap_of(n["name"]) == handle[4:-1])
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
        chain, nid = [], handle
        while nid in self.nodes:
            chain.append({"id": nid, "name": self.nodes[nid]["name"]})
            nid = self.nodes[nid]["parent_id"]
        return list(reversed(chain))

    async def read_root(self, handle):
        core = handle.strip("[]").split(":")[-1]
        for n in self.nodes.values():
            if L.ap_of(n["name"]) == core:
                return {"id": n["id"], "name": n["name"], "note": n["note"], "archived": False, "error": None}
        return {"error": "unreadable", "archived": None}


def uid(n):
    return f"{n:08x}-0000-4000-8000-000000000000"


@pytest.fixture
def world(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    settings = E.Settings(repository=repo.path, cap=4000, configured=True)
    clock = {"now": T0 + 10_000}
    journal_dir = tmp_path / "state"
    journal_dir.mkdir()
    exporter = E.Exporter(repo, src, settings, journal=E.Journal(journal_dir), clock=lambda: clock["now"],
                          log=lambda *a: None)
    return {"repo": repo, "src": src, "ex": exporter, "clock": clock, "journal": journal_dir}


def program(src, core="EU5RD2", quick=True, created=T0, title="QUICK PROGRAM · Program data on disk: a policy"):
    root = src.add(uid(1), f"[ap:{core}] ⚡ {title} #wfy-ns--local #prog-root", parent=uid(0),
                   note=POLICY_QUICK if quick else POLICY_FULL, created=created)
    src.add(uid(0), "Manager-Session-336 #wfy-ns--local")
    src.nodes[uid(0)]["parent_id"] = None
    src.add(uid(2), "📇 Card · Program data on disk", parent=root,
            note="**Purpose** · 2026-11-28 12:28 · launcher\n\nA Git history.\n\n" + L.CARD_FOOTER)
    src.nodes[uid(2)]["name"] = "📇 Card · Program data on disk #prog-card"
    src.add(uid(3), "[ap:QC9R2T] ⚡ QUICK · the job #prog-result", parent=root, note="the contract", created=T0 + 60)
    return root


def run(coro):
    return asyncio.run(coro)


def commits(repo):
    return int(repo.git("rev-list", "--count", "HEAD").strip())


def export(world, **kw):
    unit = E.Unit("program", uid(1))
    return run(world["ex"].export_unit(unit, reason=kw.pop("reason", "test"), journal_through=kw.pop("through", None),
                                      **kw))


# ----------------------------------------------------------------------------- the layout and the date rule

def test_program_folder_uses_the_roots_creation_day_in_eastern_time():
    late = 1795923000.0  # 2026-11-29 03:30 UTC = 2026-11-28 22:30 Eastern
    assert L.program_folder(late, "EU5RD2", "[ap:EU5RD2] ⚡ QUICK PROGRAM · Program data on disk: x #prog-root",
                            quick=True) == "programs/2026/11/quick/28--EU5RD2--program-data-on-disk"
    assert L.program_folder(late, "RT86BM", "PROGRAM · Claude host architecture — redesign", quick=False) \
        == "programs/2026/11/28--RT86BM--claude-host-architecture"
    assert L.promoted_folder("programs/2026/11/quick/28--RT86BM--x") == "programs/2026/11/28--RT86BM--x"


def test_folder_is_found_by_ap_id_never_by_todays_title(world):
    src, repo = world["src"], world["repo"]
    program(src)
    first = export(world)
    assert first.folder == "programs/2026/11/quick/28--EU5RD2--program-data-on-disk"
    src.nodes[uid(1)]["name"] = "[ap:EU5RD2] ⚡ QUICK PROGRAM · Renamed entirely #wfy-ns--local #prog-root"
    again = export(world)
    assert again.folder == first.folder


def test_slug_titles_and_idents():
    assert L.slug("Ünïcode — Stuff & things!", 32) == "unicode-stuff-things"
    assert len(L.slug("a" * 50, L.TITLE_CUT)) == 32
    assert L.ident(uid(9), "📇 Card #prog-card") == "00000009"
    assert L.ident(uid(9), "[ap:qc9r2t] x") == "QC9R2T"
    assert L.ident_in("20261128-0840--DLGX8Z--the-job.md") == "DLGX8Z"
    assert L.ident_in("working-notes--GUBBSL") == "GUBBSL"
    assert L.ident_in("20261128-0840--3e03f393--card.md") == "3e03f393"
    assert L.is_dock("📁 Working notes #wfy-ns--local") and not L.is_dock("x #wfy-ns--deprecated")
    assert L.tags_of("a #b c #d #e-f") == ["d", "e-f"]


# ----------------------------------------------------------------------------- book or chapters

def test_small_program_is_a_book_with_card_and_header(world):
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
    assert "**Purpose**" in card and L.CARD_FOOTER not in card
    assert not (repo.path / out.folder / "README.md").exists()


def test_past_the_cap_a_book_becomes_chapters_in_one_commit_and_never_goes_back(world):
    src, repo = world["src"], world["repo"]
    program(src)
    book = export(world)
    before = commits(repo)
    for n in range(10, 16):
        src.add(uid(n), f"[ap:R{n}AAA] ⚖️ RESULT · leg {n} #prog-result", parent=uid(1), note="x" * 700,
                created=T0 + n * 60)
    out = export(world)
    assert commits(repo) == before + 1
    files = repo.ls_files(out.folder)
    assert f"{out.folder}/PROGRAM.md" not in files and f"{out.folder}/README.md" in files
    records = [f for f in files if f.rsplit("/", 1)[1][:8].isdigit()]
    assert len(records) == 7   # the job + six results; the card is CARD.md, not a record file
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
    src.nodes[uid(3)]["name"] = "[ap:QC9R2T] ⚖️ RESULT · the job, now a result #prog-result"
    export(world, paths=[[uid(0), uid(1), uid(3)]])   # the journal names the retitled record
    assert [f for f in repo.ls_files(out.folder) if "--QC9R2T--" in f] == job
    text = (repo.path / job[0]).read_text(encoding="utf-8")
    assert "now a result" in text


def test_the_path_length_cut_at_250():
    deep = "programs/2026/11/28--RT86BM--claude-host-architecture/" + "/".join(["working-notes-xxxxxxx--GUBBSL"] * 4)
    name = L.record_file_name(T0, uid(5), "[ap:ABCDEF] " + "a long title " * 8, parent_path=deep,
                              repo_windows=r"E:\__daniel347x\__Dan_Root\__repos\nexus-data")
    full = r"E:\__daniel347x\__Dan_Root\__repos\nexus-data" + "\\" + deep.replace("/", "\\") + "\\" + name
    assert len(full) <= 250 and name.startswith("20261128-1727--ABCDEF")


# ----------------------------------------------------------------------------- commits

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


def test_the_commit_message_has_reason_and_journal_lines(world):
    src, repo = world["src"], world["repo"]
    program(src)
    export(world, reason="now: first look", through="activity-2026-11.jsonl:42")
    message = repo.head_message()
    assert message.startswith("EU5RD2 · Program data on disk · ")
    assert "Reason: now: first look" in message and "Journal-Through: activity-2026-11.jsonl:42" in message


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
    assert kwargs["timeout"] == 3600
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

    async def with_source(repo, settings, body):
        return await body(ex)

    def housekeeping(target, *, detach=False, auto=True):
        assert repo._run_lock is None and repo._lock is None
        seen.append((target.path, detach, auto))

    monkeypatch.setattr(E, "load_settings", lambda: ex.settings)
    monkeypatch.setattr(E, "open_repo", lambda settings, *, create: repo)
    monkeypatch.setattr(E, "_memory_state_for_repo", lambda repo: None)
    monkeypatch.setattr(E, "with_source", with_source)
    monkeypatch.setattr(E, "publish_view", lambda *args: None)
    monkeypatch.setattr(E, "write_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(ex, "tick", no_work)
    monkeypatch.setattr(ex, "sweep", no_work)
    monkeypatch.setattr(ex, "sweep_due", lambda: False)
    monkeypatch.setattr(Repo, "housekeeping", housekeeping)
    assert E.cmd_run(SimpleNamespace(sweep=sweep)) == 0
    expected = [(repo.path, True, True)] + ([(view, True, False)] if with_view else [])
    assert seen == (expected if sweep else [])


def test_housekeeping_returns_with_a_pack_in_a_small_fixture(world):
    repo = world["repo"]
    # Git estimates the loose count from fanout 17. Thirty-two reachable blobs there exceed
    # gc.auto 6700's sample threshold without thousands of fixture objects or a forced gc.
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
    # S10.1: housekeeping runs with neither writer.lock nor run.lock held.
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
    src.nodes[uid(1)]["note"] = POLICY_FULL
    src.nodes[uid(1)]["name"] = "[ap:EU5RD2] PROGRAM · Program data on disk: a policy #wfy-ns--local #prog-root"
    out = export(world)
    assert out.commits == 2 and "/quick/" not in out.folder
    move = repo.git("log", "--format=%H", f"{head}..HEAD").split()[-1]
    status = repo.git("show", "--format=", "--name-status", "-M", move).split("\n")
    assert status and all(line.startswith("R100") for line in status if line and "manifest.json" not in line)
    assert {line.split("\t")[-1] for line in status if "manifest.json" in line} == {"manifest.json", out.folder + "/manifest.json"}
    assert "Moved-From: " + first.folder in repo.git("log", "-1", "--format=%B", move)


def test_a_promotion_keeps_carried_over_records_and_docks_in_the_manifest(world):
    """WO-2: promote() commits the remapped manifest, so publish_manifests must carry it forward — never forget
    the non-live records and docks that are still tracked in Git after they left Workflowy."""
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    world["ex"].settings.cap = 10                        # chaptered: per-record files and a dock folder
    src.add(uid(20), "📁 Working notes #wfy-ns--local", parent=uid(1), note="where the work lives")
    src.add(uid(21), "[ap:HELPER] ⚡ HELPER · H1 · the composer", parent=uid(20), note="found", created=T0 + 300)
    src.add(uid(31), "[ap:FROZ01] 📨 Steer · finished #frozen", parent=uid(1), created=T0 + 500)
    first = export(world)
    assert first.error is None and "/quick/" in first.folder
    quick = json.loads((repo.path / first.folder / "manifest.json").read_text(encoding="utf-8"))
    frozen = next(record for record in quick["records"] if record["ap_id"] == "[ap:FROZ01]")
    helper = next(record for record in quick["records"] if record["ap_id"] == "[ap:HELPER]")
    dock = next(entry for entry in quick["docks"] if entry["path"].endswith("/working-notes--00000014"))
    for node_id in (uid(31), uid(20), uid(21)):          # gone from Workflowy: carried over in Git and the manifest
        src.nodes.pop(node_id)
    before = repo.head()
    src.nodes[uid(1)]["note"] = POLICY_FULL
    src.nodes[uid(1)]["name"] = "[ap:EU5RD2] PROGRAM · Program data on disk: a policy #wfy-ns--local #prog-root"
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
            assert by_path[path]["record_kind"] == old["record_kind"]
            assert by_path[path]["node_uuid"] == old["node_uuid"]
        assert [entry["path"] for entry in unit["docks"]] == [remap(dock["path"])]
        assert unit["folder"] == out.folder and unit["program_profile"] == "full"
    files = repo.ls_files(out.folder)
    assert remap(frozen["path"]) in files and remap(helper["path"]) in files   # the files themselves stay
    assert not repo.ls_files(first.folder)


# ----------------------------------------------------------------------------- policy

def test_git_none_skips_a_program(world):
    src, repo = world["src"], world["repo"]
    program(src)
    src.nodes[uid(1)]["name"] += " #git--none"
    before = commits(repo)
    out = export(world)
    assert out.skipped == "#git--none" and commits(repo) == before


# ----------------------------------------------------------------------------- removals

def journal_line(target, ancestors, kind="edit", tags=(), t="2026-11-30T09:00:00.000Z", **extra):
    return {"v": 1, "t": t, "verb": f"node.{kind}", "seam": f"node.{kind}", "kind": kind, "outcome": "accepted",
            "target": target, "parent": None, "ancestors": ancestors, "tags": list(tags), "caller": None, **extra}


def test_a_file_is_removed_only_for_a_journaled_delete_of_an_unfrozen_page(world):
    src, repo = world["src"], world["repo"]
    program(src)
    world["ex"].settings.cap = 10
    src.add(uid(30), "[ap:GONE01] 💬 Q&A · garbage", parent=uid(1), created=T0 + 400)
    src.add(uid(31), "[ap:FROZ01] 📨 Steer · finished #frozen", parent=uid(1), created=T0 + 500)
    src.add(uid(32), "[ap:MOVED1] ⚖️ RESULT · cut away", parent=uid(1), created=T0 + 600)
    out = export(world)
    names = lambda: repo.ls_files(out.folder)
    for nid in (uid(30), uid(31), uid(32)):
        src.nodes.pop(nid)
    path = [uid(0), uid(1)]
    export(world, deletes={uid(30), uid(31)}, paths=[path + [uid(30)], path + [uid(31)]])
    files = names()
    assert not any("--GONE01--" in f for f in files)     # journaled delete, unfrozen: removed
    assert any("--FROZ01--" in f for f in files)         # frozen: kept
    assert any("--MOVED1--" in f for f in files)         # no journal delete (a move out, an archive): kept
    readme = (repo.path / out.folder / "README.md").read_text(encoding="utf-8")
    assert "No longer in Workflowy here" in readme and "MOVED1" in readme


# ----------------------------------------------------------------------------- the cursor and the quiet window

def write_journal(folder, lines, name="activity-2026-11.jsonl"):
    with open(folder / name, "a", encoding="utf-8") as stream:
        for line in lines:
            stream.write(json.dumps(line) + "\n")


def test_the_cursor_and_the_quiet_window(world):
    src, repo, ex, clock, jdir = world["src"], world["repo"], world["ex"], world["clock"], world["journal"]
    program(src)
    write_journal(jdir, [])
    assert run(ex.tick()) == []                           # first tick: starts at the journal's end
    start = ex.cursor()
    ex.remember(E.Unit("program", uid(1), "EU5RD2"))
    t = E.parse_time("2026-11-30T09:00:00Z")
    write_journal(jdir, [journal_line(uid(3), [uid(0), uid(1), uid(3)], t="2026-11-30T09:00:00.000Z")])
    clock["now"] = t + 30                                 # 30 s later: not quiet yet
    assert run(ex.tick()) == [] and ex.cursor() == start  # the cursor waits at the pending line
    before = commits(repo)
    clock["now"] = t + 130                                # quiet two minutes
    outcomes = run(ex.tick())
    assert [o.unit for o in outcomes] == ["EU5RD2"] and commits(repo) == before + 1
    through = E.parse_trailer(repo.head_message(), "Journal-Through")
    assert through == ex.journal.end() and ex.cursor() == through
    assert "Reason: journal: 1 write, quiet two minutes" in repo.head_message()


def test_a_busy_program_is_committed_after_fifteen_minutes(world):
    src, repo, ex, clock, jdir = world["src"], world["repo"], world["ex"], world["clock"], world["journal"]
    program(src)
    write_journal(jdir, [])
    run(ex.tick())
    ex.remember(E.Unit("program", uid(1), "EU5RD2"))
    t = E.parse_time("2026-11-30T09:00:00Z")
    write_journal(jdir, [journal_line(uid(3), [uid(0), uid(1), uid(3)], t="2026-11-30T09:00:00.000Z"),
                         journal_line(uid(3), [uid(0), uid(1), uid(3)], t="2026-11-30T09:14:50.000Z")])
    clock["now"] = t + 901
    outcomes = run(ex.tick())
    assert outcomes and "fifteen minutes waiting" in repo.head_message()


def test_a_new_program_root_in_the_journal_joins_at_once(world):
    src, repo, ex, clock, jdir = world["src"], world["repo"], world["ex"], world["clock"], world["journal"]
    program(src)
    write_journal(jdir, [])
    run(ex.tick())
    t = E.parse_time("2026-11-30T09:00:00Z")
    write_journal(jdir, [journal_line(uid(1), [uid(0), uid(1)], kind="create", tags=["wfy-ns--local", "prog-root"],
                                      t="2026-11-30T09:00:00.000Z")])
    clock["now"] = t + 200
    outcomes = run(ex.tick())
    assert [o.unit for o in outcomes] == ["EU5RD2"] and outcomes[0].commits == 1


def test_lines_outside_every_known_program_are_ignored_and_the_cursor_moves(world):
    src, repo, ex, clock, jdir = world["src"], world["repo"], world["ex"], world["clock"], world["journal"]
    write_journal(jdir, [])
    run(ex.tick())
    write_journal(jdir, [journal_line(uid(77), [uid(0), uid(77)])])
    clock["now"] = E.parse_time("2026-11-30T10:00:00Z")
    before = commits(repo)
    assert run(ex.tick()) == [] and commits(repo) == before and ex.cursor() == ex.journal.end()


@pytest.mark.parametrize(("code", "message", "final"), [
    ("not_found", "handle absent", True),
    ("archived_node_read_only", "The source cannot be exported", True),
    ("operation_failed", "Node not found: did not resolve", False),
    ("temporarily_unavailable", "The source cannot be exported", False),
    ("frozen_target", "The source cannot be exported", False),
])
def test_tick_forgets_archived_programs_but_keeps_other_failures_pending(world, monkeypatch, code, message, final):
    src, repo, ex, clock, jdir = world["src"], world["repo"], world["ex"], world["clock"], world["journal"]
    program(src)
    write_journal(jdir, [])
    run(ex.tick())
    # The archive checkpoint already committed this program before it left Workflowy.
    run(ex.now(uid(1), "before the archive deletes it", leaving=True, archive="program-EU5RD2.json"))
    head, cursor = repo.head(), ex.cursor()
    files = {path: repo.show(path) for path in repo.ls_files("programs")}
    renders = src.renders
    calls = []

    class Reply:
        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            assert (family, verb, params) == ("node", "export", {"node_handle": uid(1)})
            return json.dumps({"success": False, "error": {"code": code, "message": message}})

    source = E.Source(Reply(), repo.state_dir() / "render")
    monkeypatch.setattr(src, "records", source.records)
    monkeypatch.setattr(E, "load_settings", lambda: ex.settings)
    monkeypatch.setattr(E, "open_repo", lambda settings, *, create: repo)
    monkeypatch.setattr(ex, "sweep_due", lambda: False)

    async def with_source(repo, settings, body):
        return await body(ex)

    monkeypatch.setattr(E, "with_source", with_source)
    write_journal(jdir, [journal_line(uid(3), [uid(0), uid(1), uid(3)])])
    clock["now"] = E.parse_time("2026-11-30T09:03:00Z")
    assert E.cmd_run(SimpleNamespace(sweep=False)) == (0 if final else 1)
    assert (uid(1) not in ex.units()) is final
    assert ex.cursor() == (ex.journal.end() if final else cursor)
    assert repo.head() == head and src.renders == renders and not repo.staged()
    assert {path: repo.show(path) for path in repo.ls_files("programs")} == files
    if final:
        assert run(ex.tick()) == [] and len(calls) == 1


def test_sweep_forgets_an_archived_unit_without_holding_the_cursor(world, monkeypatch):
    src, repo, ex, clock, jdir = world["src"], world["repo"], world["ex"], world["clock"], world["journal"]
    program(src)
    write_journal(jdir, [])
    run(ex.tick())
    first = export(world)
    head = repo.head()
    unit = ex.units()[uid(1)]

    async def archived(handle):
        raise E.ExportFailed('node.export: archived', code='archived_node_read_only',
                             error={'code': 'archived_node_read_only', 'message': 'archived'})

    async def discover():
        return [unit]

    monkeypatch.setattr(src, "records", archived)
    monkeypatch.setattr(ex, "discover", discover)
    monkeypatch.setattr(ex, "write_starred", lambda through: E.Outcome("STARRED.md"))
    monkeypatch.setattr(repo, "housekeeping", lambda: None)
    write_journal(jdir, [journal_line(uid(3), [uid(0), uid(1), uid(3)])])
    outcomes = run(ex.sweep())
    assert all(out.error is None for out in outcomes) and outcomes[0].skipped
    assert uid(1) not in ex.units() and ex.cursor() == ex.journal.end()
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
    assert path == repo.path / "reports/2026/11/TODO01" and path.is_dir()   # the clock: 2026-11-28 20:14 Eastern


# ----------------------------------------------------------------------------- a report's folder, by its name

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
        import oc_export_manifest as M
        (repo / "manifest.json").write_bytes(M.dump_manifest(M.empty_index_manifest("2026-12-12T00:00:00Z")))
    (repo / "programs/2026/11/28--RT86BM--claude-host/working-notes--GUBBSL/artifacts/NESTED").mkdir(parents=True)
    for ident, rel in made.items():
        assert E.artifact_dir(repo, ident) == repo / rel
    assert E.artifact_dir(repo, "ZZZZZZ") is None
    assert E.artifact_dir(repo, "NESTED") is None          # only a unit's own artifacts/ folder, never deeper
    for bad in ("../x", "abc123", "ABCDEFG", "[ap:FULL01]", "", "FULL0/", None):
        with pytest.raises(ValueError):
            E.artifact_dir(repo, bad)
    # A stale copy beside a promoted folder: the promoted one first.
    (repo / "programs/2026/11/quick/28--RT86BM--claude-host/artifacts/FULL01").mkdir(parents=True)
    assert E.artifact_dir(repo, "FULL01") == repo / made["FULL01"]


def test_dir_with_a_token_names_the_folder_and_finds_it_again_wherever_the_page_is(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    path = run(ex.folder_for(uid(3), token="RPT001"))
    assert path == repo.path / "programs/2026/11/quick/28--EU5RD2--program-data-on-disk/artifacts/RPT001"
    # The report's own page, outside its program (under the session, say): its folder is found, not recomputed.
    src.add(uid(40), "[ap:RPT001] 🖼️ HTML report · the design #prog-html", parent=uid(0))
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
    src.nodes[uid(1)]["note"] = POLICY_FULL
    out = export(world)
    assert "/quick/" not in out.folder and not path.exists()

    async def unreachable(handle):
        raise AssertionError("found by its name, never recomputed")
    monkeypatch.setattr(src, "ancestors", unreachable)
    again = run(ex.folder_for("[ap:RPT001]", token="RPT001"))
    assert again == repo.path / out.folder / "artifacts/RPT001" and (again / "index.html").is_file()


def test_commit_artifact_commits_one_folder_and_carries_the_cursor(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    export(world, through="activity-2026-11.jsonl:42")
    cursor = ex.cursor()
    path = run(ex.folder_for(uid(3), token="RPT001"))
    (path / "index.html").write_text("<title>The design</title> [ap:RPT001]", encoding="utf-8")
    (path / "pictures").mkdir()
    (path / "pictures" / "map.svg").write_text("<svg/>", encoding="utf-8")
    (path / ".index.html.nexus-tmp").write_text("half", encoding="utf-8")
    (path / "huge.bin").write_bytes(b"x" * 200)
    monkeypatch.setattr(L, "ARTIFACT_LIMIT", 100)
    other = repo.path / "programs/2026/11/quick/28--EU5RD2--program-data-on-disk/unrelated.md"
    other.write_text("not this commit's", encoding="utf-8")
    repo.add([str(other.relative_to(repo.path))])         # something staged before: never in the report's commit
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
    assert "Journal-Through: activity-2026-11.jsonl:42" in message
    assert ex.cursor() == cursor and not repo.staged()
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
    # An already staged unrelated deletion is also reset by the existing seam.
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
    loose = src.add(uid(50), "[ap:LOOSE1] 🖼️ HTML report · a loose page #prog-html", parent=uid(0))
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
    import oc_export_manifest as M
    src, repo, ex = world["src"], world["repo"], world["ex"]
    # A genuinely empty repository is the one that still bootstraps.
    assert ex._load_index() == M.empty_index_manifest(ex._load_index()["updated_at"])
    with repo.bulk():
        legacy = "programs/2026/11/28--OLD001--legacy/README.md"
        repo.write(legacy, b"# [ap:OLD001] A pre-manifest program\n")
        repo.add([legacy])
        repo.commit("Pre-manifest export content\n")
    with pytest.raises(M.ManifestMissingError, match="manifest-backfill"):
        ex._load_index()
    # No unit is exported as if the repository were empty: the root manifest would shadow the old units.
    program(src)
    out = export(world)
    assert out.error and "ManifestMissingError" in out.error and "manifest-backfill" in out.error
    assert not (repo.path / "manifest.json").exists()


def test_a_missing_advertised_unit_manifest_is_a_named_migration_error(world):
    import oc_export_manifest as M
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    first = export(world)
    assert first.error is None, first.error
    with repo.bulk():
        repo.remove([first.folder + "/manifest.json"])
        repo.commit("Lose an advertised unit manifest\n")
    again = export(world)
    assert again.error and "ManifestMissingError" in again.error and "manifest-backfill" in again.error
    assert not repo.staged()
    folder = repo.path / first.folder / "artifacts/RPT001"
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("<title>A report</title>", encoding="utf-8")
    with pytest.raises(M.ManifestMissingError, match="manifest-backfill"):
        ex.commit_artifact(folder, title="A report", reason="artifact")
    assert not repo.staged() and "artifacts/RPT001/index.html" not in repo.ls_files(first.folder)


def test_manifest_backfill_takes_record_kind_from_the_raw_heading_tags(world):
    import oc_export_manifest as M
    repo = world["repo"]
    folder = "programs/2026/12/11--KIND11--historical-records"
    header = ("---\nnode: 11111111-2222-4333-8444-555555555555\nap: KIND11\nprogram: KIND11\n"
              "created: 2026-12-11T12:00:00Z\nstate: live\n---\n\n")
    files = {
        f"{folder}/README.md": header + "# [ap:KIND11] Historical records #prog-root\n\nThe index.\n",
        f"{folder}/spec.md": header + "# [ap:SPEC11] Specification #prog-spec\n\nA durable spec.\n",
        f"{folder}/decision.md": header + "# [ap:DEC111] Decision #prog-decision\n\nA durable decision.\n",
        f"{folder}/human.md": header + "# [ap:HUMA11] 🗣️ For the human · the result #prog-human\n\nReadable.\n",
        f"{folder}/recon.md": header + "# [ap:RECO11] Recon #prog-recon\n\nA socket's recon note.\n",
        f"{folder}/plain.md": header + "# A plain chapter with no tags\n\nUntagged prose.\n",
    }
    with repo.bulk():
        for path, text in files.items():
            repo.write(path, text.encode())
        repo.add(sorted(files))
        repo.commit("Pre-manifest historical records\n")
    M.backfill_from_git(repo)
    unit = M.load_unit_manifest(repo.path, folder)
    kinds = {record["path"].rsplit("/", 1)[-1]: record["record_kind"] for record in unit["records"]}
    assert kinds == {"spec.md": "spec", "decision.md": "decision", "human.md": "human",
                     "recon.md": "socket", "plain.md": "page"}
    # The human-readable title still drops the AP-ID and the trailing tags.
    assert unit["title"] == "Historical records"


# ----------------------------------------------------------------------------- phase 3: Docks by tag

def tagged_dock(src, dock=uid(60), name="[ap:DOCKAA] 📚 Research Notes Demo docs #wfy-ns #git--nexus"):
    src.add(uid(0), "Workflowy Root")
    src.add(dock, name, parent=uid(0), note="the Dock's description", created=T0)
    src.add(uid(61), "[ap:PAGEAA] The method", parent=dock, note="how it works", created=T0 + 100)
    return dock


def test_the_dock_tag_is_inert_to_the_slice_postfix_grammar():
    # NEXUS f8_slice_policy.slice_tag_variant_match: 'nexus' and 'none' are not postfix words (expand, suppress,
    # deprecated; Docks: local, fav), and 'git' is no Dock family, so #git--nexus never makes or hides a Dock.
    assert not L.is_dock("x #git--nexus") and not L.is_dock("x #git--none")
    assert L.is_dock("x #wfy-ns #git--nexus") and L.has_tag("x #wfy-ns #git--nexus", "git--nexus")


def test_a_tagged_dock_is_kept_under_docks_by_the_same_file_rule(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    dock = tagged_dock(src)
    outcomes = run(ex.now(dock, "the first now"))
    assert [o.folder for o in outcomes] == ["docks/DOCKAA--research-notes-demo"]
    files = repo.ls_files("docks")
    assert files == ["docks/DOCKAA--research-notes-demo/PROGRAM.md", "docks/DOCKAA--research-notes-demo/manifest.json"]
    assert L.parse_header((repo.path / files[0]).read_text(encoding="utf-8"))["program"] == "DOCKAA"
    assert ex.units()[dock].kind == "dock"


def test_an_untagged_dock_is_never_exported(world):
    src, ex = world["src"], world["ex"]
    dock = tagged_dock(src, name="[ap:DOCKBB] 📚 Notes #wfy-ns")
    assert run(ex.now(dock, "no tag")) == []


def test_a_tagged_dock_is_watched_after_its_first_now(world):
    src, repo, ex, clock, jdir = world["src"], world["repo"], world["ex"], world["clock"], world["journal"]
    dock = tagged_dock(src)
    write_journal(jdir, [])
    run(ex.tick())
    run(ex.now(dock, "the first now"))
    src.nodes[uid(61)]["note"] = "how it works, revised"
    t = E.parse_time("2026-11-30T09:00:00Z")
    write_journal(jdir, [journal_line(uid(61), [uid(0), dock, uid(61)], t="2026-11-30T09:00:00.000Z")])
    clock["now"] = t + 130
    outcomes = run(ex.tick())
    assert [o.unit for o in outcomes] == ["DOCKAA"] and outcomes[0].commits == 1
    assert "revised" in (repo.path / "docks/DOCKAA--research-notes-demo/PROGRAM.md").read_text(encoding="utf-8")


def test_a_program_inside_a_tagged_dock_stays_its_own_folder(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    dock = tagged_dock(src)
    program(src)
    src.nodes[uid(1)]["parent_id"] = dock                       # the program sits inside the tagged Dock
    out = run(ex.export_unit(E.Unit("dock", dock), reason="test", journal_through=None, full=True))
    files = repo.ls_files(out.folder)
    assert f"{out.folder}/README.md" in files and f"{out.folder}/PROGRAM.md" not in files   # never a book
    assert not any("EU5RD2" in f or "QC9R2T" in f for f in files)
    assert run(ex.units_for(uid(3)))[0].kind == "program"       # a write in it belongs to the program


def test_a_tagged_dock_inside_a_program_stays_out_of_the_program(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    src.add(uid(70), "[ap:SCRTCH] 🧪 scratch #wfy-ns--local #git--nexus", parent=uid(1))
    src.add(uid(71), "[ap:INSIDE] a page in it", parent=uid(70))
    out = export(world)
    files = repo.ls_files(out.folder)
    assert f"{out.folder}/README.md" in files and not any("SCRTCH" in f or "INSIDE" in f for f in files)
    assert run(ex.units_for(uid(71)))[0].kind == "dock"


def test_a_unit_gone_from_workflowy_is_forgotten_and_keeps_its_files(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    dock = tagged_dock(src)
    run(ex.now(dock, "the first now"))

    async def gone(handle):
        raise E.ExportFailed(f"node.export {handle}: Node not found", code="not_found",
                             error={"code": "not_found", "message": "Node not found"})
    monkeypatch.setattr(src, "records", gone)
    out = run(ex.export_unit(E.Unit("dock", dock, "DOCKAA"), reason="journal", journal_through=None))
    assert out.skipped.startswith("gone from Workflowy") and out.error is None
    assert dock not in ex.units() and repo.ls_files("docks")


def test_export_earlier_commits_pages_alone_only_on_typed_not_found(world, monkeypatch):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    first = export(world)
    dock_id = uid(80)
    src.add(dock_id, "earlier record, cut at -003 #wfy-ns--local", parent=uid(0),
            note="Moved out of [ap:EU5RD2]")
    src.add(uid(81), "[ap:PAGE81] Frozen page #frozen", parent=dock_id, note="archived body", created=T0 + 500)
    unit = E.Unit("earlier", dock_id, "EU5RD2", program_root=uid(1), archive="earlier-003.json")

    async def prose_only_fail(*args, **kwargs):
        return E.Outcome(unit="EU5RD2", folder=first.folder, error="ExportFailed: Node not found",
                         error_code="operation_failed")
    monkeypatch.setattr(ex, "export_unit", prose_only_fail)
    failed = run(ex.export_earlier(unit, reason="checkpoint", journal_through=None))
    assert failed.error is not None and failed.commits == 0

    async def typed_not_found(*args, **kwargs):
        return E.Outcome(unit="EU5RD2", folder=first.folder, error="ExportFailed: missing", error_code="not_found")
    monkeypatch.setattr(ex, "export_unit", typed_not_found)
    saved = run(ex.export_earlier(unit, reason="checkpoint", journal_through=None))
    assert saved.error is None and saved.commits == 1
    assert any("PAGE81" in f for f in repo.ls_files(first.folder))


# ----------------------------------------------------------------------------- the systemd pair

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


# ----------------------------------------------------------------------------- Windows-visible Source scratch (S10.5)

def test_render_scratch_dir_selects_windows_visible_path_on_wsl(tmp_path, monkeypatch):
    monkeypatch.delenv("OC_EXPORT_RENDER_DIR", raising=False)
    monkeypatch.setattr(E, "_is_wsl_drive_mount", lambda mount_point=E.WSL_C_DRIVE: True)

    linux_repo = Repo(Path("/home/daniel347x/nexus-data"))
    assert E.render_scratch_dir(linux_repo) == Path("/mnt/c/tmp/oc-export-render")

    tmp_repo = Repo(tmp_path / "nexus-data")
    assert E.render_scratch_dir(tmp_repo) == Path("/mnt/c/tmp/oc-export-render")

    win_repo = Repo(Path("/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data"))
    assert E.render_scratch_dir(win_repo) == win_repo.git_dir / "nexus-export" / "render"

    # Non-WSL environment falls back to <repo>/.git/nexus-export/render.
    monkeypatch.setattr(E, "_is_wsl_drive_mount", lambda mount_point=E.WSL_C_DRIVE: False)
    assert E.render_scratch_dir(tmp_repo) == tmp_repo.git_dir / "nexus-export" / "render"

    # Explicit OC_EXPORT_RENDER_DIR override wins for both Linux and Windows-mounted repos.
    custom = tmp_path / "custom-render"
    monkeypatch.setenv("OC_EXPORT_RENDER_DIR", str(custom))
    monkeypatch.setattr(E, "_is_wsl_drive_mount", lambda mount_point=E.WSL_C_DRIVE: True)
    assert E.render_scratch_dir(linux_repo) == custom
    assert E.render_scratch_dir(win_repo) == custom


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


def test_checkpoint_and_with_source_wire_render_scratch_dir(tmp_path, monkeypatch):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    settings = E.Settings(repository=repo.path, configured=True)
    settings_file = tmp_path / "export.json"
    E.save_settings(settings, settings_file)
    custom_scratch = tmp_path / "win-scratch"
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(settings_file))
    monkeypatch.setenv("OC_EXPORT_RENDER_DIR", str(custom_scratch))

    seen_scratches: list[Path] = []

    class DummyWF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    import oc_view
    monkeypatch.setattr(oc_view, "Workflowy", DummyWF)

    async def capture_body(exporter):
        seen_scratches.append(exporter.source.scratch)
        return []

    run(E.with_source(repo, settings, capture_body, journal=False))
    assert seen_scratches == [custom_scratch]

    captured_ckpt: list[Path] = []

    async def fake_now(self, handle, reason, *, leaving=False, archive=None):
        captured_ckpt.append(self.source.scratch)
        return []

    monkeypatch.setattr(E.Exporter, "now", fake_now)
    monkeypatch.setattr(E, "journal_folder", lambda: tmp_path / "journal")
    run(E.checkpoint(DummyWF(), uid(1)))
    assert captured_ckpt == [custom_scratch]


# ----------------------------------------------------------------------------- Room's program inventory

def room_over(monkeypatch, cores):
    """A real Room whose indexed inventory is these cores (the nightly sweep's program discovery)."""
    from engine.meta import Meta
    from engine.room import Room
    from fixtures.w1_fixtures import T0 as FIXTURE_T0, make_meta_store

    def build():
        store = make_meta_store(programs=[
            {"handle": f"[ap:{core}]", "kind": "quick", "status": "running", "records": {}} for core in cores])
        return Room.over(store, meta=Meta(store, None, feeds={}, clock=lambda: FIXTURE_T0),
                         clock=lambda: FIXTURE_T0)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: build()))


def test_discover_reads_room_programs_and_skips_git_none(world, monkeypatch):
    src = world["src"]
    src.add(uid(0), "Manager-Session-336 #wfy-ns--local")
    src.add(uid(1), "[ap:EU5RD2] ⚡ QUICK PROGRAM · live #prog-root", parent=uid(0), note=POLICY_QUICK)
    src.add(uid(3), "[ap:RT86BM] PROGRAM · opted out #prog-root #git--none", parent=uid(0), note=POLICY_FULL)
    room_over(monkeypatch, ["EU5RD2", "RT86BM"])
    assert [unit.core for unit in run(world["ex"].discover())] == ["EU5RD2"]


def test_discover_refuses_an_unreadable_room_inventory(world, monkeypatch):
    from engine.room import Room

    def refuse(cls):
        raise RuntimeError("the fixture Room store is unreadable")
    monkeypatch.setattr(Room, "open", classmethod(refuse))
    with pytest.raises(RuntimeError, match="unreadable"):
        run(world["ex"].discover())


def test_discover_needs_no_known_cores(world, monkeypatch):
    """W1-F2 residual: the deleted oc_seal_status.known_cores() is not revived; the sweep's program inventory (sealed
    included, so a sealed root not yet archived still exports) is Room's paginated read."""
    import asyncio
    import oc_seal_status
    room_over(monkeypatch, ["EU5RD2"])
    assert hasattr(oc_seal_status, 'known_cores') is False
    assert asyncio.run(oc_seal_status.program_cores(include_sealed=True)) == {"EU5RD2"}
