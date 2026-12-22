"""P4 rev 2.8 §11c Leg S10.5 acceptance tests: crash-safe relocation to Linux ext4 and read-only E: publication.

Runs strictly on isolated scratch ext4 repositories under pytest tmp_path and isolated scratch drvfs
repositories under /mnt/c/tmp/s105-drvfs-test-* (cleaned up in finally); NEVER touches live nexus-data,
live ~/nexus-data, live export.json, live export/status.json, or live systemd timers/services.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import errno
import functools
import http.client
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

import oc_backup as ob
import oc_export as E
import oc_export_relocate as R
import phone_links_server as PLS
from engine import identity
from engine.room import Room
from engine.store import Store
from memory import config as mem_config
from oc_export_git import Busy, GitError, Repo


def _setup_attested_export_actor(
    tmp_path: Path,
    monkeypatch,
    *,
    actor_id: str = "job:oc-export",
    unit: str = "oc-export.service",
    acts: tuple[str, ...] = ("own_failure", "notice"),
) -> None:
    """Configure tmp_path ownership/cgroup fixtures for an attested system job without editing repo config/field_ownership.toml."""
    acts_toml = ", ".join(json.dumps(a) for a in acts)
    cfg = tmp_path / "field_ownership.toml"
    cfg.write_text(
        "message_key_families = []\n\n"
        "[[extension_fillers]]\n"
        'piece = "F4"\n'
        'factory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\n'
        "store_modules = []\n\n"
        "[[non_session_actors]]\n"
        f'id = {json.dumps(actor_id)}\n'
        'kind = "job"\n'
        f'unit = {json.dumps(unit)}\n'
        f"acts = [{acts_toml}]\n",
        encoding="utf-8",
    )
    cg = tmp_path / "cgroup"
    cg.write_text(f"0::/system.slice/{unit}\n", encoding="utf-8")
    ns = tmp_path / "ns_cgroup"
    if not ns.exists() and not ns.is_symlink():
        os.symlink(identity.INIT_CGROUP_NS, ns)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    import engine.msg.store  # noqa: F401


HERE = Path(__file__).resolve().parent


class SimulatedCrash(BaseException):
    """Simulates SIGKILL inside relocate: unwinds only kernel fds without running clean abort."""


@dataclass
class FakeSystemd:
    timer_active: bool = True
    timer_enabled: bool = True
    service_is_active: bool = False
    events: list[str] = field(default_factory=list)
    unit: str = "oc-export"
    phone_links_unit: str = "oc-phone-links.service"

    def timer_status(self) -> tuple[bool, bool]:
        return self.timer_active, self.timer_enabled

    def stop_timer(self) -> None:
        self.timer_active = False
        self.events.append("stop_timer")

    def start_timer(self) -> None:
        self.timer_active = True
        self.events.append("start_timer")

    def stop_service(self) -> None:
        self.service_is_active = False
        self.events.append("stop_service")

    def service_active(self) -> bool:
        return self.service_is_active

    def restart_phone_links(self) -> tuple[bool, str]:
        self.events.append("restart_phone_links")
        return True, f"restarted {self.phone_links_unit}"


def _setup_scratch(tmp_path: Path, monkeypatch) -> dict:
    e_parent = tmp_path / "e-repos"
    e_parent.mkdir(parents=True)
    e_path = e_parent / "nexus-data"
    l_path = tmp_path / "linux-home" / "nexus-data"
    l_path.parent.mkdir(parents=True)
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    settings_file = cfg_dir / "export.json"
    status_file = cfg_dir / "status.json"
    relocate_lock = cfg_dir / "relocate.lock"
    mem_state = tmp_path / "memory-state"
    mem_state.mkdir()

    monkeypatch.setattr(E, "DEFAULT_SETTINGS_PATH", settings_file)
    monkeypatch.setattr(E, "DEFAULT_STATUS_PATH", status_file)
    monkeypatch.setattr(R, "relocate_lock_path", lambda: relocate_lock)
    monkeypatch.setattr(E, "_memory_state_for_repo", lambda repo, **_kw: mem_state)

    from engine.operations import ensure as ops_ensure
    from engine.state import schema as state_schema
    from engine.store import Store, default_path as engine_default_path

    with Store.open(engine_default_path(), create=True) as _init_store:
        state_schema.ensure(_init_store)
        ops_ensure(_init_store)

    repo_e = Repo(e_path)
    repo_e.init()
    # Seed initial state.json cursor + program record.
    repo_e.write("programs/2026/12/07--AAA111--demo/CARD.md", b"card v1\n")
    repo_e.add(["programs/2026/12/07--AAA111--demo/CARD.md"])
    repo_e.commit("AAA111 · demo · initial\n\nReason: seed\nJournal-Through: activity-2026-12.jsonl:128\n")
    state_json = repo_e.state_dir() / "state.json"
    state_json.write_text(
        json.dumps({"cursor": "activity-2026-12.jsonl:128",
                    "units": {"u1": {"kind": "program", "root_id": "u1", "core": "AAA111"}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    E.save_settings(E.Settings(repository=e_path, configured=True), settings_file)
    return {
        "e_parent": e_parent,
        "e_path": e_path,
        "l_path": l_path,
        "repo_e": repo_e,
        "settings_file": settings_file,
        "status_file": status_file,
        "relocate_lock": relocate_lock,
        "mem_state": mem_state,
        "systemd": FakeSystemd(),
    }


def _commit_file(repo_path: Path, rel: str, content: bytes, msg: str) -> str:
    r = Repo(repo_path)
    r.write(rel, content)
    r.add([rel])
    return r.commit(msg)


def _spawn_helper_python(code: str, *, env: dict | None = None) -> subprocess.Popen:
    run_env = {**os.environ, "PYTHONPATH": str(HERE), **(env or {})}
    return subprocess.Popen(
        [sys.executable, "-u", "-c", code],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=run_env,
    )


def _write_pending_request(mem_state: Path, req_id: str, rel: str, body: str) -> Path:
    active = mem_state / "requests" / "active"
    active.mkdir(parents=True, exist_ok=True)
    path = active / f"000001-{req_id}.json"
    path.write_text(json.dumps({
        "id": req_id, "seq": 1, "kind": "claim", "key": f"claim:{req_id}",
        "state": "pending", "payload": {"rel": rel, "body": body},
    }) + "\n", encoding="utf-8")
    return path


def _drain_pending_request(repo_path: Path, mem_state: Path, req_path: Path) -> str:
    """Minimal S10.2-faithful request drain using Repo.foreground() and atomic move to requests/done/."""
    req = json.loads(req_path.read_text(encoding="utf-8"))
    r = Repo(repo_path)
    with r.foreground():
        r.write(req["payload"]["rel"], req["payload"]["body"].encode("utf-8"))
        r.add([req["payload"]["rel"]])
        sha = r.commit(f"memory · {req['id']}\n\nRequest: {req['id']}\n")
    done_dir = mem_state / "requests" / "done"
    done_dir.mkdir(parents=True, exist_ok=True)
    req["state"] = "done"
    req["commit"] = sha
    side = done_dir / f".{req_path.name}.tmp"
    side.write_text(json.dumps(req) + "\n", encoding="utf-8")
    os.replace(side, done_dir / req_path.name)
    req_path.unlink()
    return sha


# ============================================================================= 1. Dry run, apply, cursor, FF, fence

def test_s10_5_dry_run_apply_cursor_carry_ff_and_e_commit_fence(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    head_before = R.read_head(e_path)
    notices: list[dict] = []

    def fake_send(**kwargs):
        notices.append(kwargs)
        return ({"id": len(notices), "key": kwargs["key"]}, True)

    # Dry run via CLI parser & relocate() mutates nothing.
    assert E.main(["relocate", "--to", str(l_path), "--json"]) == 0
    dry = R.relocate(to_path=l_path, apply=False, systemd=env["systemd"], send_notice=fake_send)
    assert dry["dry_run"] is True and dry["class"] == 3 and dry["action"] == "relocate"
    assert not l_path.exists()
    assert not R.is_fenced(e_path)
    assert not R._is_regular_file(e_path / ".git" / "nexus-export")
    assert E.load_settings().repository == e_path
    assert env["systemd"].events == []

    # Apply executes 5-step handoff cleanly.
    res = R.relocate(to_path=l_path, apply=True, systemd=env["systemd"], send_notice=fake_send)
    assert res["applied"] is True and res["action"] == "relocated" and res["class"] == 3
    assert env["systemd"].events == ["stop_timer", "restart_phone_links", "start_timer"]
    assert R.read_head(l_path) == head_before
    assert R.read_head(e_path) == head_before

    # Cursor carried into Linux state.json.
    l_state = json.loads((l_path / ".git" / "nexus-export" / "state.json").read_text(encoding="utf-8"))
    assert l_state["cursor"] == "activity-2026-12.jsonl:128"
    assert "u1" in l_state["units"]

    # Settings updated atomically; E: fenced ON & RETIRED -> Linux; Linux unfenced & no gpg.program.
    cfg = E.load_settings()
    assert cfg.repository == l_path and cfg.view_repository == e_path and cfg.view_paused is False
    assert R.is_fenced(e_path) is True and R.local_gpg_program(e_path) == "/bin/false"
    assert R._read_retired(e_path / ".git" / "nexus-export") == l_path
    assert R.is_fenced(l_path) is False and R.local_gpg_program(l_path) is None
    assert R._origin_matches(e_path, l_path) is True

    # Direct `git commit` on E: fails closed (commit.gpgsign=true, gpg.program=/bin/false),
    # while publish_view and `git fsck --full` pass.
    (e_path / "stray.txt").write_text("stray\n", encoding="utf-8")
    R._git(e_path, "add", "stray.txt")
    code, _, _ = R._git(e_path, "commit", "-m", "should fail", check=False)
    assert code != 0
    assert R.read_head(e_path) == head_before
    R._git(e_path, "reset", "-q", "HEAD", "--", "stray.txt")
    (e_path / "stray.txt").unlink()
    fsck_code, _, _ = R._git(e_path, "fsck", "--full", check=False)
    assert fsck_code == 0

    # Commit on Linux; next publish_view fast-forwards E: without taking Linux writer.lock.
    c2 = _commit_file(l_path, "programs/2026/12/07--AAA111--demo/CARD.md", b"card v2\n", "AAA111 · update\n")
    assert R.read_head(e_path) == head_before
    with Repo(l_path).foreground():
        vs = R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused, send_notice=fake_send)
    assert vs is not None
    assert vs["view_head"] == c2 and vs["view_behind_s"] == 0.0 and vs["view_blocked"] is None
    assert R.read_head(e_path) == c2
    assert (e_path / "programs/2026/12/07--AAA111--demo/CARD.md").read_text(encoding="utf-8") == "card v2\n"
    assert notices == []

    # Verify cmd_run end-of-run hook runs publish_view and populates view_* in export/status.json.
    # (oc_export.py:1933-1942 still forwards legacy intake/state_path until checkpoint 9c updates oc_export.py.)
    c3 = _commit_file(l_path, "programs/2026/12/07--AAA111--demo/CARD.md", b"card v3\n", "AAA111 · update 3\n")

    async def noop_with_source(repo, settings, body, **_kw):
        return []

    monkeypatch.setattr(E, "with_source", noop_with_source)
    monkeypatch.setattr(
        E, "publish_view",
        lambda repo, settings=None, **_kw: R.publish_view(
            repo, settings.view_repository, paused=bool(settings.view_paused), send_notice=fake_send,
        ),
    )
    assert E.cmd_run(SimpleNamespace(sweep=False)) == 0
    assert R.read_head(e_path) == c3
    st = json.loads(env["status_file"].read_text(encoding="utf-8"))
    assert st["view_head"] == c3 and st["view_behind_s"] == 0.0 and st["view_blocked"] is None


# ============================================================================= 2. Dirty clone, status & nexus:view

def test_s10_5_dirty_clone_stops_ff_export_status_names_it_and_nexus_view_raises_once_and_clears(
    tmp_path, monkeypatch, capsys,
):
    _setup_attested_export_actor(tmp_path, monkeypatch)
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    from engine.state import schema as state_schema

    mail_store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(mail_store)
    try:
        R.relocate(to_path=l_path, apply=True, systemd=env["systemd"], store=mail_store)
        cfg = E.load_settings()

        # Hand-edit README.md on E: (outside artifact folders).
        orig_readme = (e_path / "README.md").read_bytes()
        hand_edited = orig_readme + b"\nHand edit by Dan.\n"
        (e_path / "README.md").write_bytes(hand_edited)

        # Upstream changes a DIFFERENT file: fast-forward still succeeds, hand edit untouched!
        c_other = _commit_file(l_path, "other.md", b"unrelated\n", "unrelated change\n")
        vs_ok = R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused, store=mail_store)
        assert vs_ok["view_head"] == c_other and vs_ok["view_blocked"] is None
        assert (e_path / "README.md").read_bytes() == hand_edited
        assert Room.over(mail_store).messages(to="role:inbox", sender="job:oc-export", kind="notice", state="waiting")["items"] == []
        assert not (Repo(l_path).state_dir() / "view-state.json").exists()

        # Now upstream changes README.md (same file): fast-forward stops, E: file unchanged, act-2 notice sent ONCE!
        c_clash = _commit_file(l_path, "README.md", orig_readme + b"\nUpstream edit.\n", "readme change\n")
        vs_blk1 = R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused,
                                 now=time.time() + 1000, store=mail_store)
        assert vs_blk1["view_head"] == c_other
        assert vs_blk1["view_blocked"] is not None
        assert vs_blk1["view_blocked"]["files"] == ["README.md"]
        assert (e_path / "README.md").read_bytes() == hand_edited
        assert not (Repo(l_path).state_dir() / "view-state.json").exists()
        msgs1 = Room.over(mail_store).messages(to="role:inbox", sender="job:oc-export", kind="notice", state="waiting")["items"]
        assert len(msgs1) == 1
        assert msgs1[0]["key"].startswith("nexus:view:blocked:")
        payload1 = json.loads(msgs1[0]["body"])
        assert payload1["action"] == "raise" and payload1["key"] == R.VIEW_ITEM_KEY
        assert "README.md" in payload1["detail"]["files"]

        # Second blocked publication does NOT send a duplicate notice (read from core messages, zero view-state.json)!
        vs_blk2 = R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused,
                                 now=time.time() + 1060, store=mail_store)
        assert vs_blk2["view_blocked"]["files"] == ["README.md"]
        msgs2 = Room.over(mail_store).messages(to="role:inbox", sender="job:oc-export", kind="notice", state="waiting")["items"]
        assert len(msgs2) == 1

        # Write status record & verify `oc.sh export status` names README.md (text & --json).
        E.write_status(Repo(l_path), ok=True, run_s=0.1, view_status=vs_blk2)
        monkeypatch.setattr(E, "timer_state", lambda: {"installed": True, "enabled": "enabled", "active": "active"})
        capsys.readouterr()
        assert E.cmd_status(SimpleNamespace(json=False)) == 0
        txt = capsys.readouterr().out
        assert "README.md" in txt and "view publication blocked" in txt
        assert E.cmd_status(SimpleNamespace(json=True)) == 0
        js = json.loads(capsys.readouterr().out)
        assert js["view"]["view_blocked"]["files"] == ["README.md"]

        # Operator restores README.md on E: -> publication resumes and sends ONE clear notice!
        (e_path / "README.md").write_bytes(orig_readme)
        vs_resumed = R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused, store=mail_store)
        assert vs_resumed["view_head"] == c_clash and vs_resumed["view_behind_s"] == 0.0
        assert vs_resumed["view_blocked"] is None
        msgs3 = Room.over(mail_store).messages(to="role:inbox", sender="job:oc-export", kind="notice", state="waiting")["items"]
        assert len(msgs3) == 2
        assert msgs3[1]["key"].startswith("nexus:view:cleared:")
        assert json.loads(msgs3[1]["body"])["action"] == "clear"

        # Subsequent healthy tick sends NO additional clear notice.
        R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused, store=mail_store)
        msgs4 = Room.over(mail_store).messages(to="role:inbox", sender="job:oc-export", kind="notice", state="waiting")["items"]
        assert len(msgs4) == 2
    finally:
        mail_store.close()


# ============================================================================= 3. Phone-links & path consumers

def test_s10_5_report_landed_in_linux_served_at_once_by_phone_links_and_memory_config(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    # Relocate with publication paused so E: does NOT get the subsequent report commit!
    R.relocate(to_path=l_path, apply=True, pause_view=True, systemd=env["systemd"],
               send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True))

    # Verify memory.config resolves nexus_data from export.json -> Linux path.
    user_mem = tmp_path / "user-memory.json"
    user_mem.write_text(json.dumps({"state_dir": str(env["mem_state"])}), encoding="utf-8")
    cfg_mem = mem_config.load(user_path=user_mem)
    assert Path(cfg_mem["nexus_data"]).resolve() == l_path.resolve()

    # Land HTML report directly into Linux copy via Exporter.commit_artifact (with valid root & unit manifests).
    import oc_export_manifest as M

    settings = E.load_settings()
    assert settings.repository == l_path
    repo_l = Repo(l_path)
    unit_folder = "programs/2026/12/07--AAA111--demo"
    unit_manifest = {
        "schema": M.UNIT_SCHEMA,
        "unit_kind": "program",
        "program_profile": "full",
        "layout_mode": "chapters",
        "folder": unit_folder,
        "unit_core": "AAA111",
        "unit_id": "[ap:AAA111]",
        "node_uuid": "00000001-0000-4000-8000-000000000001",
        "card_path": f"{unit_folder}/CARD.md",
        "title": "demo",
        "created_day_ny": "2026-12-07",
        "updated_at": "2026-12-07T00:00:00Z",
        "records": [],
        "docks": [],
        "artifacts": [],
    }
    index_manifest = M.upsert_index_entry(M.empty_index_manifest("2026-12-07T00:00:00Z"), unit_manifest)
    with repo_l.foreground():
        M.atomic_write_manifest(repo_l, f"{unit_folder}/manifest.json", unit_manifest)
        M.atomic_write_manifest(repo_l, "manifest.json", index_manifest)
        repo_l.add([f"{unit_folder}/manifest.json", "manifest.json"])
        repo_l.commit("AAA111 · seed manifests\n")

    report_dir = l_path / f"{unit_folder}/artifacts/RPT901"
    report_dir.mkdir(parents=True)
    html_body = "<!doctype html><title>Linux Report</title><p>[ap:RPT901]</p>"
    (report_dir / "index.html").write_text(html_body, encoding="utf-8")
    ex = E.Exporter(repo_l, None, settings, log=lambda *a: None)
    with repo_l.foreground():
        sha = ex.commit_artifact(report_dir, title="Linux Report", reason="oc.sh html land")
    assert sha is not None
    assert not (e_path / "programs/2026/12/07--AAA111--demo/artifacts/RPT901").exists()

    # Seed engine store with tracked prog_reports row so phone_links_server resolves /r/RPT901/ through Room.report.
    from engine.prog.reports import ReportsStore
    from engine.state import schema as state_schema
    from engine.store import Store

    engine_dir = tmp_path / "engine"
    engine_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    with Store.open(engine_dir / "engine.sqlite3", create=True) as engine_store:
        state_schema.ensure(engine_store)
        ReportsStore(engine_store)
        with engine_store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, artifact_path, "
                "created_at, landed_at, version, report_kind, repository) "
                "VALUES ('[ap:RPT901]', 'Linux Report', '[ap:AAA111]', 'stop', 'landed', ?, "
                "1796600000.0, 1796600100.0, 1, 'program', 'nexus-data')",
                (f"{unit_folder}/artifacts/RPT901/index.html",),
            )

    # Real phone_links_server serves /r/RPT901/ immediately from Linux copy!
    old_dir = tmp_path / "old-phone-links"
    old_dir.mkdir()
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(PLS.Handler, directory=str(old_dir)))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        conn.request("GET", "/r/RPT901/")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        conn.close()
        assert resp.status == 200 and body == html_body
    finally:
        httpd.shutdown()
        httpd.server_close()


# ============================================================================= 4. oc.sh backup verify group K on clone

def test_s10_5_backup_verify_passes_group_k_on_relocated_e_clone(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path, e_parent = env["e_path"], env["l_path"], env["e_parent"]
    R.relocate(to_path=l_path, apply=True, systemd=env["systemd"],
               send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True))
    _commit_file(l_path, "programs/2026/12/07--AAA111--demo/note.md", b"hello clone\n", "AAA111 · note\n")
    cfg = E.load_settings()
    vs = R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused,
                        send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True))
    assert vs["view_blocked"] is None and R.read_head(e_path) == R.read_head(l_path)

    # Run genuine oc_backup daily K snapshot + verify_backup on the relocated, fenced E: clone.
    _setup_attested_export_actor(
        tmp_path,
        monkeypatch,
        actor_id="job:wsl-backup-daily",
        unit="wsl-backup-daily.service",
        acts=("own_failure", "notice", "backup_deadline"),
    )
    t0 = datetime(2026, 12, 7, 10, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(ob, "utc_now", lambda: t0)
    monkeypatch.setattr(ob, "_local_now", lambda: datetime(2026, 12, 7, 5, 20).astimezone())
    real_cap = ob._run_capture
    monkeypatch.setattr(
        ob, "_run_capture",
        lambda argv, *a, **kw: (0, b"", b"") if argv[:2] == ["systemctl", "show"] else real_cap(argv, *a, **kw),
    )

    real_cfg = json.loads(ob.CONFIG_PATH.read_text(encoding="utf-8"))
    b_home = tmp_path / "b-home"
    b_home.mkdir()
    b_root = tmp_path / "b-root"
    b_state = tmp_path / "b-state"
    k_group = dict(real_cfg["groups"]["K"], roots=[str(e_parent)], exclude_worktree_roots=[], second_root=None)
    cfg_raw = {k: v for k, v in real_cfg.items() if k not in ("library_root", "library_repository")}
    cfg_raw.update(home=str(b_home), local_root=str(b_root), state_dir=str(b_state), groups={"K": k_group})
    cfg_path = tmp_path / "backup-k.json"
    cfg_path.write_text(json.dumps(cfg_raw), encoding="utf-8")
    bcfg = ob.load_config(cfg_path)
    ob.init(bcfg)

    code, run_entry = ob.run_snapshot(bcfg, "daily", now=t0)
    assert code == 0, run_entry
    k_snap = next(s for s in run_entry["snapshots"] if s.endswith("-daily-git"))
    vcode, ventry = ob.verify_backup(bcfg, k_snap, now=t0 + timedelta(minutes=5))
    assert vcode == 0 and ventry["outcome"] == "ok", ventry


# ============================================================================= 5. Pre-move refusals & --allow-dirty-view

def test_s10_5_refuses_intent_dirty_artifacts_unlanded_reports_and_allow_dirty_view_pauses(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path, mem_state = env["e_path"], env["l_path"], env["mem_state"]

    # 5a. Standing git-intent.json refuses even with --allow-dirty-view.
    intent = mem_state / "git-intent.json"
    intent.write_text('{"paths": ["memory/a.md"], "message": "x"}\n', encoding="utf-8")
    with pytest.raises(R.RelocateError, match="git-intent.json"):
        R.relocate(to_path=l_path, apply=True, allow_dirty_view=True, systemd=env["systemd"])
    intent.unlink()

    # 5b. Untracked artifact file refuses without --allow-dirty-view.
    art_file = e_path / "programs/2026/12/07--AAA111--demo/artifacts/RPT101/draft.html"
    art_file.parent.mkdir(parents=True)
    art_file.write_text("<title>in progress</title>", encoding="utf-8")
    with pytest.raises(R.RelocateError, match="RPT101/draft.html"):
        R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])

    # 5c. Empty unlanded pre-move report directory also refuses without --allow-dirty-view.
    art_file.unlink()
    art_file.parent.rmdir()
    empty_rpt = e_path / "reports/2026/12/RPT102"
    empty_rpt.mkdir(parents=True)
    with pytest.raises(R.RelocateError, match="reports/2026/12/RPT102"):
        R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])

    # Put back an untracked artifact file and proceed with --allow-dirty-view!
    _setup_attested_export_actor(tmp_path, monkeypatch)
    from engine.state import schema as state_schema

    mail_store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(mail_store)
    try:
        art_file.parent.mkdir(parents=True)
        art_file.write_text("<title>pre-move</title>", encoding="utf-8")
        res = R.relocate(
            to_path=l_path, apply=True, allow_dirty_view=True, systemd=env["systemd"], store=mail_store,
        )
        assert res["applied"] is True and res["view_paused"] is True
        assert E.load_settings().view_paused is True
        # Dirty E: files are untouched and reported via act-2 Mail notice + export/status.json!
        assert art_file.read_text(encoding="utf-8") == "<title>pre-move</title>"
        assert empty_rpt.is_dir()
        msgs = Room.over(mail_store).messages(to="role:inbox", sender="job:oc-export", kind="notice", state="waiting")["items"]
        assert len(msgs) == 1 and json.loads(msgs[0]["body"])["action"] == "raise"
        status_rec = json.loads(env["status_file"].read_text(encoding="utf-8"))
        assert status_rec["view_blocked"]["paused"] is True
        assert any("RPT101/draft.html" in f for f in status_rec["late_e_artifacts"])

        # Commit on Linux while paused: publish_view does NOT fast-forward E: and does NOT touch E: files!
        c_new = _commit_file(l_path, "programs/2026/12/07--AAA111--demo/CARD.md", b"card v2\n", "AAA111 · v2\n")
        cfg = E.load_settings()
        vs_paused = R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused, store=mail_store)
        assert vs_paused["view_paused"] is True and R.read_head(e_path) != c_new
        assert art_file.read_text(encoding="utf-8") == "<title>pre-move</title>"

        # Operator cleans E: artifacts and unpauses -> publication resumes, fast-forwards, sends clear notice!
        art_file.unlink()
        art_file.parent.rmdir()
        empty_rpt.rmdir()
        unp = R.set_view_paused(False, store=mail_store)
        assert unp["view_paused"] is False
        assert R.read_head(e_path) == c_new
        assert unp["view_status"]["view_blocked"] is None
        msgs_after = Room.over(mail_store).messages(to="role:inbox", sender="job:oc-export", kind="notice", state="waiting")["items"]
        assert len(msgs_after) == 2 and json.loads(msgs_after[-1]["body"])["action"] == "clear"
    finally:
        mail_store.close()


# ============================================================================= 6. Late write to E: artifact after move

def test_s10_5_late_write_to_e_artifact_untouched_and_raises_nexus_view(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    _commit_file(e_path, "programs/2026/12/07--AAA111--demo/artifacts/RPT201/index.html", b"v1\n", "AAA111 · rpt\n")
    R.relocate(to_path=l_path, apply=True, systemd=env["systemd"],
               send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True))

    # Late write to E: artifact (both modified tracked and new untracked).
    tracked_art = e_path / "programs/2026/12/07--AAA111--demo/artifacts/RPT201/index.html"
    late_art = e_path / "programs/2026/12/07--AAA111--demo/artifacts/RPT202/late.html"
    tracked_art.write_bytes(b"late hand edit\n")
    late_art.parent.mkdir(parents=True)
    late_art.write_bytes(b"late untracked writer\n")

    # Upstream Linux advances.
    c_new = _commit_file(l_path, "programs/2026/12/07--AAA111--demo/CARD.md", b"v2\n", "AAA111 · v2\n")
    sent_log: list[dict] = []
    cfg = E.load_settings()
    vs = R.publish_view(
        Repo(l_path), cfg.view_repository, paused=cfg.view_paused,
        send_notice=lambda **kw: (sent_log.append(kw), ({"id": len(sent_log), "key": kw["key"]}, True))[1],
    )

    assert vs["view_blocked"] is not None and vs["view_blocked"]["reason"] == "late_e_artifacts"
    assert R.read_head(e_path) != c_new
    # Neither late E: artifact was overwritten, unlinked, or restored!
    assert tracked_art.read_bytes() == b"late hand edit\n"
    assert late_art.read_bytes() == b"late untracked writer\n"
    assert any("RPT201/index.html" in f for f in vs["late_e_artifacts"])
    assert any("RPT202/late.html" in f for f in vs["late_e_artifacts"])
    assert len(sent_log) == 1
    body = json.loads(sent_log[0]["body"])
    assert body["action"] == "raise"
    assert any("RPT202/late.html" in f for f in body["detail"]["files"])


# ============================================================================= 7. Paused unverified I_old holder clean abort

def test_s10_5_paused_unverified_i_old_holder_aborts_cleanly_with_concurrent_s10_2_writer(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    head_before = R.read_head(e_path)

    # Spawn a real unverified holder process holding an open fd to E:'s writer.lock (I_old) with NO waiting/ mark.
    wlock = Repo(e_path).writer_lock_path
    wlock.parent.mkdir(parents=True, exist_ok=True)
    wlock.touch()
    holder = _spawn_helper_python(
        f"import time; f = open({str(wlock)!r}, 'a'); print('HELD', flush=True); time.sleep(30)"
    )
    assert holder.stdout.readline().strip() == "HELD"

    writer_proc_box: list[subprocess.Popen] = []

    def spawn_concurrent_s10_2_writer(*, e_path, l_path):
        code = f"""
