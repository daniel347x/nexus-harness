"""The two live HTML export regressions, against temporary Git repositories only.

Use the checkout-local HTML door and real HTTP handler, not the production
launcher (which deliberately loads published origin/main).
"""
from contextlib import contextmanager
from copy import deepcopy
import functools
import http.client
import http.server
from pathlib import Path
import threading

import pytest

import oc_export as E
import oc_export_manifest as M
import oc_html as H
import phone_links_server as S
from test_oc_export import export, program, run, uid, world as export_world
from test_oc_html import PAGE, landed, migrated_prog_records, opened, world as html_world


def seed_index(repo):
    with repo.bulk():
        M.atomic_write_manifest(repo, "manifest.json", M.empty_index_manifest("2026-12-12T00:00:00Z"))
        repo.add(["manifest.json"])
        repo.commit("An existing root manifest with no exported units\n")


@contextmanager
def report_server(repo):
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(S.Handler, directory=str(repo.path)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def get_report(port, ident):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", f"/r/{ident}/")
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


@pytest.mark.parametrize("git_none", [False, True], ids=["unexported", "git-none"])
@pytest.mark.parametrize("quick", [False, True], ids=["full", "quick"])
def test_open_lookup_land_and_http_without_a_unit_manifest(html_world, git_none, quick):
    world = html_world
    repo, tree = world["repo"], world["tree"]
    seed_index(repo)
    if not quick:
        tree.nodes["root"]["note"] = "```yaml\npolicy:\n  profile: full\n```"
    if git_none:
        tree.nodes["root"]["name"] += " #git--none"
    lines = opened(world)
    folder = Path(next(line[9:] for line in lines if line.startswith("folder   ")))
    assert ("quick" in folder.parts) is quick
    assert "PROGAA" not in M.load_index_manifest(repo)["units"]
    assert E.artifact_dir(repo.path, "RPT001") == folder

    # The report page need not be beneath its home any more. Never create a
    # duplicate reports/ folder or call Workflowy when its token already exists.
    exporter = E.Exporter(repo, None, E.Settings(repository=repo.path, configured=True))
    assert run(exporter.folder_for("[ap:RPT001]", token="RPT001")) == folder
    assert not list(repo.path.glob("reports/*/*/RPT001"))
    raw = (PAGE.format("RPT001") + '<section id="lead">A usable report lead.</section>').encode()
    (folder / "index.html").write_bytes(raw)
    with report_server(repo) as port:
        assert get_report(port, "RPT001") == (200, raw)
        before = repo.head()
        receipt = landed(world)
        assert any(line.startswith("commit   ") for line in receipt)
        assert (folder / "lead.json").is_file()
        assert H.read_head(tree.nodes[tree.resolve("[ap:RPT001]")]["note"])["landed"]
        assert get_report(port, "RPT001") == (200, raw)
    assert E.artifact_dir(repo.path, "RPT001") == folder
    if git_none:
        assert repo.head() == before and "RPT001" not in M.load_index_manifest(repo)["artifacts"]
    else:
        assert repo.head() != before
        entry = M.load_index_manifest(repo)["artifacts"]["RPT001"]
        assert entry["repo_dir"] == folder.relative_to(repo.path).as_posix()
        assert entry["unit_core"] is None
    assert not list(repo.path.glob("reports/*/*/RPT001"))


@pytest.mark.parametrize("ident", ["RPT001", "3e03f393"])
@pytest.mark.parametrize("unit_kind", ["program", "dock"])
def test_apply_never_sweeps_an_unlanded_report_but_keeps_other_artifacts(export_world, ident, unit_kind):
    world = export_world
    repo, ex, src = world["repo"], world["ex"], world["src"]
    program(src)
    if unit_kind == "dock":
        src.nodes[uid(1)]["name"] = "[ap:EU5RD2] Desk report Dock #wfy-ns #git--nexus"

    def apply():
        return run(ex.export_unit(E.Unit(unit_kind, uid(1)), reason="Timer export", journal_through=None))

    first = apply()
    assert first.error is None, first.error
    folder = repo.path / first.folder / "artifacts" / ident
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("An unfinished report")
    (folder / "draft.md").write_text("Unfinished evidence")
    other = repo.path / first.folder / "artifacts" / "diagrams"
    other.mkdir()
    (other / "map.svg").write_text("<svg/>")
    (other / "draft.nexus-tmp").write_text("Not ready")
    (other / "huge.bin").write_bytes(b"x" * (E.L.ARTIFACT_LIMIT + 1))
    src.nodes[uid(3)]["note"] = "A real unit change forces a timer commit."
    again = apply()
    assert again.error is None and again.commit, again.error
    assert repo.ls_files(folder.relative_to(repo.path).as_posix()) == []
    assert (folder / "index.html").read_text() == "An unfinished report"
    unit = M.load_unit_manifest(repo, first.folder)
    assert ident not in {row["ident"] for row in unit["artifacts"]}
    assert ident not in M.load_index_manifest(repo)["artifacts"]
    assert f"{first.folder}/artifacts/diagrams/map.svg" in repo.ls_files(first.folder)
    assert not any(path.endswith(("huge.bin", ".nexus-tmp")) for path in repo.ls_files(first.folder))
    assert not repo.staged()


@pytest.mark.parametrize("land_first", [False, True], ids=["unit-first", "report-first"])
def test_apply_preserves_landed_manifests_without_committing_revisions(export_world, land_first):
    world = export_world
    repo, ex, src = world["repo"], world["ex"], world["src"]
    program(src)
    if land_first:
        seed_index(repo)
    else:
        assert export(world).error is None
    folder = run(ex.folder_for(uid(3), token="RPT001"))
    rel = folder.relative_to(repo.path).as_posix()
    (folder / "index.html").write_text("The landed report")
    (folder / "lead.json").write_text('{"markdown": "The landed lead"}')
    (folder / "old.svg").write_text("<svg/>")
    with repo.foreground():
        assert ex.commit_artifact(folder, title="A report", reason="Initial landing")
    if land_first:
        assert M.load_index_manifest(repo)["artifacts"]["RPT001"]["unit_core"] is None
    first = export(world)
    assert first.error is None, first.error
    unit = M.load_unit_manifest(repo, first.folder)
    artifact = deepcopy(next(row for row in unit["artifacts"] if row["ident"] == "RPT001"))
    assert artifact["files"] == ["index.html", "lead.json", "old.svg"] and artifact["has_lead"]
    assert M.load_index_manifest(repo)["artifacts"]["RPT001"]["unit_core"] == "EU5RD2"

    # Editing, adding, and removing report files before another land must leave
    # both HEAD and the manifest inventory at the previous landed version.
    (folder / "index.html").write_text("A report revision in progress")
    (folder / "lead.json").unlink()
    (folder / "old.svg").unlink()
    (folder / "new.svg").write_text("<svg>new</svg>")
    src.nodes[uid(3)]["note"] = "Another real unit change."
    for _ in range(2):
        out = export(world)
        assert out.error is None, out.error
        assert repo.show(f"{rel}/index.html") == "The landed report"
        assert repo.show(f"{rel}/lead.json") == '{"markdown": "The landed lead"}'
        assert repo.show(f"{rel}/old.svg") == "<svg/>"
        assert repo.show(f"{rel}/new.svg") is None
        assert M.load_unit_manifest(repo, first.folder)["artifacts"] == [artifact]
        assert M.load_index_manifest(repo)["artifacts"]["RPT001"] == {
            "ident": "RPT001", "repo_dir": rel, "unit_core": "EU5RD2"}
    (folder / "lead.json").write_text('{"markdown": "The revised lead"}')
    with repo.foreground():
        assert ex.commit_artifact(folder, title="A report", reason="Revised landing")
    out = export(world)
    assert out.error is None, out.error
    revised = M.load_unit_manifest(repo, first.folder)["artifacts"]
    assert revised[0]["files"] == ["index.html", "lead.json", "new.svg"]
    assert repo.show(f"{rel}/index.html") == "A report revision in progress"
    assert repo.show(f"{rel}/old.svg") is None
    assert M.load_index_manifest(repo)["artifacts"]["RPT001"]["unit_core"] == "EU5RD2"


def test_report_landed_between_prepare_and_apply_survives_manifest_publication(export_world):
    world = export_world
    repo, ex = world["repo"], world["ex"]
    program(world["src"])
    first = export(world)
    assert first.error is None, first.error
    prepared = run(ex.prepare_unit(E.Unit("program", uid(1)), reason="Timer tick", journal_through=None))
    try:
        folder = run(ex.folder_for(uid(3), token="RPT001"))
        (folder / "index.html").write_text("A report landed after preparation")
        with repo.foreground():
            assert ex.commit_artifact(folder, title="A report", reason="Foreground landing")
        assert ex.apply_unit(prepared, E.Outcome(unit="EU5RD2")) == "ok"
        assert M.load_unit_manifest(repo, first.folder)["artifacts"][0]["ident"] == "RPT001"
        assert M.load_index_manifest(repo)["artifacts"]["RPT001"]["unit_core"] == "EU5RD2"
    finally:
        import shutil
        shutil.rmtree(prepared.staged_dir)
