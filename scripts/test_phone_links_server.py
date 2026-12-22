"""The phone-links server: the old files at their old addresses, every HTML report at /r/‹ID›/ (found in nexus-data by
its identifier at each request, contained in its own folder), and address(), the one composer of a report's address.

A real server on an ephemeral port, a temporary nexus-data (no Git needed: the route reads the disk), no Workflowy.
"""
from __future__ import annotations

import functools
import http.client
import http.server
import json
import os
import threading

import pytest

import phone_links_server as S

PROGRAM = "programs/2026/11/quick/28--EU5RD2--program-data-on-disk"
INDEX = "<!doctype html><title>The design</title><p>[ap:RPT001]</p>"


@pytest.fixture
def server(tmp_path, monkeypatch):
    from engine.prog.reports import ReportsStore
    from engine.state import schema as state_schema
    from engine.store import Store

    repo = tmp_path / "nexus-data"
    (repo / ".git").mkdir(parents=True)
    report = repo / "reports/programs/EU5RD2--program-data-on-disk/202611/RPT001"
    (report / "pictures").mkdir(parents=True)
    (report / "index.html").write_text(INDEX, encoding="utf-8")
    (report / "pictures" / "map.svg").write_text("<svg/>", encoding="utf-8")
    (repo / PROGRAM).mkdir(parents=True)
    (repo / PROGRAM / "CARD.md").write_text("a program record, never served", encoding="utf-8")
    (report / "leak.md").symlink_to(repo / PROGRAM / "CARD.md")
    (repo / "reports/standalone/202611/LOOSE1").mkdir(parents=True)
    (repo / "reports/standalone/202611/LOOSE1/index.html").write_text("<title>loose</title>", encoding="utf-8")
    settings = tmp_path / "export.json"
    settings.write_text(json.dumps({"repository": str(repo)}), encoding="utf-8")
    monkeypatch.setattr(S.oc_export, "DEFAULT_SETTINGS_PATH", settings)

    engine_dir = tmp_path / "engine"
    engine_dir.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    with Store.open(engine_dir / "engine.sqlite3", create=True) as store:
        state_schema.ensure(store)
        ReportsStore(store)
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, artifact_path, "
                "created_at, landed_at, version, report_kind, repository) "
                "VALUES ('[ap:RPT001]', 'The design', '[ap:EU5RD2]', 'stop', 'landed', "
                "'reports/programs/EU5RD2--program-data-on-disk/202611/RPT001/index.html', "
                "1795904842.0, 1795904900.0, 1, 'program', 'nexus-data')"
            )
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, artifact_path, "
                "created_at, landed_at, version, report_kind, repository) "
                "VALUES ('[ap:LOOSE1]', 'Loose', NULL, 'request', 'landed', "
                "'reports/standalone/202611/LOOSE1/index.html', "
                "1795904842.0, 1795904900.0, 1, 'standalone', 'nexus-data')"
            )

    old = tmp_path / "phone-links"
    old.mkdir()
    (old / "safe-archiving-gap-2.html").write_text("<title>old page</title>", encoding="utf-8")
    (old / "diagram.mmd").write_text("graph TD; A-->B", encoding="utf-8")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(S.Handler, directory=str(old)))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield {"port": httpd.server_address[1], "repo": repo, "report": report}
    finally:
        httpd.shutdown()
        httpd.server_close()


def get(server, path, method="GET"):
    connection = http.client.HTTPConnection("127.0.0.1", server["port"], timeout=10)
    try:
        connection.request(method, path)          # sent as written: no client-side normalization of '..'
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_a_report_answers_at_its_address_with_its_index_and_its_files(server):
    status, headers, body = get(server, "/r/RPT001/")
    assert status == 200 and body.decode("utf-8") == INDEX
    assert headers["Content-type"] == "text/html; charset=utf-8" and headers["Cache-Control"] == "no-store"
    status, headers, body = get(server, "/r/RPT001/pictures/map.svg")
    assert (status, headers["Content-type"], body) == (200, "image/svg+xml", b"<svg/>")
    status, headers, body = get(server, "/r/RPT001/index.html?v=2")
    assert status == 200 and body.decode("utf-8") == INDEX
    status, headers, body = get(server, "/r/RPT001/", method="HEAD")
    assert status == 200 and body == b"" and headers["Content-Length"] == str(len(INDEX.encode("utf-8")))
    assert get(server, "/r/LOOSE1/")[0] == 200                          # a report on a page in no program


