"""P4 rev 2.8 §11c Legs S10.3 + S10.4 acceptance tests (scoped Desk reads, open-cards.json, detached L5 ingest)."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
from types import SimpleNamespace

import pytest

from memory import desk_records as records, formats, l45_files, store
from memory.gitwriter import MemoryWriter
from oc_export_git import Repo
import oc_desk
import oc_usage_wake

NOW = 1796211000000  # 2026-12-02 11:30:00 UTC
WORDS = "No shadow. Just bring it live."
REF = "h:claude:cc-fake#abcdef12-3456¶0"


@pytest.fixture(autouse=True)
def no_real_conversation(monkeypatch):
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, programs: "FEED")


@pytest.fixture
def cfg(tmp_path):
    repo = Repo(tmp_path / "nexus")
    repo.init()
    return {
        "nexus_data": str(repo.path),
        "state_dir": str(tmp_path / "state"),
        "index_path": str(tmp_path / "index.sqlite3"),
        "fresh_days": 30,
        "workflowy": {"permission_page": "[ap:9CZAZP]", "working_parent": "[ap:U3KYEY]"},
        "seats": {
            "desk": {"model": "fake/desk", "effort": "xhigh", "context_target": 0.6},
            "proxy": {"model": "fake/proxy", "effort": "high", "context_target": 0.6},
        },
    }


@pytest.fixture
def db(tmp_path):
    index = store.open_index(tmp_path / "index.sqlite3")
    index.upsert_doc(
        {
            "key": REF.split("¶")[0],
            "level": 1,
            "kind": "turn",
            "author": "dan",
            "event_ts": NOW - 86400000,
            "session": "Manager-Session-351",
            "state": None,
            "meta": {},
            "content_sha": store.digest(WORDS),
        },
        [{"text": WORDS, "class": "said"}],
    )
    index.commit()
    yield index
    index.close()


@pytest.fixture
def draft():
    return {
        "item": "B0231.1",
        "outcome": "settled",
        "title": "Bring the Desk live",
        "question": "Shadow or live?",
        "waiting": {"what": "the Desk launch", "critical": True},
        "gate1": {
            "hard_to_reverse": False,
            "surprising_without_context": False,
            "real_tradeoff": False,
            "why": "A local reversible launch.",
        },
        "undoable": True,
        "ruling": "Bring it live.",
        "recommend": None,
        "notes": [
            {
                "n": 1,
                "basis": "quoted",
                "load_bearing": True,
                "q": "Did Dan choose?",
                "a": "Yes.",
                "ref": REF,
                "quote": WORDS,
            }
        ],
        "see_also": [],
        "grill": {"used": False, "rounds": 0},
    }


def _caller(category="terminal", run=None):
    return lambda: {"category": category, "run": run, "labels": {}, "identity": {"label": "test caller"}}


def _args(*words):
    return oc_desk.build_parser().parse_args(words)


def _ruling_md(rid: str, *, outcome: str = "settled", state: str = "active",
               at_iso: str = "2026-12-02T10:00:00Z", run: str = "DK-seed",
               program: str = "[ap:31RYU5]") -> bytes:
    ruling = {
        "id": rid,
        "level": 5,
        "outcome": outcome,
        "state": state,
        "title": f"{outcome} ruling {rid}",
        "question": f"Question for {rid}?",
        "ruling": f"Ruling body for {rid}.",
        "recommend": "Proceed." if outcome in records.CARDS else None,
        "waiting": {"what": "decision", "critical": False},
        "gate1": {
            "hard_to_reverse": False,
            "surprising_without_context": False,
            "real_tradeoff": False,
            "why": "Fixture.",
        },
        "undoable": True,
        "item": {"ref": "B1.1", "inbox_n": None, "program": program, "from": "test", "asked_at": at_iso},
        "bar": [1, 2],
        "bar_met": True,
        "rests_on": [],
        "notes": [],
        "see_also": [],
        "grill": {"used": False, "proxy_session": None, "rounds": 0, "mode": "auto"},
        "sent": {"state": "none", "at": at_iso, "to": None, "label": "Desk-001", "via": "desk-voice"},
        "fate": {"answered_by": None, "confirmed_by": None, "overruled_by": None, "wiped": None, "note": None},
        "written": {"by": "desk cc-fake", "desk": "Desk-001", "run": run, "at": at_iso},
    }
    return formats.render_ruling(ruling).encode("utf-8")


def _fast_import_rulings(repo_path: Path, count: int, *, include_open_cards_json: bool = True) -> dict:
    """Populate a scratch ext4 Git repository with ``count`` rulings across multiple day folders via git fast-import."""
    head = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    start_day = datetime(2026, 8, 1, tzinfo=timezone.utc)
    per_day = max(1, count // 100) if count >= 100 else 2
    open_cards: list[str] = []
    target_card_rid = None
    target_card_day = None
    target_settled_rid = None
    target_settled_day = None
    chunks = [
        b"commit refs/heads/main\n",
        b"committer nexus-data memory <nexus-data@localhost> 1796211000 +0000\n",
        b"data 25\nseed rulings via import\n\n",
        f"from {head}\n".encode("ascii"),
    ]
    day_seq: dict[str, int] = {}
    for i in range(count):
        day_dt = start_day + timedelta(days=i // per_day)
        day_str = day_dt.strftime("%Y%m%d")
        seq = day_seq.get(day_str, 0) + 1
        day_seq[day_str] = seq
        rid = f"DR-{day_str}-{seq:03d}"
        at_iso = day_dt.strftime("%Y-%m-%dT12:00:00Z")
        if i == count // 2:
            outcome, state = "to-dan", "active"
            target_card_rid, target_card_day = rid, day_dt.strftime("%Y/%m/%d")
            open_cards.append(rid)
        elif i == count - 1:
            outcome, state = "to-manager", "active"
            open_cards.append(rid)
        elif i == max(0, count // 2 - 1):
            outcome, state = "settled", "active"
            target_settled_rid, target_settled_day = rid, day_dt.strftime("%Y/%m/%d")
        elif i % 7 == 0:
            outcome, state = "to-dan", "answered"
        else:
            outcome, state = "settled", "active"
        rel = f"memory/rulings/{day_dt:%Y/%m/%d}/{rid}--31RYU5--fixture.md"
        body = _ruling_md(rid, outcome=outcome, state=state, at_iso=at_iso)
        chunks.append(f"M 100644 inline {rel}\ndata {len(body)}\n".encode("utf-8"))
        chunks.append(body)
        chunks.append(b"\n")
    if include_open_cards_json:
        oc_bytes = l45_files.render_open_cards(open_cards)
        chunks.append(f"M 100644 inline {l45_files.OPEN_CARDS_PATH}\ndata {len(oc_bytes)}\n".encode("utf-8"))
        chunks.append(oc_bytes)
        chunks.append(b"\n")
    chunks.append(b"done\n")
    subprocess.run(
        ["git", "-C", str(repo_path), "fast-import", "--quiet"],
        input=b"".join(chunks), check=True,
    )
    subprocess.run(["git", "-C", str(repo_path), "read-tree", "HEAD"], check=True)
    return {
        "open_cards": sorted(open_cards),
        "target_card_rid": target_card_rid,
        "target_card_day": target_card_day,
        "target_settled_rid": target_settled_rid,
        "target_settled_day": target_settled_day,
    }


def _launch_run(tmp_path, cfg):
    item = tmp_path / "item.md"
    item.write_text("Should the Desk land S10.3+S10.4?")

    def start(kind, directory, first, **kwargs):
        first("cc-fake")
        return {"execution_id": "cc-fake"}

    assert oc_desk.cmd_run(
        _args("run", "--item-file", str(item), "--program", "[ap:31RYU5]"),
        cfg, start_seat=start, caller_details=_caller(),
    ) == 0
    return oc_desk.read_run(cfg)


def _write_draft(directory, run, draft, *, outcome="settled"):
    shaped = deepcopy(draft)
    shaped.update(item=run["items"][0]["ref"], outcome=outcome)
    if outcome in records.CARDS:
        shaped["recommend"] = "Bring it live."
    path = directory / "drafts/1.yaml"
    path.write_text(formats._dump(shaped), encoding="utf-8")
    return path


# ------------------------------------------------------------------ S10.3 Acceptance 1: cmd_fate at 10 and 10,000 rulings


@pytest.mark.parametrize("total_rulings", [10, 10_000])
def test_s10_3_cmd_fate_lists_one_day_folder_and_reads_one_file_at_10_and_10000_rulings(
        cfg, total_rulings, capsys, monkeypatch):
    """P4 §11c S10.3 Acceptance: spy on Git runner proves cmd_fate lists 1 day folder and reads 1 file
    at BOTH 10 rulings and 10,000 rulings, while maintaining open-cards.json in the same commit."""
    seeded = _fast_import_rulings(Path(cfg["nexus_data"]), total_rulings, include_open_cards_json=True)
    rid = seeded["target_card_rid"]
    day_folder = f"memory/rulings/{seeded['target_card_day']}"

    # Spy on BOTH oc_desk.git (the read path) and Repo.git (the locked prepare/commit path).
    orig_desk_git = oc_desk.git
    orig_repo_git = Repo.git
    desk_calls: list[tuple[tuple, dict]] = []
    repo_calls: list[tuple] = []

    def spy_desk_git(nexus, *argv, **kw):
        desk_calls.append((argv, kw))
        return orig_desk_git(nexus, *argv, **kw)

    def spy_repo_git(self, *argv, **kw):
        repo_calls.append(argv)
        return orig_repo_git(self, *argv, **kw)

    monkeypatch.setattr(oc_desk, "git", spy_desk_git)
    monkeypatch.setattr(Repo, "git", spy_repo_git)

    assert oc_desk.cmd_fate(_args("close", rid, "--note", "Closed at scale."), cfg, caller_details=_caller()) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ruling"] == rid and out["state"] == "answered"

    # Read path: strictly 1 ls-tree on 1 day folder + 1 cat-file --batch of 1 blob (zero git show).
    assert [argv[0] for argv, _ in desk_calls] == ["ls-tree", "cat-file"]
    assert desk_calls[0][0] == ("ls-tree", "-r", "-z", "HEAD", "--", day_folder)
    assert desk_calls[1][0] == ("cat-file", "--batch")
    assert len(desk_calls[1][1]["input_bytes"].splitlines()) == 1

    # Write path: re-reads only the target ruling + open-cards.json at HEAD (never ls-tree or full scan).
    repo_ls = [a for a in repo_calls if a and a[0] == "ls-tree"]
    repo_shows = [a for a in repo_calls if a and a[0] == "show"]
    assert repo_ls == []
    assert len(repo_shows) == 2
    assert any(rid in a[1] for a in repo_shows)
    assert any(a[1] == f"HEAD:{l45_files.OPEN_CARDS_PATH}" for a in repo_shows)

    # Verify open-cards.json updated in the same commit and target card removed.
    monkeypatch.setattr(oc_desk, "git", orig_desk_git)
    monkeypatch.setattr(Repo, "git", orig_repo_git)
    changed = orig_desk_git(cfg["nexus_data"], "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()
    assert l45_files.OPEN_CARDS_PATH in changed and any(rid in p for p in changed)
    assert rid not in l45_files.read_open_cards(cfg["nexus_data"])
    assert l45_files.read_open_cards(cfg["nexus_data"]) == sorted(c for c in seeded["open_cards"] if c != rid)


# ------------------------------------------------------------------ S10.3 Acceptance 2: one cat-file --batch & since_day folders


def test_s10_3_read_rulings_every_selection_uses_one_cat_file_batch_and_since_day_lists_only_matching_folders(
        cfg, capsys, monkeypatch):
    """P4 §11c S10.3 Acceptance: any read_rulings selection starts 1 git cat-file --batch (zero git show);
    cmd_settled --since and cmd_history windows pass since_day and list only those day folders;
    deliberate all-time reads (cmd_cards without --open, cmd_history --since all) use 1 cat-file --batch."""
    mw = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    files = {}
    days = [
        ("20261120", "2026-11-20T12:00:00Z", "settled"),
        ("20261125", "2026-11-25T12:00:00Z", "decided"),
        ("20261201", "2026-12-01T10:00:00Z", "to-dan"),
        ("20261202", "2026-12-02T10:00:00Z", "settled"),
        ("20261202", "2026-12-02T11:00:00Z", "to-manager"),
    ]
    seq_by_day: dict[str, int] = {}
    paths = []
    rids = []
    for day, iso_at, outcome in days:
        seq = seq_by_day.get(day, 0) + 1
        seq_by_day[day] = seq
        rid = f"DR-{day}-{seq:03d}"
        rel = f"memory/rulings/{day[:4]}/{day[4:6]}/{day[6:8]}/{rid}--31RYU5--item.md"
        files[rel] = _ruling_md(rid, outcome=outcome, state="active", at_iso=iso_at)
        paths.append(rel)
        rids.append(rid)
    repo = Repo(Path(cfg["nexus_data"]))
    with repo.foreground():
        for rel, body in sorted(files.items()):
            repo.write(rel, body)
        repo.add(sorted(files))
        repo.commit("Seed multi-day rulings.")

    orig_git = oc_desk.git
    calls: list[tuple[tuple, dict]] = []

    def spy(nexus, *argv, **kw):
        calls.append((argv, kw))
        return orig_git(nexus, *argv, **kw)

    monkeypatch.setattr(oc_desk, "git", spy)
    monkeypatch.setattr(oc_desk.time, "time", lambda: NOW / 1000)

    def assert_one_batch():
        assert [a[0] for a, _ in calls].count("cat-file") == 1
        assert all(a[0] != "show" for a, _ in calls)

    # 1. Full read
    calls.clear()
    assert len(oc_desk.read_rulings(cfg)) == 5
    assert_one_batch()

    # 2. Single ruling_id
    calls.clear()
    one = oc_desk.read_rulings(cfg, ruling_id="DR-20261202-001")
    assert [r["id"] for _, r in one] == ["DR-20261202-001"]
    assert_one_batch()
    assert calls[0][0] == ("ls-tree", "-r", "-z", "HEAD", "--", "memory/rulings/2026/12/02")

    # 3. Multiple ruling_ids
    calls.clear()
    two = oc_desk.read_rulings(cfg, ruling_ids=["DR-20261201-001", "DR-20261202-002"])
    assert [r["id"] for _, r in two] == ["DR-20261201-001", "DR-20261202-002"]
    assert_one_batch()
    assert calls[0][0] == ("ls-tree", "-r", "-z", "HEAD", "--",
                           "memory/rulings/2026/12/01", "memory/rulings/2026/12/02")

    # 4. Explicit paths
    calls.clear()
    by_paths = oc_desk.read_rulings(cfg, paths=[paths[0], paths[3]])
    assert [r["id"] for _, r in by_paths] == [rids[0], rids[3]]
    assert_one_batch()

    # 5. cmd_settled --since 24h lists only matching day folders (>= 20261201)
    calls.clear()
    assert oc_desk.cmd_settled(_args("settled", "--since", "24h", "--json"), cfg) == 0
    settled = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in settled] == ["DR-20261202-001"]
    assert_one_batch()
    blob_ls = [a for a, _ in calls if a[0] == "ls-tree" and "-d" not in a]
    assert len(blob_ls) == 1
    assert "memory/rulings/2026/11/20" not in blob_ls[0]
    assert "memory/rulings/2026/11/25" not in blob_ls[0]
    assert "memory/rulings/2026/12/02" in blob_ls[0]

    # 6. cmd_history --since 24h lists only matching day folders
    calls.clear()
    assert oc_desk.cmd_history(_args("history", "--since", "24h", "--json"), cfg) == 0
    hist_24h = json.loads(capsys.readouterr().out)
    assert {r["id"] for r in hist_24h["rulings"]} == {"DR-20261202-001", "DR-20261202-002"}
    assert_one_batch()
    blob_ls = [a for a, _ in calls if a[0] == "ls-tree" and "-d" not in a]
    assert "memory/rulings/2026/11/20" not in blob_ls[0]

    # 7. Deliberate all-time reads: cmd_cards (without --open) and cmd_history --since all
    calls.clear()
    assert oc_desk.cmd_cards(_args("cards", "--json"), cfg) == 0
    all_cards = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in all_cards] == ["DR-20261201-001", "DR-20261202-002"]
    assert_one_batch()

    calls.clear()
    assert oc_desk.cmd_history(_args("history", "--since", "all", "--json"), cfg) == 0
    all_hist = json.loads(capsys.readouterr().out)
    assert all_hist["count"] == 5
    assert_one_batch()


# ------------------------------------------------------------------ S10.3: cmd_finish reads only its run's rulings by id/path


def test_s10_3_cmd_finish_reads_only_own_run_rulings_without_full_history_scan(cfg, capsys, monkeypatch):
    """cmd_finish reads only rulings recorded in its run.json (even when only ruling ids are present) and cards.json."""
    seeded = _fast_import_rulings(Path(cfg["nexus_data"]), 40, include_open_cards_json=True)
    # Commit two rulings belonging to DK-20261202-120000
    mw = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    run_id = "DK-20261202-120000"
    p_a = "memory/rulings/2026/12/02/DR-20261202-101--31RYU5--card-a.md"
    p_b = "memory/rulings/2026/12/02/DR-20261202-102--31RYU5--card-b.md"
    repo = Repo(Path(cfg["nexus_data"]))
    seed_files = {
        p_a: _ruling_md("DR-20261202-101", outcome="to-dan", state="active", run=run_id),
        p_b: _ruling_md("DR-20261202-102", outcome="to-dan", state="active", run=run_id),
    }
    with repo.foreground():
        for rel, body in sorted(seed_files.items()):
            repo.write(rel, body)
        repo.add(sorted(seed_files))
        repo.commit("Seed run rulings.")
    run_dir = oc_desk.run_dir(cfg, run_id)
    run_record = {
        "format": "desk-run/1",
        "run": run_id,
        "desk": "Desk-009",
        "session": "cc-fake",
        "state": "running",
        "batch": "B9",
        "offer": None,
        "items": [
            {"ref": "B9.1", "accepted": True, "outcome": "to-dan", "ruling": "DR-20261202-101",
             "path": p_a, "sent": "none", "sent_at": "2026-12-02T12:00:00Z", "receipt": ""},
            # Second item records ruling id without path: must still be read by id without scanning history!
            {"ref": "B9.2", "accepted": True, "outcome": "to-dan", "ruling": "DR-20261202-102",
             "sent": "none", "sent_at": "2026-12-02T12:00:00Z", "receipt": ""},
        ],
    }
    oc_desk.write_json(run_dir / "run.json", run_record)
    oc_desk.write_json(run_dir / "cards.json", ["DR-20261202-101", "DR-20261202-102"])

    orig_git = oc_desk.git
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(oc_desk, "git", lambda nexus, *argv, **kw: (calls.append((argv, kw)), orig_git(nexus, *argv, **kw))[1])

    notices = []
    assert oc_desk.cmd_finish(
        _args("finish", "--run", run_id), cfg,
        caller_details=_caller(), steer_fn=lambda argv: notices.append(argv) or (0, "delivered"),
    ) == 0
    assert len(notices) == 1
    notice_text = Path(notices[0][-1]).read_text(encoding="utf-8")
    assert "DR-20261202-101" in notice_text and "DR-20261202-102" in notice_text
    # Never listed the whole memory/rulings tree or any earlier seeded day folder.
    for argv, _ in calls:
        assert argv[0] != "show"
        if argv[0] == "ls-tree":
            assert "memory/rulings" not in argv  # never whole-root listing
            assert f"memory/rulings/{seeded['target_card_day']}" not in argv


# ------------------------------------------------------------------ S10.3 Acceptance 3: open-cards.json kept list


def test_s10_3_open_cards_kept_list_bootstrap_maintenance_and_cards_open_matches_full_read(
        tmp_path, cfg, db, draft, capsys, monkeypatch):
    """P4 §11c S10.3 Acceptance:
    - cmd_cards --open reads open-cards.json and its named rulings only (even with cache_dir configured),
      and equals a full read's open cards on a fixture;
    - cmd_rule (outcomes in CARDS) and cmd_fate maintain open-cards.json in the same commit;
    - bootstrap_open_cards backfills once from HEAD when absent;
    - update_open_cards_bytes is pure and idempotent for S10.2 gitwriter appliers;
    - l45_files.ingest_rulings ignores open-cards.json cleanly."""
    cfg = {**cfg, "cache_dir": str(tmp_path / "cache")}
    seeded = _fast_import_rulings(Path(cfg["nexus_data"]), 80, include_open_cards_json=False)
    assert l45_files.read_open_cards(cfg["nexus_data"]) is None

    # 1. Before open-cards.json exists, cmd_cards --open stays read-only and matches full read.
    head_before = Repo(Path(cfg["nexus_data"])).head()
    assert oc_desk.cmd_cards(_args("cards", "--open", "--json"), cfg) == 0
    fallback_cards = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in fallback_cards] == seeded["open_cards"]
    assert Repo(Path(cfg["nexus_data"])).head() == head_before

    # 2. One-time bootstrap commits open-cards.json; second call is a no-op without a commit.
    ids, sha1 = l45_files.bootstrap_open_cards(cfg)
    assert ids == seeded["open_cards"] and sha1 is not None
    ids2, sha2 = l45_files.bootstrap_open_cards(cfg)
    assert ids2 == seeded["open_cards"] and sha2 is None

    # 3. cmd_rule with outcome in CARDS adds the new card to open-cards.json in the same commit.
    directory, run = _launch_run(tmp_path, cfg)
    capsys.readouterr()
    file_card = _write_draft(directory, run, draft, outcome="to-dan")
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(file_card)),
        cfg, db=db, caller_details=_caller("desk", run["run"]),
        ingest=lambda c: {"started": "oc-desk-ingest-test"},
    ) == 0
    new_rid = json.loads(capsys.readouterr().out)["ruling"]
    changed_rule = oc_desk.git(cfg["nexus_data"], "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()
    assert l45_files.OPEN_CARDS_PATH in changed_rule and any(new_rid in p for p in changed_rule)
    expected_open_ids = sorted([*seeded["open_cards"], new_rid])
    assert l45_files.read_open_cards(cfg["nexus_data"]) == expected_open_ids

    # 4. cmd_rule with non-card outcome does NOT modify open-cards.json.
    dir2, run2 = _launch_run(tmp_path, cfg)
    file_settled = _write_draft(dir2, run2, draft, outcome="settled")
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run2["run"], "--file", str(file_settled)),
        cfg, db=db, caller_details=_caller("desk", run2["run"]),
        steer_fn=lambda argv: (0, "delivered"),
        ingest=lambda c: {"started": "oc-desk-ingest-test"},
    ) == 0
    capsys.readouterr()
    changed_settled = oc_desk.git(cfg["nexus_data"], "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()
    assert l45_files.OPEN_CARDS_PATH not in changed_settled

    # 5. Spy on oc_desk.git during cmd_cards --open: reads ONLY open-cards.json and its 3 named rulings!
    orig_git = oc_desk.git
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(oc_desk, "git", lambda nexus, *argv, **kw: (calls.append((argv, kw)), orig_git(nexus, *argv, **kw))[1])

    assert oc_desk.cmd_cards(_args("cards", "--open", "--json"), cfg) == 0
    via_open_cards = json.loads(capsys.readouterr().out)

    # Call 0: cat-file --batch for HEAD:memory/rulings/open-cards.json
    # Call 1: ls-tree -r -z HEAD -- <only open cards' day folders>
    # Call 2: cat-file --batch for ONLY those 3 named ruling blobs
    assert [argv[0] for argv, _ in calls] == ["cat-file", "ls-tree", "cat-file"]
    assert calls[0][1]["input_bytes"] == f"HEAD:{l45_files.OPEN_CARDS_PATH}\n".encode("utf-8")
    assert len(calls[2][1]["input_bytes"].splitlines()) == len(expected_open_ids)
    assert all(argv[0] != "rev-parse" for argv, _ in calls)  # bypassed desk-rulings.sqlite3 cache!

    # Compare exact equality against a full uncached read of the entire repository.
    monkeypatch.setattr(oc_desk, "git", orig_git)
    cfg_no_cache = {k: v for k, v in cfg.items() if k != "cache_dir"}
    full_open = [r for _, r in oc_desk.read_rulings(cfg_no_cache, outcomes=records.CARDS,
                                                    states=("active",), exclude_states=("wiped",))]
    assert via_open_cards == full_open

    # 6. Pure helper idempotency for S10.2 appliers.
    repo = Repo(Path(cfg["nexus_data"]))
    assert l45_files.update_open_cards_bytes(repo, ruling_id=new_rid, is_open_card=True) is None
    assert l45_files.bootstrap_open_cards_bytes(repo) is None

    # 7. Close every open card via cmd_fate -> open-cards.json becomes [] -> cmd_cards --open reads ONLY open-cards.json.
    for rid in expected_open_ids:
        assert oc_desk.cmd_fate(_args("close", rid, "--note", "Done."), cfg, caller_details=_caller()) == 0
        capsys.readouterr()
    assert l45_files.read_open_cards(cfg["nexus_data"]) == []
    calls.clear()
    monkeypatch.setattr(oc_desk, "git", lambda nexus, *argv, **kw: (calls.append((argv, kw)), orig_git(nexus, *argv, **kw))[1])
    assert oc_desk.cmd_cards(_args("cards", "--open", "--json"), cfg) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert [argv[0] for argv, _ in calls] == ["cat-file"]
    assert calls[0][1]["input_bytes"] == f"HEAD:{l45_files.OPEN_CARDS_PATH}\n".encode("utf-8")
    monkeypatch.setattr(oc_desk, "git", orig_git)

    # 8. L5 ingest ignores memory/rulings/open-cards.json cleanly.
    res = l45_files.ingest_rulings(SimpleNamespace(store=db, full=True, now_ms=NOW), cfg)
    assert res["files"] == 82  # 80 seeded + 2 ruled .md files; open-cards.json excluded


def test_s10_3_first_card_rule_bootstraps_absent_open_cards_preserving_preexisting_cards(
        tmp_path, cfg, db, draft, capsys):
    """When open-cards.json is absent at HEAD, the first card cmd_rule backfills preexisting active cards + adds itself."""
    seeded = _fast_import_rulings(Path(cfg["nexus_data"]), 12, include_open_cards_json=False)
    assert l45_files.read_open_cards(cfg["nexus_data"]) is None
    directory, run = _launch_run(tmp_path, cfg)
    capsys.readouterr()
    file_card = _write_draft(directory, run, draft, outcome="to-manager")
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(file_card)),
        cfg, db=db, caller_details=_caller("desk", run["run"]),
        steer_fn=lambda argv: (0, "delivered"),
        ingest=lambda c: {"started": "oc-desk-ingest-test"},
    ) == 0
    new_rid = json.loads(capsys.readouterr().out)["ruling"]
    assert l45_files.read_open_cards(cfg["nexus_data"]) == sorted([*seeded["open_cards"], new_rid])


# ------------------------------------------------------------------ S10.4 Acceptance: detached level-5 ingest (< 5 s)


def test_s10_4_cmd_rule_returns_under_5s_with_60s_sleeping_ingest_double(
        tmp_path, cfg, db, draft, capsys, monkeypatch):
    """P4 §11c S10.4 Acceptance: with a real ingest double sleeping 60 s, desk rule returns in < 5 s
    with level5_ingest.started, while the detached child runs mem ingest --levels 5 --no-embed."""
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "scripts").mkdir(parents=True)
    marker = tmp_path / "ingest_started.txt"
    fake_oc = fake_repo / "scripts" / "oc.sh"
    fake_oc.write_text(
        f"#!/usr/bin/env bash\n"
        f"printf '%s\\n%s\\n' \"$$\" \"$*\" > {str(marker)!r}\n"
        f"exec sleep 60\n",
        encoding="utf-8",
    )
    fake_oc.chmod(0o755)

    directory, run = _launch_run(tmp_path, cfg)
    capsys.readouterr()
    file_draft = _write_draft(directory, run, draft, outcome="settled")

    monkeypatch.setattr(oc_desk, "REPO", fake_repo)
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    launched: list[subprocess.Popen] = []

    def real_spawn(*a, **kw):
        proc = oc_usage_wake.spawn_detached(*a, **kw)
        if isinstance(proc, subprocess.Popen):
            launched.append(proc)
        return proc

    try:
        t0 = time.monotonic()
        rc = oc_desk.cmd_rule(
            _args("rule", "--run", run["run"], "--file", str(file_draft), "--json"),
            cfg, db=db, caller_details=_caller("desk", run["run"]),
            steer_fn=lambda argv: (0, "delivered"),
            spawn=real_spawn,
        )
        elapsed = time.monotonic() - t0
        assert rc == 0
        assert elapsed < 5.0, f"cmd_rule blocked for {elapsed:.2f}s (must be < 5 s)"

        emitted = json.loads(capsys.readouterr().out)
        unit = emitted["level5_ingest"]["started"]
        assert isinstance(unit, str) and unit.startswith("oc-desk-ingest-")
        saved_run = oc_desk.read_run(cfg, run["run"])[1]
        assert saved_run["level5_ingest"] == {"started": unit}

        # Confirm the detached child actually started with the exact level-5 args and is still sleeping 60 s.
        deadline = time.monotonic() + 3.0
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker.exists(), "detached ingest double did not start"
        lines = marker.read_text(encoding="utf-8").splitlines()
        assert lines[1] == "mem ingest --levels 5 --no-embed"
        assert len(launched) == 1 and launched[0].poll() is None
    finally:
        for proc in launched:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)


def test_s10_4_cmd_rule_uses_systemd_transient_unit_and_survives_spawn_failure(
        tmp_path, cfg, db, draft, capsys, monkeypatch):
    """Under systemd (INVOCATION_ID set), ingest_level5 uses unit prefix oc-desk-ingest- via systemd-run;
    a spawn failure never fails cmd_rule (memory ingest timer covers it)."""
    directory, run = _launch_run(tmp_path, cfg)
    capsys.readouterr()
    file_draft = _write_draft(directory, run, draft, outcome="settled")

    # 1. Systemd transient unit invocation through oc_usage_wake.spawn_detached.
    monkeypatch.setenv("INVOCATION_ID", "test-systemd-invocation")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/systemd-run" if name == "systemd-run" else None)
    orig_sub_run = subprocess.run
    systemd_calls = []

    def fake_run(cmd, *a, **kw):
        if cmd and cmd[0] == "systemd-run":
            systemd_calls.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0)
        return orig_sub_run(cmd, *a, **kw)

    monkeypatch.setattr(oc_usage_wake.subprocess, "run", fake_run)
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(file_draft), "--json"),
        cfg, db=db, caller_details=_caller("desk", run["run"]),
        steer_fn=lambda argv: (0, "delivered"),
        spawn=oc_usage_wake.spawn_detached,
    ) == 0
    emitted = json.loads(capsys.readouterr().out)
    unit = emitted["level5_ingest"]["started"]
    assert unit.startswith("oc-desk-ingest-")
    assert len(systemd_calls) == 1
    cmd = systemd_calls[0][0]
    assert cmd[:4] == ["systemd-run", "--user", "--collect", "--quiet"]
    assert f"--unit={unit}" in cmd
    sep = cmd.index("--")
    assert cmd[sep + 1:] == ["bash", str(oc_desk.REPO / "scripts/oc.sh"), "mem", "ingest", "--levels", "5", "--no-embed"]

    # 2. Spawn failure does not fail cmd_rule; records error cleanly so memory ingest timer covers it.
    dir2, run2 = _launch_run(tmp_path, cfg)
    capsys.readouterr()
    file2 = _write_draft(dir2, run2, draft, outcome="settled")

    def boom(*a, **kw):
        raise OSError("transient unit launch failed")

    assert oc_desk.cmd_rule(
        _args("rule", "--run", run2["run"], "--file", str(file2), "--json"),
        cfg, db=db, caller_details=_caller("desk", run2["run"]),
        steer_fn=lambda argv: (0, "delivered"),
        spawn=boom,
    ) == 0
    emitted2 = json.loads(capsys.readouterr().out)
    assert emitted2["level5_ingest"]["started"] is None
    assert "transient unit launch failed" in emitted2["level5_ingest"]["error"]
    assert oc_desk.read_run(cfg, run2["run"])[1]["level5_ingest"] == emitted2["level5_ingest"]
