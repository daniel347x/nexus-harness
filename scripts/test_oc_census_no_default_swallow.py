"""Unit 9 9a-1 tests for oc_census.py & config/census.json: zero default swallows, zero globs, zero latches."""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import types

import pytest

import oc_census as census
from engine import identity
from engine.room import Room
from engine.store import Store


ROOT = Path(__file__).resolve().parent.parent
NOW = 1_800_000_000.0
DAY = 86400


def _make_attested_actor_env(tmp_path: Path, monkeypatch, *, actor_id: str, unit: str, acts: list[str]):
    """Build tmp_path cgroup/ns/ownership fixtures so Mail.send attests a Unit 9 actor without editing repo TOML."""
    cfg = tmp_path / "field_ownership.toml"
    acts_toml = ", ".join(f'"{a}"' for a in acts)
    cfg.write_text(
        "extension_fillers = []\n"
        "message_key_families = []\n\n"
        "[[non_session_actors]]\n"
        f'id = "{actor_id}"\n'
        'kind = "job"\n'
        f'unit = "{unit}"\n'
        f"acts = [{acts_toml}]\n",
        encoding="utf-8",
    )
    cg = tmp_path / "cgroup"
    cg.write_text(f"0::/system.slice/{unit}\n", encoding="utf-8")
    ns = tmp_path / "ns_cgroup"
    os.symlink(identity.INIT_CGROUP_NS, ns)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    try:
        import engine.msg.store  # noqa: F401
    except ImportError as exc:
        if "meta" not in str(exc):
            raise
        # Pre-existing 4b seam on base 51fe65433: engine/msg/__init__.py eagerly imports worker.py -> deleted engine.meta.
        worker_stub = types.ModuleType("engine.msg.worker")
        worker_stub.MailWorker = None
        cutover_stub = types.ModuleType("engine.msg.cutover")
        for attr in ("CensusReport", "MailCutoverSummary", "cutover_status", "import_and_flip", "run_cutover_census"):
            setattr(cutover_stub, attr, None)
        monkeypatch.setitem(sys.modules, "engine.msg.worker", worker_stub)
        monkeypatch.setitem(sys.modules, "engine.msg.cutover", cutover_stub)