from pathlib import Path
from oc_export_git import Repo
r = Repo(Path({str(e_path)!r}))
print('STARTING', flush=True)
with r.foreground():
    r.write('memory/redirected.md', b'landed on E after abort\\n')
    r.add(['memory/redirected.md'])
    sha = r.commit('memory · after abort\\n\\nRequest: req-abort-1\\n')
    print(f'COMMITTED {{r.path}} {{sha}}', flush=True)
"""
        proc = _spawn_helper_python(code)
        assert proc.stdout.readline().strip() == "STARTING"
        l_wait = l_path / ".git" / "nexus-export" / "waiting"
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if l_wait.is_dir() and any(not p.name.startswith(".") for p in l_wait.iterdir()):
                break
            time.sleep(0.02)
        assert l_wait.is_dir() and any(not p.name.startswith(".") for p in l_wait.iterdir())
        writer_proc_box.append(proc)

    try:
        with pytest.raises(R.RelocateAborted) as exc_info:
            R.relocate(
                to_path=l_path, apply=True, systemd=env["systemd"],
                hooks={"after_step3": spawn_concurrent_s10_2_writer},
            )
        assert str(holder.pid) in str(exc_info.value)
        assert any(h["pid"] == holder.pid for h in exc_info.value.holders)

        w_out, w_err = writer_proc_box[0].communicate(timeout=15)
        assert writer_proc_box[0].returncode == 0, w_err
        assert w_out.strip().startswith(f"COMMITTED {e_path} "), w_out

        # Zero Linux commits; Linux durably fenced + reverse RETIRED -> E:; E: restored & unfenced; timer restored!
        assert R.read_head(l_path) == head_before
        assert R.is_fenced(l_path) is True and R.local_gpg_program(l_path) == "/bin/false"
        assert R._read_retired(l_path / ".git" / "nexus-export") == e_path
        assert not R._is_regular_file(e_path / ".git" / "nexus-export")
        assert (e_path / ".git" / "nexus-export").is_dir()
        assert R.is_fenced(e_path) is False and R.local_gpg_program(e_path) is None
        assert E.load_settings().repository == e_path
        assert env["systemd"].timer_active is True
        assert Repo(e_path).show("memory/redirected.md") == "landed on E after abort\n"
    finally:
        holder.kill()
        holder.wait(timeout=5)
        for p in writer_proc_box:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)


def test_s10_5_proc_scan_fails_closed_on_unreadable_companion_python_git_fd(tmp_path, monkeypatch):
    fake_proc = tmp_path / "proc"
    # Non-sensitive root daemon: ignored.
    (fake_proc / "101").mkdir(parents=True)
    (fake_proc / "101" / "stat").write_text("101 (systemd-journal) S 1 1 1 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0 100\n")
    (fake_proc / "101" / "comm").write_text("systemd-journald\n")
    (fake_proc / "101" / "cmdline").write_bytes(b"/lib/systemd/systemd-journald\x00")
    (fake_proc / "101" / "fd").mkdir()
    # Companion / Python process (same UID, unreadable fd): MUST fail closed!
    (fake_proc / "202").mkdir(parents=True)
    (fake_proc / "202" / "stat").write_text("202 (python3) S 1 1 1 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0 100\n")
    (fake_proc / "202" / "comm").write_text("python3\n")
    (fake_proc / "202" / "cmdline").write_bytes(b"/usr/bin/python3\x00/mnt/e/opencode-companion/scripts/oc_desk.py\x00")
    (fake_proc / "202" / "fd").mkdir()
    # Dead/zombie python process ('Z', all kernel fds already closed): skipped!
    (fake_proc / "303").mkdir(parents=True)
    (fake_proc / "303" / "stat").write_text("303 (python3) Z 1 1 1 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0 100\n")
    (fake_proc / "303" / "comm").write_text("python3\n")
    (fake_proc / "303" / "cmdline").write_bytes(b"")
    (fake_proc / "303" / "fd").mkdir()
    # Root git process: MUST STILL fail closed!
    (fake_proc / "404").mkdir(parents=True)
    (fake_proc / "404" / "stat").write_text("404 (git) S 1 1 1 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0 100\n")
    (fake_proc / "404" / "comm").write_text("git\n")
    (fake_proc / "404" / "cmdline").write_bytes(b"/usr/bin/git\x00-C\x00/tmp/x\x00commit\x00")
    (fake_proc / "404" / "fd").mkdir()

    real_listdir = os.listdir

    def guarded_listdir(p):
        if Path(p) in (fake_proc / "101" / "fd", fake_proc / "202" / "fd",
                       fake_proc / "303" / "fd", fake_proc / "404" / "fd"):
            raise PermissionError("EACCES")
        return real_listdir(p)

    monkeypatch.setattr(os, "listdir", guarded_listdir)
    holders = R.scan_unverified_holders({(1, 999)}, [], proc_root=fake_proc, self_pid=999999)
    assert sorted(h["pid"] for h in holders) == [202, 404]


# ============================================================================= 8-10. Crash-mid-abort proofs (i), (ii), (iii)

@pytest.mark.parametrize("phase", ["i_after_4a_fence", "ii_double_retired", "iii_after_4b_restore_dir"])
def test_s10_5_crash_mid_abort_proofs_i_ii_iii(tmp_path, monkeypatch, phase):
    """Crash-mid-abort proofs (i), (ii), (iii): neither copy ever both writable, queued request never lost,
    rerun classifies Class 2, finishes abort cleanly back to E:, and next drain commits on E:."""
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path, mem_state = env["e_path"], env["l_path"], env["mem_state"]
    head_before = R.read_head(e_path)

    req_path = _write_pending_request(mem_state, f"req-{phase}", f"memory/{phase}.md", f"body {phase}\n")
    wlock = Repo(e_path).writer_lock_path
    wlock.parent.mkdir(parents=True, exist_ok=True)
    wlock.touch()
    holder = _spawn_helper_python(
        f"import time; f = open({str(wlock)!r}, 'a'); print('HELD', flush=True); time.sleep(30)"
    )
    assert holder.stdout.readline().strip() == "HELD"

    hook_key = {
        "i_after_4a_fence": "after_4a_fence",
        "ii_double_retired": "after_4a_retired",
        "iii_after_4b_restore_dir": "after_4b_restore_dir",
    }[phase]

    def crash_now(**kw):
        raise SimulatedCrash(phase)

    try:
        with pytest.raises(SimulatedCrash):
            R.relocate(
                to_path=l_path, apply=True, systemd=env["systemd"],
                hooks={hook_key: crash_now},
            )

        if phase == "i_after_4a_fence":
            assert R.is_fenced(l_path) is True and not R._is_regular_file(l_path / ".git" / "nexus-export")
            with pytest.raises(GitError):
                _drain_pending_request(l_path, mem_state, req_path)
            assert R.is_fenced(e_path) is True
            code_e, _, _ = R._git(e_path, "commit", "--allow-empty", "-m", "e blocked", check=False)
            assert code_e != 0
        elif phase == "ii_double_retired":
            assert R._read_retired(e_path / ".git" / "nexus-export") == l_path
            assert R._read_retired(l_path / ".git" / "nexus-export") == e_path
            with pytest.raises(Busy, match="double-RETIRED"):
                with Repo(e_path).bulk():
                    pass
            with pytest.raises(Busy, match="double-RETIRED"):
                _drain_pending_request(e_path, mem_state, req_path)
        else:
            assert (e_path / ".git" / "nexus-export").is_dir() and R.is_fenced(e_path) is True
            assert R._read_retired(l_path / ".git" / "nexus-export") == e_path
            with pytest.raises(GitError):
                _drain_pending_request(l_path, mem_state, req_path)

        assert R.read_head(l_path) == head_before
        assert R.read_head(e_path) == head_before
        assert req_path.is_file()

        state = R.classify_state(e_path, l_path, E.load_settings().repository)
        assert state.relocate_class == 2
        recovery = R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])
        assert recovery["class"] == 2 and recovery["action"] == "completed_interrupted_abort"
        assert R.is_fenced(e_path) is False and R.local_gpg_program(e_path) is None
        assert R.is_fenced(l_path) is True and R._read_retired(l_path / ".git" / "nexus-export") == e_path
        assert E.load_settings().repository == e_path

        sha = _drain_pending_request(l_path, mem_state, req_path)
        assert R.read_head(e_path) == sha and R.read_head(l_path) == head_before
        assert Repo(e_path).show(f"memory/{phase}.md") == f"body {phase}\n"
        assert not req_path.exists()
        assert (mem_state / "requests" / "done" / req_path.name).is_file()
    finally:
        holder.kill()
        holder.wait(timeout=5)


# ============================================================================= 11-12. Class 1 crash recovery proofs

@pytest.mark.parametrize("crash_mode", ["after_step3", "after_4a_gpg_program_before_gpgsign"])
def test_s10_5_class1_crash_preserves_c_linux_and_unsets_stray_gpg_program(tmp_path, monkeypatch, crash_mode):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path, mem_state = env["e_path"], env["l_path"], env["mem_state"]
    req_path = _write_pending_request(mem_state, f"req-c1-{crash_mode}", "memory/c-linux.md", "committed on linux\n")

    holder = None
    try:
        if crash_mode == "after_step3":
            hooks = {"after_step3": lambda **kw: (_ for _ in ()).throw(SimulatedCrash("step3"))}
        else:
            wlock = Repo(e_path).writer_lock_path
            wlock.parent.mkdir(parents=True, exist_ok=True)
            wlock.touch()
            holder = _spawn_helper_python(
                f"import time; f = open({str(wlock)!r}, 'a'); print('HELD', flush=True); time.sleep(30)"
            )
            assert holder.stdout.readline().strip() == "HELD"
            hooks = {"abort_4a_before_gpgsign": lambda: (_ for _ in ()).throw(SimulatedCrash("before_gpgsign"))}

        with pytest.raises(SimulatedCrash):
            R.relocate(to_path=l_path, apply=True, systemd=env["systemd"], hooks=hooks)

        if crash_mode == "after_4a_gpg_program_before_gpgsign":
            assert R.local_gpg_program(l_path) == "/bin/false"
            assert R.is_fenced(l_path) is False

        c_linux = _drain_pending_request(e_path, mem_state, req_path)
        assert R.read_head(l_path) == c_linux
        assert (mem_state / "requests" / "done" / req_path.name).is_file()

        if holder is not None:
            holder.kill()
            holder.wait(timeout=5)
            holder = None

        state = R.classify_state(e_path, l_path, E.load_settings().repository)
        assert state.relocate_class == 1
        res = R.relocate(to_path=l_path, apply=True, systemd=env["systemd"],
                         send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True))
        assert res["class"] == 1 and res["action"] == "completed_class1"
        assert R.read_head(l_path) == c_linux
        assert R.local_gpg_program(l_path) is None and R.is_fenced(l_path) is False
        assert R.is_fenced(e_path) is True and R.local_gpg_program(e_path) == "/bin/false"
        assert E.load_settings().repository == l_path
        assert E.load_settings().view_repository == e_path
        assert Repo(l_path).show("memory/c-linux.md") == "committed on linux\n"
    finally:
        if holder is not None and holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)


def test_s10_5_class1_with_remaining_paused_holder_finishes_step5_paused(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    wlock = Repo(e_path).writer_lock_path
    wlock.parent.mkdir(parents=True, exist_ok=True)
    wlock.touch()
    holder = _spawn_helper_python(
        f"import time; f = open({str(wlock)!r}, 'a'); print('HELD', flush=True); time.sleep(30)"
    )
    assert holder.stdout.readline().strip() == "HELD"
    try:
        with pytest.raises(SimulatedCrash):
            R.relocate(
                to_path=l_path, apply=True, systemd=env["systemd"],
                hooks={"after_step3": lambda **kw: (_ for _ in ()).throw(SimulatedCrash("step3"))},
            )
        sent_log: list[dict] = []
        res = R.relocate(
            to_path=l_path, apply=True, systemd=env["systemd"],
            send_notice=lambda **kw: (sent_log.append(kw), ({"id": len(sent_log), "key": kw["key"]}, True))[1],
        )
        assert res["class"] == 1 and res["view_paused"] is True
        assert any(h["pid"] == holder.pid for h in res["remaining_holders"])
        assert E.load_settings().repository == l_path and E.load_settings().view_paused is True
        assert len(sent_log) == 1
        body = json.loads(sent_log[0]["body"])
        assert body["action"] == "raise"
        assert holder.pid in body["detail"]["blocking_pids"]
    finally:
        holder.kill()
        holder.wait(timeout=5)


# ============================================================================= 13. Class 4 diverged / non-ancestor refusals

def test_s10_5_class4_refuses_linux_only_commit_diverged_inconsistent_and_broken_head(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    head_e = R.read_head(e_path)

    R._clone_to_staging(e_path, l_path, expected_head=head_e)
    c_linux = _commit_file(l_path, "memory/precious.md", b"do not lose\n", "linux-only commit\n")

    # 13a. Linux strictly ahead of E: outside Class 1 -> MUST refuse loudly without removing/re-cloning Linux!
    with pytest.raises(R.RelocateError, match="Class 4"):
        R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])
    assert R.read_head(l_path) == c_linux
    assert Repo(l_path).show("memory/precious.md") == "do not lose\n"

    # 13b. Diverged HEADs -> Class 4 prints both HEADs and observed flags!
    c_e = _commit_file(e_path, "memory/e-side.md", b"e side\n", "e-only commit\n")
    with pytest.raises(R.RelocateError) as exc_div:
        R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])
    msg = str(exc_div.value)
    assert "Class 4" in msg and c_e[:12] in msg and c_linux[:12] in msg and "e_retired" in msg
    assert R.read_head(l_path) == c_linux and R.read_head(e_path) == c_e

    # 13c. cfg_target == Linux with l_abort == True -> Class 4 refuses loudly!
    E.save_settings(E.Settings(repository=l_path, view_repository=e_path, configured=True), env["settings_file"])
    R.set_commit_fence(l_path)
    with pytest.raises(R.RelocateError, match="Class 4"):
        R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])
    R.clear_commit_fence(l_path)
    E.save_settings(E.Settings(repository=e_path, configured=True), env["settings_file"])

    # 13d. Broken/unreadable HEAD in ~/nexus-data/.git -> Class 4 refuses loudly!
    (l_path / ".git" / "HEAD").write_text("ref: refs/heads/nonexistent-branch\n", encoding="utf-8")
    with pytest.raises(R.RelocateError, match="Class 4"):
        R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])


# ============================================================================= 14. Concurrent relocate.lock refusal

def test_s10_5_concurrent_relocate_lock_fails_immediately(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    with R.acquire_relocate_lock(env["relocate_lock"]):
        t0 = time.monotonic()
        with pytest.raises(Busy, match="relocate.lock"):
            R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])
        assert time.monotonic() - t0 < 0.25
        assert not l_path.exists()
        assert not R.is_fenced(e_path)


# ============================================================================= 15. Unpaused pre-S10 LOCK_NB vs S10.2 waiting/

def test_s10_5_unpaused_pre_s10_lock_nb_and_s10_2_waiting_mark_holders_succeed(tmp_path, monkeypatch):
    # 15a. Pre-S10 LOCK_NB caller hits Busy, closes I_old before step 4's single scan, fails closed on retry -> relocate succeeds!
    env_a = _setup_scratch(tmp_path / "case-a", monkeypatch)
    e_a, l_a = env_a["e_path"], env_a["l_path"]
    wlock_a = Repo(e_a).writer_lock_path
    wlock_a.parent.mkdir(parents=True, exist_ok=True)
    wlock_a.touch()
    legacy_wlock_a = e_a / ".git" / "nexus-export" / "writer.lock"
    run_env = {**os.environ, "PYTHONPATH": str(HERE)}
    pre_s10 = subprocess.Popen(
        [sys.executable, "-u", "-c", f"""