def test_a_folder_without_its_slash_redirects_and_a_subfolder_lists_nothing(server):
    status, headers, _ = get(server, "/r/RPT001")
    assert status == 301 and headers["Location"] == "/r/RPT001/"
    status, headers, _ = get(server, "/r/RPT001/pictures")
    assert status == 301 and headers["Location"] == "/r/RPT001/pictures/"
    assert get(server, "/r/RPT001/pictures/")[0] == 404                 # no index.html there, and no listing


@pytest.mark.parametrize("path", [
    "/r/RPT001/../../CARD.md", "/r/RPT001/%2e%2e/%2e%2e/CARD.md", "/r/RPT001/..%2f..%2fCARD.md",
    "/r/RPT001/leak.md", "/r/RPT001//etc/hostname", "/r/RPT001/%00",
])
def test_nothing_outside_the_reports_own_folder_is_reachable(server, path):
    assert get(server, path)[0] == 404


@pytest.mark.parametrize("path", ["/r/ZZZZZZ/", "/r/ZZZZZZ", "/r/bad!!/", "/r/rpt001/", "/r/", "/r",
                                  "/r/RPT001%2f..%2f..%2fCARD.md"])
def test_an_unknown_or_malformed_identifier_is_404(server, path):
    assert get(server, path)[0] == 404


def test_the_old_files_still_answer_at_their_old_addresses(server):
    status, headers, body = get(server, "/safe-archiving-gap-2.html")
    assert status == 200 and body == b"<title>old page</title>" and headers["Cache-Control"] == "no-store"
    status, headers, _ = get(server, "/diagram.mmd")
    assert status == 200 and headers["Content-type"] == "text/plain; charset=utf-8"


def test_a_program_promotion_under_programs_never_moves_the_clite_report(server):
    repo = server["repo"]
    moved = repo / PROGRAM.replace("/quick/", "/")
    os.rename(repo / PROGRAM, moved)
    status, _, body = get(server, "/r/RPT001/")
    assert status == 200 and body.decode("utf-8") == INDEX


def test_address_reads_the_origin_from_pane_remote(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "LIVE_REMOTE_CONFIG", tmp_path / "missing.json")
    assert S.address("ABC123") == "https://workstation1.tailnet42a.ts.net:8505/r/ABC123/"   # the repository's copy
    live = tmp_path / "pane-remote.json"
    live.write_text(json.dumps({"origin": "https://elsewhere.example.ts.net/", "login": "x"}), encoding="utf-8")
    monkeypatch.setattr(S, "LIVE_REMOTE_CONFIG", live)
    assert S.address("3e03f393") == "https://elsewhere.example.ts.net:8505/r/3e03f393/"     # the live copy wins
    for bad in ("../x", "abc123", "[ap:ABC123]", ""):
        with pytest.raises(ValueError):
            S.address(bad)
    live.write_text(json.dumps({"login": "x"}), encoding="utf-8")
    with pytest.raises(ValueError):
        S.address("ABC123")