def test_loader_failure_records_source_error_never_default(tmp_path, monkeypatch, capsys):
    line = {
        "id": "log:journal",
        "kind": "status",
        "source": {"type": "journal_usage"},
        "way": "archive",
        "line": None,
        "judged_from": "now",
        "owner": "[ap:2250HK]",
        "basis": "fixture",
    }
    config = {"revision": "test", "roots": [], "lines": [line]}

    def boom():
        raise RuntimeError("journalctl broke")

    monkeypatch.setattr(census, "_journal_usage", boom)
    measured = census.measure(config, home=tmp_path, now=NOW, sources=None)
    assert "journal_usage" in measured["source_errors"]
    assert "journalctl broke" in measured["source_errors"]["journal_usage"]
    [reading] = measured["lines"]
    assert reading["value"] is None
    assert "journalctl broke" in reading["source_error"]

    monkeypatch.setattr(census, "load_table", lambda: config)
    monkeypatch.setattr(census, "report_dir", lambda: tmp_path / "reports")
    monkeypatch.setattr(census, "idle_io", lambda: "idle")
    rc = census.main(["--report-only", "--json"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert "journal_usage" in out["source_errors"]


def test_state_dir_declared_no_users_glob(tmp_path):
    raw_census = (ROOT / "config/census.json").read_text(encoding="utf-8")
    raw_script = (ROOT / "scripts/oc_census.py").read_text(encoding="utf-8")
    raw_ptrs = (ROOT / "config/workflowy_pointers.toml").read_text(encoding="utf-8")
    assert "/mnt/c/Users/*" not in raw_census
    assert "/mnt/c/Users/*" not in raw_script
    assert "/mnt/c/Users/*" not in raw_ptrs

    cfg = census.load_table()
    daemon_line = next(r for r in cfg["lines"] if r["id"] == "store:workflowy-daemon")
    assert "paths" not in daemon_line
    assert daemon_line["source"] == {
        "type": "workflowy_daemon_dir",
        "pointers": "config/workflowy_pointers.toml",
        "section": "nexus",
        "key": "state_dir",
    }
    resolved = census._workflowy_daemon_dir(daemon_line["source"])
    assert resolved.is_absolute() and "*" not in str(resolved)

    # Missing, malformed, globbed, relative, or empty state_dir all fail with named source_error.
    missing_toml = tmp_path / "missing.toml"
    with pytest.raises(census.SourceError, match="pointers_unreadable"):
        census._workflowy_daemon_dir(daemon_line["source"], pointers_path=missing_toml)

    bad_cases = [
        ("not = [toml", "pointers_unreadable"),
        ("[standing_agents]\n", "workflowy_daemon_dir_unconfigured"),
        ('[nexus]\nstate_dir = ""\n', "workflowy_daemon_dir_unconfigured"),
        ('[nexus]\nstate_dir = "relative/path"\n', "workflowy_daemon_dir_unconfigured"),
        ('[nexus]\nstate_dir = "/mnt/c/Users/*/AppData/Local/workflowy-mcp"\n', "workflowy_daemon_dir_unconfigured"),
    ]
    for content, expected_err in bad_cases:
        ptrs = tmp_path / "pointers.toml"
        ptrs.write_text(content, encoding="utf-8")
        with pytest.raises(census.SourceError, match=expected_err):
            census._workflowy_daemon_dir(daemon_line["source"], pointers_path=ptrs)
        measured = census.measure(
            {**cfg, "roots": [], "lines": [daemon_line]},
            home=tmp_path,
            now=NOW,
            sources={},
            pointers_path=ptrs,
        )
        assert expected_err in measured["source_errors"]["store:workflowy-daemon"]
        assert expected_err in measured["lines"][0]["source_error"]

    # Valid declared folder works in weekly_outside without any globbing.
    wf_dir = tmp_path / "wf-daemon"
    wf_dir.mkdir()
    (wf_dir / "cache.json").write_bytes(b"x" * 8192)
    good_ptrs = tmp_path / "good_pointers.toml"
    good_ptrs.write_text(f'[nexus]\nstate_dir = "{wf_dir}"\n', encoding="utf-8")
    weekly = census.weekly_outside(
        {**cfg, "roots": [], "lines": [daemon_line]},
        home=tmp_path,
        now=NOW,
        pointers_path=good_ptrs,
    )
    assert weekly["store:workflowy-daemon"]["value"] > 0
    assert weekly["store:workflowy-daemon"]["paths"] == [str(wf_dir)]


def test_no_activation_latch_inferred(tmp_path):
    cfg = census.load_table()
    by_id = {r["id"]: r for r in cfg["lines"]}
    for lid in ("store:neon", "store:neon-index", "loop", "store:opencode-side", "store:runtime-source", "runtime:prune"):
        assert by_id[lid]["judged_from"] == "now", f"{lid} must not retain an activation latch"

    selected = {**cfg, "roots": [], "lines": [by_id["store:opencode-side"], by_id["store:neon"], by_id["loop"]]}
    data = census.measure(selected, home=tmp_path, now=NOW, sources={"vitals": []})
    assert not ({"H1", "H2", "N1", "S3", "S11"} & set(data["activations"]))
    report = census.judge(selected, data, now=NOW)
    assert all(r["judgment"] != "pending activation" for r in report["lines"])


@pytest.mark.parametrize(
    "payload",
    ["{not json", "[]", "{}", '{"repository": ""}', '{"repository": 123}', '{"repository": "relative/repo"}'],
)
def test_export_settings_error_named(tmp_path, payload):
    cfg_dir = tmp_path / ".config/opencode-companion"
    cfg_dir.mkdir(parents=True)
    export_json = cfg_dir / "export.json"
    export_json.write_text(payload, encoding="utf-8")

    cfg = census.load_table()
    nexus_line = next(r for r in cfg["lines"] if r["id"] == "store:nexus-data")
    with pytest.raises(census.SourceError, match="export_settings_unreadable"):
        census._nexus_repo_path(nexus_line["source"], tmp_path)

    prev = {"weekly": {"store:nexus-data": {"value": 999, "measured_at": census.stamp(NOW - DAY)}}}
    measured = census.measure(
        {**cfg, "roots": [], "lines": [nexus_line]},
        home=tmp_path,
        now=NOW,
        sources={},
        previous=prev,
    )
    assert "export_settings_unreadable" in measured["source_errors"]["store:nexus-data"]
    reading = measured["lines"][0]
    assert reading["value"] is None
    assert "export_settings_unreadable" in reading["source_error"]
    assert reading.get("measured_mode") != "weekly"


def test_corrupt_report_named_not_unmeasured(tmp_path, monkeypatch, capsys):
    # Absent report -> "Stores: not measured yet"
    absent = census.status(tmp_path, now=NOW)
    assert absent["line"] == "Stores: not measured yet"
    assert "error" not in absent

    # Corrupt newest report -> visible error, never coerced to "not measured yet".
    bad = tmp_path / "2026-12-15.json"
    bad.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(census.SourceError, match="census report unreadable"):
        census._latest(tmp_path)
    st = census.status(tmp_path, now=NOW)
    assert st["line"].startswith(f"census report unreadable: {bad}:")
    assert "not measured yet" not in st["line"]
    assert st["error"] == st["line"]

    monkeypatch.setattr(census, "report_dir", lambda: tmp_path)
    rc = census.main(["--status"])
    assert rc == 1
    assert "census report unreadable" in capsys.readouterr().out

    # Missing 'at' field -> also unreadable, never coerced.
    bad.write_text(json.dumps({"lines": [], "items": []}), encoding="utf-8")
    st2 = census.status(tmp_path, now=NOW)
    assert st2["line"].startswith(f"census report unreadable: {bad}:")


def test_no_backward_worktree_inference(tmp_path):
    cfg = census.load_table()
    prune_line = next(r for r in cfg["lines"] if r["id"] == "runtime:prune")
    assert "path" not in prune_line["source"]
    assert "activation" not in prune_line["source"]

    # Even if retired runtime-prune/status.json exists on disk, census does not read it.
    stale_file = tmp_path / ".local/state/opencode-companion/runtime-prune/status.json"
    stale_file.parent.mkdir(parents=True)
    stale_file.write_text(json.dumps({"at": census.stamp(NOW), "ok": True, "worktrees_unknown": 5}), encoding="utf-8")

    selected = {**cfg, "roots": [], "lines": [prune_line]}
    data_none = census.measure(selected, home=tmp_path, now=NOW, sources={})
    assert data_none["lines"][0]["value"] is None
    assert data_none["lines"][0]["worktrees_unknown_since"] == "not recorded"
    assert data_none["lines"][0]["missing"] == "not recorded"

    # A supplied record without worktrees_unknown_since never inherits from previous or history.
    rec_no_since = {"at": census.stamp(NOW), "ok": True, "worktrees_unknown": 3}
    old_report = {
        "at": census.stamp(NOW - 10 * DAY),
        "lines": [{
            **prune_line,
            "value": NOW - 10 * DAY,
            "record": {"at": census.stamp(NOW - 10 * DAY), "ok": True, "worktrees_unknown": 3},
            "worktrees_unknown_since": census.stamp(NOW - 10 * DAY),
        }],
    }
    data_rec = census.measure(selected, home=tmp_path, now=NOW, sources={"runtime_prune": rec_no_since}, previous=old_report)
    assert data_rec["lines"][0]["worktrees_unknown_since"] == "not recorded"
    judged = census.judge(selected, data_rec, previous=old_report, history=[old_report], now=NOW)
    assert judged["lines"][0]["worktrees_unknown_since"] == "not recorded"
    assert judged["items"] == []

    # Explicit worktrees_unknown_since >= 7d in the record itself raises over_line.
    rec_with_since = {
        "at": census.stamp(NOW),
        "ok": True,
        "worktrees_unknown": 2,
        "worktrees_unknown_since": census.stamp(NOW - 8 * DAY),
    }
    data_explicit = census.measure(selected, home=tmp_path, now=NOW, sources={"runtime_prune": rec_with_since})
    judged_explicit = census.judge(selected, data_explicit, now=NOW)
    assert {(i["key"][0], i["reason"]) for i in judged_explicit["items"]} == {("runtime:prune", "over_line")}


def test_no_retired_store_line():
    cfg = census.load_table()
    ids = {r["id"]: r for r in cfg["lines"]}
    retired = {
        "store:host",
        "store:host-wal",
        "store:host:neon",
        "store:rows",
        "store:rows-wal",
        "memory:past-grace",
        "store:bookkeeping",
        "bookkeeping:cut",
        "store:telemetry-cache",
    }
    assert not (retired & set(ids))
    assert ids["store:tap"]["paths"] == ["~/.local/state/opencode-payload-proxy/openai-usage*.jsonl"]
    assert "holds_path" not in ids["workflowy:held"]["source"]
    assert ids["workflowy:held"]["source"]["daily_path"] == "~/.local/state/opencode-companion/archive/daily"
    assert "store:first-inputs" in ids


def test_zero_arg_tables_measures_all_surviving_backup_grouped_sqlite_lines(tmp_path, monkeypatch, capsys):
    cfg = census.load_table()
    expected_ids = [r["id"] for r in cfg["lines"] if r.get("kind") == "sqlite" and r.get("backup_group")]
    assert expected_ids == [
        "store:opencode",
        "store:usage",
        "store:memory-index",
        "store:memory-claims",
        "store:engine",
        "store:history",
    ]
    seen = []

    def fake_tables(line, **_kwargs):
        seen.append((line["id"], line["backup_group"]))
        return {
            "id": line["id"],
            "backup": f"/backup/{line['backup_group']}.sqlite3.gz",
            "backup_group": line["backup_group"],
            "at": census.stamp(NOW),
            "tables": [{"name": "t", "bytes": 4096, "index_bytes": 0, "total_bytes": 4096}],
            "objects": [],
        }

    monkeypatch.setattr(census, "load_table", lambda: cfg)
    monkeypatch.setattr(census, "report_dir", lambda: tmp_path / "reports")
    monkeypatch.setattr(census, "idle_io", lambda: "idle")
    monkeypatch.setattr(census, "tables", fake_tables)
    assert census.main(["--tables", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in payload["lines"]] == expected_ids
    assert payload["errors"] == {}
    assert [lid for lid, _ in seen] == expected_ids

    # Failure on any one line exits non-zero loudly.
    def fail_one(line, **_kwargs):
        if line["id"] == "store:engine":
            raise ValueError("no good group N backup copy is available")
        return fake_tables(line)

    monkeypatch.setattr(census, "tables", fail_one)
    assert census.main(["--tables", "--json"]) == 1
    out_err = capsys.readouterr()
    assert "store:engine" in out_err.err


def test_publish_items_sends_attested_mail_notice_and_fails_loudly(tmp_path, monkeypatch):
    _make_attested_actor_env(
        tmp_path,
        monkeypatch,
        actor_id="job:oc-census",
        unit="oc-census.service",
        acts=["own_failure", "notice"],
    )
    from engine.state import schema as state_schema

    store = Store.open(tmp_path / "engine.sqlite3")
    state_schema.ensure(store)
    try:
        line = {
            "id": "store:fixture",
            "kind": "tree",
            "paths": ["~/fixture"],
            "way": "windowed",
            "line": 100,
            "judged_from": "now",
            "owner": "[ap:2250HK]",
            "basis": "fixture",
        }
        cfg = {"revision": 1, "roots": [], "lines": [line]}
        first = census.judge(cfg, {"lines": [{**line, "value": 150}], "activations": {}}, now=NOW)
        census.publish_items(first, store=store)
        assert first["intake"]["mode"] == "mail"
        assert first["intake"]["published_keys"] == [["store:fixture", 1, "over_line"]]

        msgs = Room.over(store).messages(to="role:inbox", sender="job:oc-census", kind="notice", state="waiting")
        assert msgs["ok"] is True and len(msgs["items"]) == 1
        assert msgs["items"][0]["key"].startswith("census:raise:store:fixture:1:over_line:")

        # Same item still open -> no duplicate notice.
        second = census.judge(cfg, {"lines": [{**line, "value": 160}], "activations": {}}, previous=first, now=NOW + 60)
        census.publish_items(second, previous=first, store=store)
        msgs2 = Room.over(store).messages(to="role:inbox", sender="job:oc-census", kind="notice", state="waiting")
        assert len(msgs2["items"]) == 1

        # Cleared item -> sends clear notice.
        cleared = census.judge(cfg, {"lines": [{**line, "value": 50}], "activations": {}}, previous=second, now=NOW + 120)
        census.publish_items(cleared, previous=second, store=store)
        assert cleared["intake"]["published_keys"] == []
        msgs3 = Room.over(store).messages(to="role:inbox", sender="job:oc-census", kind="notice", state="waiting")
        assert len(msgs3["items"]) == 2
        assert msgs3["items"][1]["key"].startswith("census:clear:store:fixture:1:over_line:")

        # Mail error propagates loudly (never swallowed).
        def fail_mail(**_kwargs):
            raise RuntimeError("mail send refused")

        third = census.judge(cfg, {"lines": [{**line, "value": 150}], "activations": {}}, previous=cleared, now=NOW + 180)
        with pytest.raises(RuntimeError, match="mail send refused"):
            census.publish_items(third, previous=cleared, send_notice=fail_mail)
    finally:
        store.close()