import fcntl, sys
from pathlib import Path
from oc_export_git import Repo
f = open({str(wlock_a)!r}, 'a')
print('OPENED', flush=True)
sys.stdin.readline()
try:
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print('UNEXPECTED_LOCK', flush=True)
except BlockingIOError:
    f.close()
    print('BUSY_CLOSED', flush=True)
sys.stdin.readline()
try:
    open({str(legacy_wlock_a)!r}, 'a')
    print('RETRY_LEGACY_OPENED', flush=True)
except OSError as e:
    print(f'RETRY_LEGACY_FAILED {{type(e).__name__}}', flush=True)
try:
    Repo(Path({str(e_a)!r})).lock(wait=False)
    print('RETRY_LOCK_OPENED', flush=True)
except OSError as e:
    print(f'RETRY_FAILED {{type(e).__name__}}', flush=True)
"""],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=run_env,
    )
    assert pre_s10.stdout.readline().strip() == "OPENED"

    def close_pre_s10_before_scan(**_kw):
        pre_s10.stdin.write("go\n")
        pre_s10.stdin.flush()
        assert pre_s10.stdout.readline().strip() == "BUSY_CLOSED"

    res_a = R.relocate(
        to_path=l_a, apply=True, systemd=env_a["systemd"],
        hooks={"after_step2": close_pre_s10_before_scan},
        send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True),
    )
    pre_s10.stdin.write("retry\n")
    pre_s10.stdin.flush()
    out_a, err_a = pre_s10.communicate(timeout=10)
    assert res_a["applied"] is True and res_a["action"] == "relocated"
    assert "RETRY_LEGACY_FAILED" in out_a and "RETRY_FAILED" in out_a, (out_a, err_a)

    # 15b. S10.2 Repo.foreground() holder with waiting/<pid>-<start_time> mark does NOT block relocation,
    # wakes at step 5, detects RETIRED/inode mismatch, and commits on Linux!
    env_b = _setup_scratch(tmp_path / "case-b", monkeypatch)
    e_b, l_b = env_b["e_path"], env_b["l_path"]
    s10_2_box: list[subprocess.Popen] = []

    def spawn_s10_2_before_step3(*, e_path, l_path):
        proc = _spawn_helper_python(f"""