def _snapshot(tmp_path, commit="d" * 40, checkout=None):
    snap = tmp_path / "runtime" / "opencode-companion" / commit
    (snap / "scripts").mkdir(parents=True)
    checkout = checkout or (tmp_path / "canonical")
    (checkout / "scripts").mkdir(parents=True)
    (snap / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": commit, "tree": "e" * 40, "root": str(snap), "checkout": str(checkout)}), encoding="utf-8")
    return snap, checkout, commit


def test_serve_logs_the_startup_identity_it_captured(tmp_path, monkeypatch, capsys):
    snap, _, commit = _snapshot(tmp_path)
    monkeypatch.setattr(S, "__file__", str(snap / "scripts" / "phone_links_server.py"))

    class Stop(Exception):
        pass

    class Server:
        def __init__(self, *args, **kwargs):
            pass

        def serve_forever(self):
            raise Stop

    monkeypatch.setattr(S.http.server, "ThreadingHTTPServer", Server)
    with pytest.raises(Stop):
        S.serve(root=str(tmp_path / "old"), port=0)
    assert f"phone-links: bound {commit[:8]} · opencode-companion main" in capsys.readouterr().out
    # Outside a snapshot the same log line says so rather than inventing a commit.
    monkeypatch.setattr(S, "__file__", str(tmp_path / "checkout" / "scripts" / "phone_links_server.py"))
    with pytest.raises(Stop):
        S.serve(root=str(tmp_path / "old"), port=0)
    assert "a checkout, not a published snapshot" in capsys.readouterr().out


def test_install_unit_writes_the_tracked_template_with_the_canonical_source_entry(tmp_path, capsys):
    from types import SimpleNamespace

    assert S.UNIT_DIR == S.Path("/etc/systemd/system")
    unit_dir = tmp_path / "systemd-system"
    unit_dir.mkdir()
    seen: list[tuple[list[str], str | None]] = []

    def fake_run(cmd, *, input=None, **kw):
        assert "timeout" not in kw
        assert "--user" not in cmd
        seen.append((list(cmd), input))
        if len(cmd) >= 3 and cmd[2] == "tee":
            S.Path(cmd[-1]).write_text(input or "", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    assert S.install_unit(unit_dir=unit_dir, run=fake_run, user="daniel347x", home="/home/daniel347x") == 0
    target = unit_dir / S.UNIT
    canonical = S.stable_entry("", origin=S.__file__)
    oc_sh = S.stable_entry("scripts/oc.sh", origin=S.__file__)
    rendered = target.read_text(encoding="utf-8")
    assert f'ExecStart=/bin/bash "{canonical}/scripts/source_entry.sh" --python-isolated scripts/phone_links_server.py' in rendered
    assert f'ExecStopPost=/bin/bash "{oc_sh}" engine stopped' in rendered
    assert "User=daniel347x" in rendered and "Group=daniel347x" in rendered and "Environment=HOME=/home/daniel347x" in rendered
    assert "WantedBy=multi-user.target" in rendered
    assert "@" not in rendered
    assert [c for c, _ in seen] == [
        ["sudo", "-n", "tee", str(target)],
        ["sudo", "-n", "chmod", "0644", str(target)],
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "--now", S.UNIT],
    ]
    assert "installed and enabled" in capsys.readouterr().out

    # Loud failure when any sudo -n systemctl step fails.
    def failing_run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="sudo: a password is required")

    assert S.install_unit(unit_dir=unit_dir, run=failing_run) == 1
    assert "sudo: a password is required" in capsys.readouterr().out

    # From a bound snapshot the same renderer still names the canonical checkout, never the snapshot folder.
    snap, checkout, _ = _snapshot(tmp_path, commit="f" * 40)
    snap_dir = tmp_path / "snapshot-units"
    snap_dir.mkdir()
    assert S.install_unit(unit_dir=snap_dir, origin=str(snap / "scripts" / "phone_links_server.py"), run=fake_run) == 0
    text = (snap_dir / S.UNIT).read_text(encoding="utf-8")
    assert f'ExecStart=/bin/bash "{checkout}/scripts/source_entry.sh"' in text
    assert str(snap) not in text