from pathlib import Path
from oc_export_git import Repo
r = Repo(Path({str(e_path)!r}))
print('STARTING', flush=True)
with r.foreground():
    r.write('memory/fg-during-move.md', b'committed on linux after step 5\\n')
    r.add(['memory/fg-during-move.md'])
    sha = r.commit('memory · fg during move\\n\\nRequest: req-fg-move\\n')
    print(f'COMMITTED {{r.path}} {{sha}}', flush=True)
""")
        assert proc.stdout.readline().strip() == "STARTING"
        e_wait = e_path / ".git" / "nexus-export" / "waiting"
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if e_wait.is_dir() and any(p.name.startswith(f"{proc.pid}-") for p in e_wait.iterdir()):
                break
            time.sleep(0.02)
        assert e_wait.is_dir() and any(p.name.startswith(f"{proc.pid}-") for p in e_wait.iterdir())
        time.sleep(0.1)
        s10_2_box.append(proc)

    try:
        res_b = R.relocate(
            to_path=l_b, apply=True, systemd=env_b["systemd"],
            hooks={"after_step2": spawn_s10_2_before_step3},
            send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True),
        )
        assert res_b["applied"] is True and res_b["action"] == "relocated"
        out_b, err_b = s10_2_box[0].communicate(timeout=15)
        assert s10_2_box[0].returncode == 0, err_b
        assert out_b.strip().startswith(f"COMMITTED {l_b} "), out_b
        assert Repo(l_b).show("memory/fg-during-move.md") == "committed on linux after step 5\n"
    finally:
        for p in s10_2_box:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)


# ============================================================================= 16. Class 3 completed-abort rerun & step-3 race

def test_s10_5_class3_completed_abort_rerun_after_e_advances_and_step3_isadir_race(tmp_path, monkeypatch):
    env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]

    wlock = Repo(e_path).writer_lock_path
    wlock.parent.mkdir(parents=True, exist_ok=True)
    wlock.touch()
    holder = _spawn_helper_python(
        f"import time; f = open({str(wlock)!r}, 'a'); print('HELD', flush=True); time.sleep(30)"
    )
    assert holder.stdout.readline().strip() == "HELD"
    try:
        with pytest.raises(R.RelocateAborted):
            R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])
    finally:
        holder.kill()
        holder.wait(timeout=5)

    c_e_new = _commit_file(e_path, "programs/2026/12/07--AAA111--demo/post-abort.md", b"newer on E\n", "AAA111 · newer\n")
    state = R.classify_state(e_path, l_path, E.load_settings().repository)
    assert state.relocate_class == 3

    raced = {"done": False}

    def recreate_race_dir(attempt: int):
        if attempt == 0 and not raced["done"]:
            raced["done"] = True
            nx = e_path / ".git" / "nexus-export"
            nx.mkdir(parents=True, exist_ok=True)
            (nx / "writer.lock").touch()
            assert R.is_fenced(e_path) is True

    res = R.relocate(
        to_path=l_path, apply=True, systemd=env["systemd"],
        hooks={"step3_before_replace": recreate_race_dir},
        send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True),
    )
    assert raced["done"] is True
    assert res["applied"] is True and res["action"] == "relocated" and res["class"] == 3
    assert R.read_head(l_path) == c_e_new
    assert Repo(l_path).show("programs/2026/12/07--AAA111--demo/post-abort.md") == "newer on E\n"
    assert not R.find_crash_temp_folders(l_path)


# ============================================================================= 17. Real drvfs & pre-RETIRED unwind

def _assert_drvfs_mount(path: Path) -> None:
    """Assert that /mnt/c is a genuine WSL drvfs (9p) mount so drvfs tests never silently run on ext4."""
    mounts = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace")
    assert any(
        len(parts := line.split()) >= 4 and parts[1] == "/mnt/c" and "drvfs" in parts[3]
        for line in mounts.splitlines()
    ), f"/mnt/c is not a drvfs mount; cannot validate drvfs rename behavior for {path}"


def _setup_drvfs_scratch(tmp_path: Path, monkeypatch) -> tuple[Path, dict]:
    """Create a real drvfs scratch source repo under /mnt/c/tmp/s105-drvfs-test-* with an ext4 destination."""
    drvfs_base = Path("/mnt/c/tmp")
    _assert_drvfs_mount(drvfs_base)
    drvfs_root = drvfs_base / f"s105-drvfs-test-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    e_parent = drvfs_root / "e-repos"
    e_parent.mkdir(parents=True, exist_ok=True)
    e_path = e_parent / "nexus-data"
    l_path = tmp_path / "linux-home" / "nexus-data"
    l_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    settings_file = cfg_dir / "export.json"
    status_file = cfg_dir / "status.json"
    relocate_lock = cfg_dir / "relocate.lock"
    mem_state = tmp_path / "memory-state"
    mem_state.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(E, "DEFAULT_SETTINGS_PATH", settings_file)
    monkeypatch.setattr(E, "DEFAULT_STATUS_PATH", status_file)
    monkeypatch.setattr(R, "relocate_lock_path", lambda: relocate_lock)
    monkeypatch.setattr(E, "_memory_state_for_repo", lambda repo, **_kw: mem_state)

    from engine.operations import ensure as ops_ensure
    from engine.state import schema as state_schema
    from engine.store import Store, default_path as engine_default_path

    with Store.open(engine_default_path(), create=True) as _init_store:
        state_schema.ensure(_init_store)
        ops_ensure(_init_store)

    repo_e = Repo(e_path)
    repo_e.init()
    repo_e.write("programs/2026/12/07--AAA111--demo/CARD.md", b"drvfs card v1\n")
    repo_e.add(["programs/2026/12/07--AAA111--demo/CARD.md"])
    repo_e.commit("AAA111 · demo · initial\n\nReason: seed\nJournal-Through: activity-2026-12.jsonl:256\n")
    state_json = repo_e.state_dir() / "state.json"
    state_json.write_text(
        json.dumps({"cursor": "activity-2026-12.jsonl:256",
                    "units": {"u1": {"kind": "program", "root_id": "u1", "core": "AAA111"}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    # Seed stale legacy lock files inside E:/.git/nexus-export/ to match live E:'s pre-fix state.
    (e_path / ".git" / "nexus-export" / "run.lock").touch()
    (e_path / ".git" / "nexus-export" / "writer.lock").touch()
    E.save_settings(E.Settings(repository=e_path, configured=True), settings_file)
    return drvfs_root, {
        "e_parent": e_parent,
        "e_path": e_path,
        "l_path": l_path,
        "repo_e": repo_e,
        "settings_file": settings_file,
        "status_file": status_file,
        "relocate_lock": relocate_lock,
        "mem_state": mem_state,
        "systemd": FakeSystemd(),
    }


def test_s10_5_real_drvfs_class3_apply_and_publish_view(tmp_path, monkeypatch):
    """Real WSL drvfs source (/mnt/c/tmp/s105-drvfs-test-*) -> ext4 destination: full Class 3 --apply
    succeeds without EACCES (even with stale legacy locks in E:/.git/nexus-export/), retires E:,
    redirects S10.2 writers to Linux, and fast-forwards E: via publish_view."""
    drvfs_root, env = _setup_drvfs_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    try:
        head_before = R.read_head(e_path)
        res = R.relocate(
            to_path=l_path, apply=True, systemd=env["systemd"],
            send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True),
        )
        assert res["applied"] is True and res["action"] == "relocated" and res["class"] == 3
        assert env["systemd"].events == ["stop_timer", "restart_phone_links", "start_timer"]
        assert R.read_head(l_path) == head_before
        assert R.read_head(e_path) == head_before
        assert R._read_retired(e_path / ".git" / "nexus-export") == l_path
        assert (e_path / ".git" / "nexus-export.retired").is_dir()
        assert R.is_fenced(e_path) is True and R.local_gpg_program(e_path) == "/bin/false"
        assert R.is_fenced(l_path) is False and R.local_gpg_program(l_path) is None
        cfg = E.load_settings()
        assert cfg.repository == l_path and cfg.view_repository == e_path and cfg.view_paused is False
        l_state = json.loads((l_path / ".git" / "nexus-export" / "state.json").read_text(encoding="utf-8"))
        assert l_state["cursor"] == "activity-2026-12.jsonl:256"

        # S10.2 writers targeting E: (foreground, bulk, run_lock) follow RETIRED to Linux cleanly.
        redirected = Repo(e_path)
        with redirected.foreground():
            assert redirected.path == l_path
            redirected.write("programs/2026/12/07--AAA111--demo/CARD.md", b"drvfs card v2\n")
            redirected.add(["programs/2026/12/07--AAA111--demo/CARD.md"])
            c2 = redirected.commit("AAA111 · update via redirect\n\nRequest: req-drvfs-1\n")
        redirected_bulk = Repo(e_path)
        with redirected_bulk.bulk():
            assert redirected_bulk.path == l_path
        redirected_run = Repo(e_path)
        with redirected_run.run_lock(wait=False):
            assert redirected_run.path == l_path

        # Post-move publish_view fast-forwards real drvfs E: clone cleanly.
        vs = R.publish_view(Repo(l_path), cfg.view_repository, paused=cfg.view_paused,
                            send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True))
        assert vs is not None and vs["view_blocked"] is None and vs["view_head"] == c2
        assert R.read_head(e_path) == c2
        assert (e_path / "programs/2026/12/07--AAA111--demo/CARD.md").read_text(encoding="utf-8") == "drvfs card v2\n"
    finally:
        shutil.rmtree(drvfs_root, ignore_errors=True)
        assert not drvfs_root.exists()


@pytest.mark.parametrize("fs_kind", ["ext4", "drvfs"])
@pytest.mark.parametrize("fail_point", ["retire_fn_error", "before_replace_error"])
def test_s10_5_pre_retired_step3_failure_unwinds_fence_and_timer(tmp_path, monkeypatch, fs_kind, fail_point):
    """Any step-3 failure before RETIRED is written unwinds E:'s commit fence (commit.gpgsign=false and
    gpg.program unset), restores E:/.git/nexus-export/, cleans up the zero-commit Linux clone, and
    restarts oc-export.timer when it was active before --apply."""
    drvfs_root: Path | None = None
    if fs_kind == "drvfs":
        drvfs_root, env = _setup_drvfs_scratch(tmp_path, monkeypatch)
    else:
        env = _setup_scratch(tmp_path, monkeypatch)
    e_path, l_path = env["e_path"], env["l_path"]
    try:
        hooks: dict = {}
        if fail_point == "retire_fn_error":
            def fail_retire(*args, **kwargs):
                raise PermissionError(errno.EACCES, "Permission denied", str(e_path / ".git" / "nexus-export"))
            monkeypatch.setattr(R, "_retire_nexus_export", fail_retire)
            expected_exc = PermissionError
        else:
            def fail_before_replace(attempt: int):
                raise OSError(errno.EIO, "injected step3 failure before RETIRED")
            hooks["step3_before_replace"] = fail_before_replace
            expected_exc = OSError

        with pytest.raises(expected_exc):
            R.relocate(to_path=l_path, apply=True, systemd=env["systemd"], hooks=hooks)

        # E: MUST NOT be stranded fenced or with oc-export.timer stopped!
        assert R.is_fenced(e_path) is False
        assert R.local_gpg_program(e_path) is None
        assert env["systemd"].timer_active is True
        assert env["systemd"].events == ["stop_timer", "start_timer"]
        assert E.load_settings().repository == e_path
        assert not R._is_regular_file(e_path / ".git" / "nexus-export")
        assert (e_path / ".git" / "nexus-export").is_dir()
        assert not (e_path / ".git" / "nexus-export.retired").exists()
        assert not l_path.exists()

        # E: can commit normally again, and next dry run classifies Class 3 cleanly.
        c_after = _commit_file(e_path, "programs/2026/12/07--AAA111--demo/post-fail.md", b"still writable\n", "post-fail\n")
        assert R.read_head(e_path) == c_after
        dry = R.relocate(to_path=l_path, apply=False, systemd=env["systemd"])
        assert dry["class"] == 3 and dry["action"] == "relocate"
    finally:
        if drvfs_root is not None:
            shutil.rmtree(drvfs_root, ignore_errors=True)
            assert not drvfs_root.exists()


def test_s10_5_pre_retired_failure_respects_initially_inactive_timer(tmp_path, monkeypatch):
    """When oc-export.timer was inactive before --apply, pre-RETIRED unwind clears E:'s fence without starting timer."""
    env = _setup_scratch(tmp_path, monkeypatch)
    env["systemd"] = FakeSystemd(timer_active=False, timer_enabled=False)
    e_path, l_path = env["e_path"], env["l_path"]

    def fail_retire(*args, **kwargs):
        raise PermissionError(errno.EACCES, "injected", str(e_path / ".git" / "nexus-export"))

    monkeypatch.setattr(R, "_retire_nexus_export", fail_retire)
    with pytest.raises(PermissionError):
        R.relocate(to_path=l_path, apply=True, systemd=env["systemd"])
    assert R.is_fenced(e_path) is False
    assert R.local_gpg_program(e_path) is None
    assert env["systemd"].timer_active is False
    assert env["systemd"].events == []


def test_s10_5_real_drvfs_abort_4a_4b_4c_race_class1_class2_and_legacy_holder(tmp_path, monkeypatch):
    """Real drvfs coverage for ALL non-happy-path renames:
    (a) Step 4 clean abort 4a->4b->4c on drvfs with unverified I_old holder;
    (b) Class 2 interrupted-abort recovery on drvfs;
    (c) Step 3 IsADirectoryError race on drvfs (recreated dir with writer.lock);
    (d) Class 1 crash recovery on drvfs;
    (e) External paused legacy holder on E:/.git/nexus-export/writer.lock on drvfs unwinds cleanly pre-RETIRED.
    """
    # (a) Clean abort 4a -> 4b -> 4c on real drvfs
    drvfs_a, env_a = _setup_drvfs_scratch(tmp_path / "a", monkeypatch)
    holder_a = None
    try:
        e_a, l_a = env_a["e_path"], env_a["l_path"]
        wlock_a = Repo(e_a).writer_lock_path
        wlock_a.parent.mkdir(parents=True, exist_ok=True)
        wlock_a.touch()
        holder_a = _spawn_helper_python(
            f"import time; f = open({str(wlock_a)!r}, 'a'); print('HELD', flush=True); time.sleep(30)"
        )
        assert holder_a.stdout.readline().strip() == "HELD"
        with pytest.raises(R.RelocateAborted) as exc_a:
            R.relocate(to_path=l_a, apply=True, systemd=env_a["systemd"])
        assert str(holder_a.pid) in str(exc_a.value)
        assert R.is_fenced(e_a) is False and R.local_gpg_program(e_a) is None
        assert (e_a / ".git" / "nexus-export").is_dir() and not R._is_regular_file(e_a / ".git" / "nexus-export")
        assert R.is_fenced(l_a) is True and R._read_retired(l_a / ".git" / "nexus-export") == e_a
        assert env_a["systemd"].timer_active is True
    finally:
        if holder_a is not None and holder_a.poll() is None:
            holder_a.kill()
            holder_a.wait(timeout=5)
        shutil.rmtree(drvfs_a, ignore_errors=True)
        assert not drvfs_a.exists()

    # (b) Class 2 interrupted-abort recovery on real drvfs + (c) step-3 race on real drvfs
    drvfs_b, env_b = _setup_drvfs_scratch(tmp_path / "b", monkeypatch)
    holder_b = None
    try:
        e_b, l_b = env_b["e_path"], env_b["l_path"]
        wlock_b = Repo(e_b).writer_lock_path
        wlock_b.parent.mkdir(parents=True, exist_ok=True)
        wlock_b.touch()
        holder_b = _spawn_helper_python(
            f"import time; f = open({str(wlock_b)!r}, 'a'); print('HELD', flush=True); time.sleep(30)"
        )
        assert holder_b.stdout.readline().strip() == "HELD"
        with pytest.raises(SimulatedCrash):
            R.relocate(
                to_path=l_b, apply=True, systemd=env_b["systemd"],
                hooks={"after_4a_retired": lambda **kw: (_ for _ in ()).throw(SimulatedCrash("4a"))},
            )
        assert R.classify_state(e_b, l_b, E.load_settings().repository).relocate_class == 2
        rec_b = R.relocate(to_path=l_b, apply=True, systemd=env_b["systemd"])
        assert rec_b["class"] == 2 and rec_b["action"] == "completed_interrupted_abort"
        assert R.is_fenced(e_b) is False and (e_b / ".git" / "nexus-export").is_dir()

        holder_b.kill()
        holder_b.wait(timeout=5)
        holder_b = None

        # (c) Step-3 race on real drvfs (recreated .git/nexus-export/ with writer.lock inside)
        raced = {"done": False}

        def recreate_race_drvfs(attempt: int):
            if attempt == 0 and not raced["done"]:
                raced["done"] = True
                nx = e_b / ".git" / "nexus-export"
                nx.mkdir(parents=True, exist_ok=True)
                (nx / "writer.lock").touch()

        res_c = R.relocate(
            to_path=l_b, apply=True, systemd=env_b["systemd"],
            hooks={"step3_before_replace": recreate_race_drvfs},
            send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True),
        )
        assert raced["done"] is True
        assert res_c["applied"] is True and res_c["class"] == 3
        assert R._read_retired(e_b / ".git" / "nexus-export") == l_b
    finally:
        if holder_b is not None and holder_b.poll() is None:
            holder_b.kill()
            holder_b.wait(timeout=5)
        shutil.rmtree(drvfs_b, ignore_errors=True)
        assert not drvfs_b.exists()

    # (d) Class 1 crash recovery on real drvfs
    drvfs_d, env_d = _setup_drvfs_scratch(tmp_path / "d", monkeypatch)
    try:
        e_d, l_d = env_d["e_path"], env_d["l_path"]
        with pytest.raises(SimulatedCrash):
            R.relocate(
                to_path=l_d, apply=True, systemd=env_d["systemd"],
                hooks={"after_step3": lambda **kw: (_ for _ in ()).throw(SimulatedCrash("step3"))},
            )
        assert R.classify_state(e_d, l_d, E.load_settings().repository).relocate_class == 1
        res_d = R.relocate(to_path=l_d, apply=True, systemd=env_d["systemd"],
                           send_notice=lambda **kw: ({"id": 1, "key": kw["key"]}, True))
        assert res_d["class"] == 1 and res_d["action"] == "completed_class1"
        assert E.load_settings().repository == l_d and R.is_fenced(e_d) is True
    finally:
        shutil.rmtree(drvfs_d, ignore_errors=True)
        assert not drvfs_d.exists()

    # (e) External paused legacy holder on E:/.git/nexus-export/writer.lock on real drvfs
    drvfs_e, env_e = _setup_drvfs_scratch(tmp_path / "e", monkeypatch)
    holder_e = None
    try:
        e_e, l_e = env_e["e_path"], env_e["l_path"]
        legacy_wlock = e_e / ".git" / "nexus-export" / "writer.lock"
        holder_e = _spawn_helper_python(
            f"import time; f = open({str(legacy_wlock)!r}, 'a'); print('HELD', flush=True); time.sleep(30)"
        )
        assert holder_e.stdout.readline().strip() == "HELD"
        with pytest.raises(R.RelocateAborted) as exc_e:
            R.relocate(to_path=l_e, apply=True, systemd=env_e["systemd"])
        assert str(holder_e.pid) in str(exc_e.value)
        # Pre-RETIRED unwind left E: unfenced, timer active, clone cleaned up, and E:/.git/nexus-export/ intact!
        assert R.is_fenced(e_e) is False and R.local_gpg_program(e_e) is None
        assert env_e["systemd"].timer_active is True
        assert (e_e / ".git" / "nexus-export").is_dir() and not R._is_regular_file(e_e / ".git" / "nexus-export")
        assert not l_e.exists()
    finally:
        if holder_e is not None and holder_e.poll() is None:
            holder_e.kill()
            holder_e.wait(timeout=5)
        shutil.rmtree(drvfs_e, ignore_errors=True)
        assert not drvfs_e.exists()