def test_p6_phone_links_serves_strictly_from_room_report_artifact_path_with_zero_artifact_dir(tmp_path, monkeypatch):
    """P6 ([ap:T97NBK] rev 2 R2/§4): /r/<ID>/ reads strictly Store.reader -> Room.report(ident).artifact_path."""
    from pathlib import Path
    from engine.prog.reports import ReportsStore
    from engine.state import schema as state_schema
    import engine.store as engine_store
    from engine.store import Store

    # Source contract: artifact_dir is completely absent from phone_links_server.py.
    source_text = Path(S.__file__).read_text(encoding="utf-8")
    assert "artifact_dir" not in source_text

    repo = tmp_path / "nexus-data"
    (repo / ".git").mkdir(parents=True)
    # Tracked reports on disk: legacy, C-lite program (+ asset), C-lite standalone.
    leg_dir = repo / "programs/2026/11/28--PROG01--old/artifacts/LEG001"
    prg_dir = repo / "reports/programs/PROG01--demo/202612/PRG001"
    std_dir = repo / "reports/standalone/202612/STD001"
    unrow_dir = repo / "reports/2026/11/UNROW1"
    slice_dir = repo / "beacon-slices"
    for d in (leg_dir, prg_dir / "img", std_dir, unrow_dir, slice_dir):
        d.mkdir(parents=True)
    (leg_dir / "index.html").write_text("<title>Legacy</title>[ap:LEG001]", encoding="utf-8")
    (prg_dir / "index.html").write_text("<title>Program</title>[ap:PRG001]", encoding="utf-8")
    (prg_dir / "img/a.svg").write_text("<svg/>", encoding="utf-8")
    (std_dir / "index.html").write_text("<title>Standalone</title>[ap:STD001]", encoding="utf-8")
    (unrow_dir / "index.html").write_text("<title>Unrowed</title>[ap:UNROW1]", encoding="utf-8")
    (slice_dir / "x.html").write_text("<title>Slice</title>", encoding="utf-8")
    (repo / "secret.txt").write_text("never served", encoding="utf-8")
    (prg_dir / "escape.txt").symlink_to(repo / "secret.txt")

    settings = tmp_path / "export.json"
    settings.write_text(json.dumps({"repository": str(repo)}), encoding="utf-8")
    monkeypatch.setattr(S.oc_export, "DEFAULT_SETTINGS_PATH", settings)

    engine_dir = tmp_path / "engine"
    engine_dir.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    db_path = engine_dir / "engine.sqlite3"
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        ReportsStore(store)
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, artifact_path, created_at, landed_at, version) "
                "VALUES ('[ap:LEG001]', 'Legacy', '[ap:PROG01]', 'stop', 'landed', "
                "'programs/2026/11/28--PROG01--old/artifacts/LEG001/index.html', 1796000000.0, 1796000100.0, 1)"
            )
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, artifact_path, created_at, landed_at, version, report_kind, repository) "
                "VALUES ('[ap:PRG001]', 'Prog', '[ap:PROG01]', 'stop', 'landed', "
                "'reports/programs/PROG01--demo/202612/PRG001/index.html', 1796000000.0, 1796000100.0, 1, 'program', 'nexus-data')"
            )
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, artifact_path, created_at, landed_at, version, report_kind, repository) "
                "VALUES ('[ap:STD001]', 'Std', NULL, 'request', 'landed', "
                "'reports/standalone/202612/STD001/index.html', 1796000000.0, 1796000100.0, 1, 'standalone', 'nexus-data')"
            )
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, artifact_path, created_at, version) "
                "VALUES ('[ap:OPEN01]', 'Open null path', NULL, 'request', 'open', NULL, 1796000000.0, 1)"
            )

    old = tmp_path / "phone-links"
    old.mkdir()
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(S.Handler, directory=str(old)))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    srv = {"port": httpd.server_address[1]}
    try:
        # 200 OK for tracked legacy, program (+ asset), standalone.
        assert get(srv, "/r/LEG001/")[0] == 200
        assert get(srv, "/r/PRG001/")[0] == 200
        st_svg, hdr_svg, body_svg = get(srv, "/r/PRG001/img/a.svg")
        assert (st_svg, hdr_svg["Content-type"], body_svg) == (200, "image/svg+xml", b"<svg/>")
        assert get(srv, "/r/STD001/")[0] == 200

        # 404 for unrowed disk files, beacon-slices, symlink/.. escapes, and NULL artifact_path.
        assert get(srv, "/r/UNROW1/")[0] == 404
        assert get(srv, "/r/OPEN01/")[0] == 404
        assert get(srv, "/r/PRG001/escape.txt")[0] == 404
        assert get(srv, "/r/PRG001/../../../../secret.txt")[0] == 404
        assert get(srv, "/r/PRG001/../../../../beacon-slices/x.html")[0] == 404

        # 503 under exclusive maintenance.lock (store_maintenance).
        with Store.open(db_path, exclusive=True):
            assert get(srv, "/r/PRG001/")[0] == 503

        # 503 under stale reader build.
        with monkeypatch.context() as mp:
            mp.setitem(engine_store.SCHEMA_CODE_VERSIONS, "prog.reports", (0, "kept"))
            assert get(srv, "/r/PRG001/")[0] == 503
    finally:
        httpd.shutdown()
        httpd.server_close()