def test_relocate_nonblocking_flock_sync_service_stop_and_loud_mail_errors(tmp_path):
    # 1. _open_flock is strictly non-blocking and fails lock_busy by name.
    lock_file = tmp_path / "writer.lock"
    h1 = R._open_flock(lock_file)
    try:
        with pytest.raises(Busy, match="lock_busy:"):
            R._open_flock(lock_file)
    finally:
        h1.close()

    # 2. _ensure_service_inactive stops synchronously without sleeping and raises immediately if still active.
    sd_ok = FakeSystemd(service_is_active=True)
    R._ensure_service_inactive(sd_ok)
    assert sd_ok.events == ["stop_service"] and sd_ok.service_active() is False

    class StuckSystemd(FakeSystemd):
        def stop_service(self) -> None:
            self.events.append("stop_service")  # stays active!

    sd_stuck = StuckSystemd(service_is_active=True)
    with pytest.raises(R.RelocateError, match="still active after synchronous stop"):
        R._ensure_service_inactive(sd_stuck)

    # 3. sync_view_item propagates Mail failure loudly (no return False swallow, no view-state.json).
    def fail_notice(**_kwargs):
        raise RuntimeError("mail refused")

    with pytest.raises(RuntimeError, match="mail refused"):
        R.sync_view_item(
            Repo(tmp_path / "linux"),
            view_path=tmp_path / "view",
            blocked={"reason": "merge_blocked", "files": ["README.md"], "error": "blocked"},
            now=1_800_000_000.0,
            send_notice=fail_notice,
        )
    assert not (tmp_path / "linux/.git/nexus-export/view-state.json").exists()




def test_s10_5_relocate_and_view_pause_preserve_settings_docks(tmp_path, monkeypatch):
    """Conductor -046 3-site Settings grant: relocate and pause/unpause view preserve Settings.docks."""
    _setup_attested_export_actor(tmp_path, monkeypatch)
    env = _setup_scratch(tmp_path, monkeypatch)
    docks = [{"core": "DKKEEP", "root_id": "11111111-2222-4333-8444-555555555555"}]
    E.save_settings(E.Settings(repository=env["e_path"], configured=True, docks=docks), env["settings_file"])
    mail_store = Store.open(tmp_path / "engine.sqlite3", create=True)
    from engine.state import schema as state_schema
    state_schema.ensure(mail_store)
    try:
        R.relocate(to_path=env["l_path"], apply=True, systemd=env["systemd"], store=mail_store)
        assert E.load_settings(env["settings_file"]).docks == docks
        R.set_view_paused(True, settings_file=env["settings_file"], status_file=env["status_file"], store=mail_store)
        assert E.load_settings(env["settings_file"]).docks == docks
        R.set_view_paused(False, settings_file=env["settings_file"], status_file=env["status_file"], store=mail_store)
        assert E.load_settings(env["settings_file"]).docks == docks
    finally:
        mail_store.close()


def test_s10_5_relocate_recognises_live_wait_mark_via_single_oc_export_git_reader(tmp_path):
    """Conductor -046 grant [ap:DJZSFC]: live waiter written by _acquire_wait_mark is recognised by relocate's reader."""
    import oc_export_git as G

    waiting_dir = tmp_path / "waiting"
    pid = os.getpid()
    start_s = G.proc_start_time(pid)
    assert start_s is not None

    mark = G._acquire_wait_mark(waiting_dir)
    try:
        assert "~" in mark.name
        assert R._read_verified_waiters([waiting_dir]) == {(pid, start_s)}
    finally:
        G._release_wait_mark(mark)

    # No compatibility branch for bootless legacy marks or wrong boot_id.
    legacy = waiting_dir / f"{pid}-{start_s}"
    legacy.write_text(f"{pid} {start_s}\n", encoding="ascii")
    wrong_boot = waiting_dir / f"{pid}-{start_s}~wrong-boot-id"
    wrong_boot.write_text(f"{pid} {start_s} wrong-boot-id\n", encoding="ascii")
    assert R._read_verified_waiters([waiting_dir]) == set()
