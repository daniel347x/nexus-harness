"""P4 rev 2.8 §11c Leg S10.2 acceptance tests + pin test (durable requests, foreground turn, confirm_offer, delivery).

All tests run exclusively against isolated ext4 scratch repositories in pytest ``tmp_path``;
never touch live nexus-data, live memory state, or live Desk runs.
"""
from __future__ import annotations

import ast
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine.door import Native
from engine.seats import Seats, batch, queue
from engine.store import Store, StoreError
from memory import desk_records as records, formats, gitwriter, l45_files, store, units
from memory.gitwriter import MemoryWriter, Queued
import oc_desk
import oc_export
from oc_export_git import Busy, Repo
import oc_html

NOW_MS = 1796211000000
WORDS = "No shadow. Just bring it live."
REF = "h:claude:cc-fake#abcdef12-3456¶0"


@pytest.fixture(autouse=True)
def no_real_conversation(monkeypatch):
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, programs: "FEED")


@pytest.fixture
def env(tmp_path):
    repo = Repo(tmp_path / "nexus")
    repo.init()
    db = store.open_index(tmp_path / "index.sqlite3")
    db.upsert_doc(
        {
            "key": REF.split("¶")[0],
            "level": 1,
            "kind": "turn",
            "author": "dan",
            "event_ts": NOW_MS - 86400000,
            "session": "Manager-Session-351",
            "state": None,
            "meta": {},
            "content_sha": store.digest(WORDS),
        },
        [{"text": WORDS, "class": "said"}],
    )
    db.commit()
    cfg = {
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
    yield SimpleNamespace(repo=repo, db=db, cfg=cfg, root=tmp_path, state=tmp_path / "state")
    db.close()


def _caller(category="terminal", run=None):
    return lambda: {"category": category, "run": run, "labels": {}, "identity": {"label": "test caller"}}


def _args(*words):
    return oc_desk.build_parser().parse_args(list(words))


def _draft(item_ref="B1.1", *, outcome="settled", title="Bring the Desk live"):
    d = {
        "item": item_ref,
        "outcome": outcome,
        "title": title,
        "question": "Shadow or live?",
        "waiting": {"what": "the Desk launch", "critical": True},
        "gate1": {
            "hard_to_reverse": False,
            "surprising_without_context": False,
            "real_tradeoff": False,
            "why": "Local reversible launch.",
        },
        "undoable": True,
        "ruling": "Bring it live.",
        "recommend": "Bring it live." if outcome in records.CARDS else None,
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
    return d


def _launch_run(env, *, item_count=1, offer=None):
    items = [
        {"ref": f"B1.{i}", "text": f"Question {i}?", "program": "[ap:31RYU5]",
         "sender": "Conductor -001", "at": "2026-12-07T10:00:00Z"}
        for i in range(1, item_count + 1)
    ]
    batch_file = env.root / f"batch-{time.time_ns()}.json"
    batch_file.write_text(json.dumps({
        "format": "desk-batch/1", "batch": "B0001", "source": "hand",
        "made_at": "2026-12-07T10:00:00Z", "items": items,
    }), encoding="utf-8")

    def start(kind, directory, first, **kwargs):
        first("cc-fake")
        return {"execution_id": "cc-fake"}

    assert oc_desk.cmd_run(
        _args("run", "--batch-file", str(batch_file)),
        env.cfg, start_seat=start, caller_details=_caller(),
    ) == 0
    rdir, run = oc_desk.read_run(env.cfg)
    if offer is not None:
        oc_desk.update_run(rdir, lambda cur: cur.__setitem__("offer", {**offer, "run": run["run"]}))
        _, run = oc_desk.read_run(env.cfg, run["run"])
    return rdir, run


def _write_draft(rdir, draft, name="1.yaml"):
    path = rdir / "drafts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(formats._dump(draft), encoding="utf-8")
    return path


# ------------------------------------------------------------------ 1. Pin test


def test_s10_2_pin_repo_lock_and_no_memory_writer_commit_prepare():
    """P4 §11c pin test: Repo.lock is taken ONLY inside Repo.foreground()/Repo.bulk(),
    MemoryWriter.commit and MemoryWriter._lock are deleted, and no production caller calls
    MemoryWriter.commit, passes prepare to MemoryWriter, or calls oc_export.acquire."""
    assert not hasattr(MemoryWriter, "commit"), "MemoryWriter.commit must be deleted"
    assert not hasattr(MemoryWriter, "_lock"), "MemoryWriter._lock must be deleted"
    assert not hasattr(gitwriter, "recover"), "gitwriter.recover must be deleted (P4 S10.5)"
    assert not hasattr(oc_export, "acquire"), "oc_export.acquire must be deleted"

    scripts_dir = Path(__file__).resolve().parent
    checked = 0
    for py_file in sorted(scripts_dir.rglob("*.py")):
        rel = py_file.relative_to(scripts_dir).as_posix()
        if "/test_" in f"/{rel}" or rel.startswith("test_") or rel.startswith("claude_headless/"):
            continue
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
        checked += 1

        # Verify no production call to oc_export.acquire / MemoryWriter(...).commit
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "acquire" and isinstance(node.func.value, ast.Name) and node.func.value.id == "oc_export":
                    pytest.fail(f"forbidden oc_export.acquire call in {rel}:{node.lineno}")
                if node.func.attr == "commit":
                    val = node.func.value
                    if isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id == "MemoryWriter":
                        pytest.fail(f"forbidden MemoryWriter().commit call in {rel}:{node.lineno}")
                    if isinstance(val, ast.Name) and val.id in ("mw", "writer", "memory_writer"):
                        pytest.fail(f"forbidden {val.id}.commit call in {rel}:{node.lineno}")
                    if isinstance(val, ast.Attribute) and val.attr == "writer":
                        pytest.fail(f"forbidden .writer.commit call in {rel}:{node.lineno}")

        # Verify Repo.lock is called ONLY inside Repo.foreground and Repo.bulk in oc_export_git.py.
        if rel == "oc_export_git.py":
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name == "Repo":
                    for item in node.body:
                        if isinstance(item, ast.FunctionDef):
                            for sub in ast.walk(item):
                                if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                                        and sub.func.attr == "lock"
                                        and isinstance(sub.func.value, ast.Name) and sub.func.value.id == "self"):
                                    assert item.name in ("foreground", "bulk"), (
                                        f"Repo.lock called outside foreground/bulk in Repo.{item.name}:{sub.lineno}"
                                    )
        else:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "lock":
                    val = node.func.value
                    # Allow cache.lock() in oc_view_run.py / non-Repo lock helpers; forbid repo.lock / Repo(...).lock.
                    is_repo_call = (
                        (isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id == "Repo")
                        or (isinstance(val, ast.Name) and "repo" in val.id.lower())
                        or (isinstance(val, ast.Attribute) and "repo" in val.attr.lower())
                    )
                    if is_repo_call:
                        pytest.fail(f"forbidden Repo.lock call in {rel}:{node.lineno}")
    assert checked >= 10


# ------------------------------------------------------------------ 2. SIGKILL crash points & ancestry clock skew


def test_s10_2_sigkill_while_waiting_leaves_request_committed_once_by_next_export(env):
    """A writer killed with SIGKILL while waiting on writer.lock leaves its durable request in requests/active/;
    the next export drain commits it strictly once."""
    rdir, run = _launch_run(env)
    draft_path = _write_draft(rdir, _draft(outcome="to-dan"))
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(draft_path)),
        env.cfg, db=env.db, caller_details=_caller(),
        ingest=lambda c: {"started": "oc-desk-ingest-test"},
    ) == 0
    rid = oc_desk.read_rulings(env.cfg)[0][1]["id"]
    head_before = env.repo.head()

    # Hold writer.lock in parent while a real subprocess submits a fate request and blocks on writer.lock.
    scripts_dir = Path(__file__).resolve().parent
    child_code = f"""
import sys
sys.path.insert(0, {str(scripts_dir)!r})
import oc_desk
cfg = {env.cfg!r}
args = oc_desk.build_parser().parse_args(["close", {rid!r}, "--note", "Closed before SIGKILL."])
oc_desk.cmd_fate(args, cfg, caller_details=lambda: {{"category": "terminal", "run": None, "labels": {{}}, "identity": {{"label": "sub"}}}})
"""
    with env.repo.foreground():
        proc = subprocess.Popen([sys.executable, "-c", child_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if gitwriter.has_pending_requests(env.state):
                    break
                time.sleep(0.05)
            assert gitwriter.has_pending_requests(env.state), "child did not persist request before waiting"
            # Wait briefly so child is genuinely waiting on writer.lock with its waiting mark.
            time.sleep(0.15)
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                os.kill(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)

    assert env.repo.head() == head_before
    # Next export drain commits the surviving request strictly once (and cleans dead waiting mark).
    exporter = oc_export.Exporter(env.repo, None, oc_export.Settings(repository=env.repo.path),
                                  memory_state_dir=env.state)
    drained = exporter.drain_pending()
    assert len(drained) == 1 and drained[0]["state"] == "done"
    assert env.repo.head() != head_before
    ruling = oc_desk.read_rulings(env.cfg, ruling_id=rid)[0][1]
    assert ruling["state"] == "answered" and ruling["fate"]["note"] == "Closed before SIGKILL."
    assert not gitwriter.has_pending_requests(env.state)
    # Second drain is a complete no-op (strictly once).
    head_after = env.repo.head()
    assert exporter.drain_pending() == []
    assert env.repo.head() == head_after


def test_s10_2_sigkill_after_submit_before_run_json_retry_mints_no_second_dr_id(env, capsys):
    """SIGKILL right after single atomic rename of requests/active/<seq>-<id>.json and before run.json is written:
    retrying cmd_rule for the same (run, item) adopts the existing request under requests.lock with no second DR id."""
    rdir, run = _launch_run(env)
    draft_path = _write_draft(rdir, _draft(outcome="settled"))

    # Simulate crash immediately after submit() by submitting directly without projecting run.json.
    sent_calls = []

    class CrashAfterSubmit(MemoryWriter):
        def complete(self, request_id, wait_s=900.0, *, engine_store=None):
            raise RuntimeError("simulated SIGKILL before run.json")

    orig_project = gitwriter.project_rule_requested
    # Actually crash BEFORE project_rule_requested runs!
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gitwriter, "project_rule_requested", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("crash pre-run.json")))
        with pytest.raises(RuntimeError, match="crash pre-run.json"):
            oc_desk.cmd_rule(
                _args("rule", "--run", run["run"], "--file", str(draft_path)),
                env.cfg, db=env.db, caller_details=_caller("desk", run["run"]),
                steer_fn=lambda argv: sent_calls.append(argv) or (0, "delivered"),
                ingest=lambda c: {"started": "oc-desk-ingest-1"},
            )
    assert sent_calls == []
    # run.json has NOT been projected yet, while active/ holds the 1 request.
    run_after_crash = oc_desk.read_run(env.cfg, run["run"])[1]
    assert run_after_crash["items"][0]["ruling"] is None
    active = gitwriter.list_requests(env.state)["active"]
    assert len(active) == 1
    first_rid = active[0]["ruling"]
    counters_before = oc_desk.read_json(env.state / "counters.json")

    # Retry cmd_rule for the exact same (run, item): must mint NO second DR id, commit once, deliver once.
    capsys.readouterr()
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(draft_path)),
        env.cfg, db=env.db, caller_details=_caller("desk", run["run"]),
        steer_fn=lambda argv: sent_calls.append(argv) or (0, "delivered"),
        ingest=lambda c: {"started": "oc-desk-ingest-2"},
    ) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ruling"] == first_rid
    assert oc_desk.read_json(env.state / "counters.json") == counters_before
    assert len(sent_calls) == 1
    assert len(oc_desk.read_rulings(env.cfg)) == 1
    assert oc_desk.read_run(env.cfg, run["run"])[1]["items"][0]["ruling"] == first_rid

    # Third retry after terminal move to requests/done/: reads run.json, mints no DR id, sends nothing!
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(draft_path)),
        env.cfg, db=env.db, caller_details=_caller("desk", run["run"]),
        steer_fn=lambda argv: sent_calls.append(argv) or (0, "delivered"),
        ingest=lambda c: {"started": "oc-desk-ingest-3"},
    ) == 0
    assert len(sent_calls) == 1
    assert oc_desk.read_json(env.state / "counters.json") == counters_before


def test_s10_2_after_commit_crash_ancestry_ignores_clock_skew_and_preserves_order(env):
    """After commit before request update (even with clock set back 1 hour), Request trailer is found by ancestry
    in base..HEAD and never re-applies; two requests in 1 ms apply in seq order and #1 marks done before #2 applies."""
    rdir, run = _launch_run(env)
    draft_path = _write_draft(rdir, _draft(outcome="to-dan"))
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(draft_path)),
        env.cfg, db=env.db, caller_details=_caller(),
        ingest=lambda c: {"started": "oc-desk-ingest-1"},
    ) == 0
    rid = oc_desk.read_rulings(env.cfg)[0][1]["id"]
    rel = oc_desk.read_rulings(env.cfg)[0][0]

    mw = MemoryWriter(env.repo.path, env.state)
    # Submit two fate requests in the same millisecond (pinned clock).
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gitwriter.time, "time", lambda: 1800000000.123)
        req1 = mw.submit("fate", f"fate:{rid}", {
            "ruling_id": rid, "path": rel, "command": "close", "state": "answered",
            "fate_key": "answered_by", "fate_value": "2026-12-07T10:00:00Z", "note": "First note.",
            "message": oc_desk.commit_message(f"L5 · {rid} · fate answered", "oc.sh desk close", "desk fate command"),
        })
        req2 = mw.submit("fate", f"fate:{rid}", {
            "ruling_id": rid, "path": rel, "command": "confirm", "state": "confirmed",
            "fate_key": "confirmed_by", "fate_value": "2026-12-07T10:00:01Z", "note": "Second note wins.",
            "message": oc_desk.commit_message(f"L5 · {rid} · fate confirmed", "oc.sh desk confirm", "desk fate command"),
        })
    assert req2["seq"] == req1["seq"] + 1

    # Simulate commit #1 landing with a commit date 1 hour in the PAST (clock skew) while request #1 stayed pending!
    files1, msg1, _ = gitwriter._apply_fate(env.repo, req1["payload"])
    for p, data in files1.items():
        env.repo.write(p, data)
    env.repo.add(list(files1))
    past_date = "2026-12-07T08:00:00Z"
    env.repo.git(
        "-c", "user.name=nexus-data memory", "-c", "user.email=nexus-data@localhost",
        "commit", "-q", "--no-verify", "--no-status", "--date", past_date, "-F", "-",
        input_text=gitwriter._with_request_trailer(msg1, req1["id"]),
    )
    sha1 = env.repo.head()

    # Spy on _apply_fate: #1 must NOT be re-applied (found by ancestry), and when #2 runs, #1 is ALREADY in done/!
    applied_ids = []
    orig_apply_fate = gitwriter._apply_fate

    def spy_apply_fate(repo, payload):
        applied_ids.append(payload["note"])
        # Verify request #1 was already marked done and moved to requests/done/ BEFORE #2 applies!
        rec1_now = gitwriter.read_request(env.state, req1["id"])
        assert rec1_now["state"] == "done" and rec1_now["commit"] == sha1
        assert (gitwriter.done_dir(env.state) / gitwriter._req_filename(req1["seq"], req1["id"])).exists()
        return orig_apply_fate(repo, payload)

    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(gitwriter._MEMORY_APPLIERS, "fate", spy_apply_fate)
        with env.repo.foreground():
            outcomes = gitwriter.drain(env.repo, env.state)

    assert [o["id"] for o in outcomes] == [req1["id"], req2["id"]]
    assert applied_ids == ["Second note wins."]
    final_ruling = oc_desk.read_rulings(env.cfg, ruling_id=rid)[0][1]
    assert final_ruling["state"] == "confirmed"
    assert final_ruling["fate"]["note"] == "Second note wins."
    assert final_ruling["fate"]["answered_by"] == "2026-12-07T10:00:00Z"


# ------------------------------------------------------------------ 3. Post-dispatch recovery, sha256, uncertain, resolve


def test_s10_2_post_dispatch_recovery_target_bound_look_sha256_uncertain_and_resolve(env, capsys):
    """Covers pre-dispatch crash recovery, post-dispatch bound look() + message_sha256 match,
    unreadable Native.text=None -> uncertain, mismatched body -> uncertain, 2 absent checks -> uncertain + standing item,
    delayed match auto-completing & clearing standing item, and operator resolve-delivery --confirmed & --resend-to."""
    rdir, run = _launch_run(env, item_count=5)
    mw = MemoryWriter(env.repo.path, env.state)
    standing_calls: list[tuple[str, list]] = []

    def fake_standing(verb: str, payload: list) -> bool:
        standing_calls.append((verb, deepcopy(payload)))
        return True

    def make_committed_delivering_rule(idx: int) -> tuple[dict, str]:
        ref = f"B1.{idx}"
        draft_path = _write_draft(rdir, _draft(ref, outcome="settled", title=f"Item {idx}"), name=f"{idx}.yaml")
        # Run through submit + commit ONLY (simulate crash right after commit before delivery).
        with pytest.MonkeyPatch.context() as mp:
            # Intercept deliver_rule_request to stop right after commit.
            mp.setattr(oc_desk, "deliver_rule_request", lambda *a, **k: ("stopped", None))
            oc_desk.cmd_rule(
                _args("rule", "--run", run["run"], "--file", str(draft_path)),
                env.cfg, db=env.db, caller_details=_caller("desk", run["run"]),
                ingest=lambda c: {"started": "oc-desk-ingest-x"},
            )
            capsys.readouterr()
        reqs = [r for r in gitwriter.active_requests_for_run(env.state, run["run"])
                if (r.get("payload") or {}).get("item_ref") == ref]
        assert len(reqs) == 1 and reqs[0]["state"] == "committed"
        return reqs[0], reqs[0]["payload"]["composed_message"]

    # --- Case A: crash after claim_delivery BEFORE on_dispatch -> pre-dispatch recover delivers cleanly once.
    req_a, msg_a = make_committed_delivering_rule(1)
    status_a, _ = gitwriter.claim_delivery(env.state, req_a["id"], pid=999999, start_time="dead")
    assert status_a == "claimed"
    sent_a = []
    st_a, final_a = oc_desk.deliver_rule_request(
        env.cfg, req_a["id"],
        steer_fn=lambda argv, on_dispatch=None: (
            on_dispatch({"conversation": "cc-cond-1", "backend": "claude", "message_id": "mid-a",
                         "message_sha256": hashlib.sha256(msg_a.encode()).hexdigest()}) if on_dispatch else None,
            sent_a.append(argv),
        ) and (0, "delivered"),
        standing_fn=fake_standing,
    )
    assert st_a == "delivered" and len(sent_a) == 1
    assert final_a["state"] == "done"

    # --- Case B: post-dispatch crash -> bound look() matches sha256 -> completes without resending!
    req_b, msg_b = make_committed_delivering_rule(2)
    sha_b = hashlib.sha256(msg_b.encode("utf-8")).hexdigest()
    gitwriter.claim_delivery(env.state, req_b["id"], pid=999999, start_time="dead")
    gitwriter.record_dispatched(env.state, req_b["id"], {
        "conversation": "cc-bound-b", "backend": "claude", "message_id": "mid-b", "message_sha256": sha_b,
    })
    looked_b = []

    class MatchAdapter:
        def look(self, conv, mid):
            looked_b.append((conv, mid))
            return Native("delivered", "Claude received it", msg_b)

    def never_steer(*a, **k):
        raise AssertionError("post-dispatch crash must NEVER blindly resend via argv")

    st_b, final_b = oc_desk.deliver_rule_request(
        env.cfg, req_b["id"], steer_fn=never_steer,
        adapter_for=lambda backend: MatchAdapter() if backend == "claude" else None,
        standing_fn=fake_standing,
    )
    assert st_b == "delivered" and final_b["state"] == "done"
    assert looked_b == [("cc-bound-b", "mid-b")]
    assert oc_desk.read_run(env.cfg, run["run"])[1]["items"][1]["sent"] == "delivered"

    # --- Case C: post-dispatch receipt with Native.text is None -> MUST move to uncertain, never delivered!
    req_c, msg_c = make_committed_delivering_rule(3)
    sha_c = hashlib.sha256(msg_c.encode("utf-8")).hexdigest()
    gitwriter.claim_delivery(env.state, req_c["id"], pid=999999, start_time="dead")
    gitwriter.record_dispatched(env.state, req_c["id"], {
        "conversation": "agy-bound-c", "backend": "antigravity", "message_id": "mid-c", "message_sha256": sha_c,
    })

    class UnreadableTextAdapter:
        def look(self, conv, mid):
            return Native("delivered", "body unreadable", None)

    st_c, final_c = oc_desk.deliver_rule_request(
        env.cfg, req_c["id"], steer_fn=never_steer,
        adapter_for=lambda backend: UnreadableTextAdapter(),
        standing_fn=fake_standing,
    )
    assert st_c == "uncertain" and final_c["state"] == "uncertain"
    assert any(r["id"] == req_c["id"] and r["state"] == "uncertain"
               for r in gitwriter.list_requests(env.state)["active"])
    assert any(v == "raise" and p[0]["key"][0] == f"desk:uncertain-delivery:{req_c['id']}" for v, p in standing_calls)
    # Operator resolves Case C with --confirmed -> moves to done and clears standing item.
    assert oc_desk.cmd_resolve_delivery(
        _args("resolve-delivery", req_c["id"], "--confirmed", "--note", "Verified in transcript"),
        env.cfg, caller_details=_caller(), standing_fn=fake_standing,
    ) == 0
    capsys.readouterr()
    assert gitwriter.read_request(env.state, req_c["id"])["state"] == "done"
    assert any(v == "clear" and p[0][0] == f"desk:uncertain-delivery:{req_c['id']}" for v, p in standing_calls)

    # --- Case D: post-dispatch receipt with MISMATCHED sha256 -> uncertain; operator --resend-to pins --sid!
    req_d, msg_d = make_committed_delivering_rule(4)
    sha_d = hashlib.sha256(msg_d.encode("utf-8")).hexdigest()
    gitwriter.claim_delivery(env.state, req_d["id"], pid=999999, start_time="dead")
    gitwriter.record_dispatched(env.state, req_d["id"], {
        "conversation": "ses_bound_d", "backend": "opencode", "message_id": "msg_d", "message_sha256": sha_d,
    })

    class MismatchAdapter:
        def look(self, conv, mid):
            return Native("delivered", "wrong message body", "SOME OTHER MESSAGE")

    st_d, final_d = oc_desk.deliver_rule_request(
        env.cfg, req_d["id"], steer_fn=never_steer,
        adapter_for=lambda backend: MismatchAdapter(),
        standing_fn=fake_standing,
    )
    assert st_d == "uncertain" and final_d["state"] == "uncertain"
    assert oc_desk.cmd_resolve_delivery(
        _args("resolve-delivery", req_d["id"], "--resend-to", "cc-new-conductor"),
        env.cfg, caller_details=_caller(), standing_fn=fake_standing,
    ) == 0
    capsys.readouterr()
    requeued_d = gitwriter.read_request(env.state, req_d["id"])
    assert requeued_d["state"] == "committed"
    assert requeued_d["delivery"]["dispatched"] is None
    assert "--sid" in requeued_d["delivery"]["argv"] and "cc-new-conductor" in requeued_d["delivery"]["argv"]

    # --- Case E: 2 absent checks -> uncertain (raised ONCE), then delayed match auto-completes & clears!
    req_e, msg_e = make_committed_delivering_rule(5)
    sha_e = hashlib.sha256(msg_e.encode("utf-8")).hexdigest()
    gitwriter.claim_delivery(env.state, req_e["id"], pid=999999, start_time="dead")
    gitwriter.record_dispatched(env.state, req_e["id"], {
        "conversation": "cc-bound-e", "backend": "claude", "message_id": "mid-e", "message_sha256": sha_e,
    })
    look_reply = {"val": None}

    class DelayedAdapter:
        def look(self, conv, mid):
            return look_reply["val"]

    # Check 1 (absent): stays delivering with reconcile_checks=1, claim cleared, no standing item yet.
    st1, r1 = oc_desk.deliver_rule_request(
        env.cfg, req_e["id"], unit="oc-desk-deliver-test", steer_fn=never_steer,
        adapter_for=lambda b: DelayedAdapter(), standing_fn=fake_standing,
    )
    assert st1 == "delivering" and r1["delivery"]["reconcile_checks"] == 1 and r1["delivery"]["claim"] is None
    assert not any(v == "raise" and p[0]["key"][0] == f"desk:uncertain-delivery:{req_e['id']}" for v, p in standing_calls)

    # Check 2 (still absent): escalates to uncertain, projects run.json, submits receipts, raises standing item ONCE.
    st2, r2 = oc_desk.deliver_rule_request(
        env.cfg, req_e["id"], unit="oc-desk-deliver-test", steer_fn=never_steer,
        adapter_for=lambda b: DelayedAdapter(), standing_fn=fake_standing,
    )
    assert st2 == "uncertain" and r2["state"] == "uncertain"
    assert oc_desk.read_run(env.cfg, run["run"])[1]["items"][4]["sent"] == "uncertain"
    raises_e = [p for v, p in standing_calls if v == "raise" and p[0]["key"][0] == f"desk:uncertain-delivery:{req_e['id']}"]
    assert len(raises_e) == 1

    # Next tick with still-absent receipt does NOT raise a second standing item.
    gitwriter.reconcile_delivery(env.repo.path, env.state, req_e["id"],
                                 adapter_for=lambda b: DelayedAdapter(), standing_fn=fake_standing)
    raises_e_after = [p for v, p in standing_calls if v == "raise" and p[0]["key"][0] == f"desk:uncertain-delivery:{req_e['id']}"]
    assert len(raises_e_after) == 1

    # Delayed send finally arrives with matching sha256: auto-completes to done and clears standing item!
    look_reply["val"] = Native("delivered", "Arrived late", msg_e)
    final_e = gitwriter.reconcile_delivery(env.repo.path, env.state, req_e["id"],
                                           adapter_for=lambda b: DelayedAdapter(), standing_fn=fake_standing)
    assert final_e["state"] == "done"
    assert oc_desk.read_run(env.cfg, run["run"])[1]["items"][4]["sent"] == "delivered"
    assert any(v == "clear" and p[0][0] == f"desk:uncertain-delivery:{req_e['id']}" for v, p in standing_calls)


# ------------------------------------------------------------------ 4. Concurrent claim_delivery


def test_s10_2_concurrent_claim_delivery_sends_strictly_once(env):
    """Concurrent complete(id) and oc-desk-deliver-<id> racing on committed execute claim_delivery under
    requests.lock and send strictly once."""
    rdir, run = _launch_run(env)
    draft_path = _write_draft(rdir, _draft(outcome="settled"))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(oc_desk, "deliver_rule_request", lambda *a, **k: ("stopped", None))
        oc_desk.cmd_rule(
            _args("rule", "--run", run["run"], "--file", str(draft_path)),
            env.cfg, db=env.db, caller_details=_caller("desk", run["run"]),
            ingest=lambda c: {"started": "oc-desk-ingest-x"},
        )
    req_id = gitwriter.active_requests_for_run(env.state, run["run"])[0]["id"]

    barrier = threading.Barrier(4)
    send_count = []
    lock = threading.Lock()
    results = []

    def slow_steer(argv, on_dispatch=None):
        with lock:
            send_count.append(argv)
        time.sleep(0.15)
        return 0, "delivered"

    def worker(unit_name):
        barrier.wait()
        st, _ = oc_desk.deliver_rule_request(env.cfg, req_id, steer_fn=slow_steer, unit=unit_name, wait_s=5.0)
        with lock:
            results.append((unit_name, st))

    threads = [
        threading.Thread(target=worker, args=(None,)),
        threading.Thread(target=worker, args=("oc-desk-deliver-1",)),
        threading.Thread(target=worker, args=("oc-desk-deliver-2",)),
        threading.Thread(target=worker, args=("oc-desk-deliver-3",)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive()

    assert len(send_count) == 1, f"expected strictly 1 send, got {len(send_count)}"
    assert gitwriter.read_request(env.state, req_id)["state"] == "done"


# ------------------------------------------------------------------ 5. E3.1 confirm_offer in gitwriter.drain


def test_s10_2_drain_confirm_offer_withdrawn_vs_ok_and_transient_error(env, capsys):
    """Offered rule request whose confirm_offer returns withdrawn is marked failed (withdrawn) in done/ with
    zero commit and zero send; ok commits; transient StoreError leaves pending."""
    eng_store = Store.open(env.root / "engine.sqlite3")
    try:
        queue.ensure(eng_store)
        offer_withdrawn = {"role": "inbox", "batch": "B0001", "token": "tok-1", "run": "DK-w"}
        offer_ok = {"role": "inbox", "batch": "B0002", "token": "tok-2", "run": "DK-ok"}
        with queue.edit(eng_store, "inbox") as doc:
            doc["batches"]["B0001"] = {"state": "withdrawn", "desk": {"state": "withdrawn", "token": "tok-1", "run": "DK-w"}}
            doc["batches"]["B0002"] = {"state": "claimed", "desk": {"state": "claimed", "token": "tok-2", "run": "DK-ok"}}

        rdir, run = _launch_run(env, item_count=2)
        mw = MemoryWriter(env.repo.path, env.state, engine_store=eng_store)
        head_before = env.repo.head()

        # Submit offered rule for withdrawn batch directly (simulating withdrawal arriving while queued).
        rid_w = "DR-20261207-091"
        rel_w = f"memory/rulings/2026/12/07/{rid_w}--31RYU5--withdrawn.md"
        req_w = mw.submit(
            "rule", f"rule:{run['run']}:B1.1",
            {
                "run": run["run"], "item_ref": "B1.1", "ruling_id": rid_w, "outcome": "to-dan", "state": "active",
                "path": rel_w, "content": "# withdrawn\n", "message": "memory · L5 · withdrawn\n",
                "sent_at": "2026-12-07T10:00:00Z",
            },
            dedupe=True, offer=offer_withdrawn,
        )
        with env.repo.foreground():
            out_w = gitwriter.drain(env.repo, env.state, engine_store=eng_store)
        assert out_w[0]["state"] == "failed" and out_w[0]["error"] == "withdrawn"
        assert env.repo.head() == head_before  # ZERO commit!
        assert (gitwriter.done_dir(env.state) / gitwriter._req_filename(req_w["seq"], req_w["id"])).exists()
        # Visible in oc.sh desk status under failed requests!
        capsys.readouterr()
        assert oc_desk.cmd_status(_args("status", "--run", run["run"], "--json"), env.cfg) == 0
        st_json = json.loads(capsys.readouterr().out)
        assert any(r["id"] == req_w["id"] and r["error"] == "withdrawn" for r in st_json["requests"]["failed"])

        # Offered rule for claimed batch: transient StoreError leaves pending, then real store promotes claimed->accepted & commits!
        rid_ok = "DR-20261207-092"
        rel_ok = f"memory/rulings/2026/12/07/{rid_ok}--31RYU5--ok.md"
        ruling_ok = records.build_ruling(
            _draft("B1.2", outcome="to-dan"), records.Evaluation(bar=[1, 2]),
            {"ref": "B1.2", "program": "[ap:31RYU5]"},
            ruling_id=rid_ok, desk="Desk-001", run=run["run"], session="cc-fake", now=NOW_MS,
        )
        req_ok = mw.submit(
            "rule", f"rule:{run['run']}:B1.2",
            {
                "run": run["run"], "item_ref": "B1.2", "ruling_id": rid_ok, "outcome": "to-dan", "state": "active",
                "path": rel_ok, "content": formats.render_ruling(ruling_ok),
                "message": "memory · L5 · ok\n\nReason: test\nLevel: 5\nWritten-By: desk\n",
                "sent_at": "2026-12-07T10:00:00Z",
            },
            dedupe=True, offer=offer_ok,
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(gitwriter, "_confirm_offer", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
            with env.repo.foreground():
                out_t = gitwriter.drain(env.repo, env.state, engine_store=eng_store)
        assert out_t[0]["state"] == "pending" and out_t[0]["transient"] is True
        assert env.repo.head() == head_before

        with env.repo.foreground():
            out_ok = gitwriter.drain(env.repo, env.state, engine_store=eng_store)
        assert out_ok[0]["state"] == "committed" and env.repo.head() != head_before
        assert env.repo.show(rel_ok) is not None
        assert rid_ok in l45_files.read_open_cards(env.repo.path)
        assert queue.read(eng_store, "inbox")["batches"]["B0002"]["desk"]["state"] == "accepted"
    finally:
        eng_store.close()


# ------------------------------------------------------------------ 6. Concurrent <run_dir>/run.lock projections


def test_s10_2_concurrent_run_json_projections_lose_no_item(env):
    """Two commands and a drainer concurrently updating one run.json lose no item under <run_dir>/run.lock."""
    rdir, run = _launch_run(env, item_count=6)
    barrier = threading.Barrier(6)

    def project_item(i: int):
        barrier.wait()
        rec = {
            "id": f"req-{i}",
            "commit": f"sha-{i}",
            "payload": {
                "run": run["run"], "item_ref": f"B1.{i}", "ruling_id": f"DR-20261207-{i:03d}",
                "outcome": "to-dan", "path": f"memory/rulings/2026/12/07/DR-20261207-{i:03d}--31RYU5--i.md",
                "sent_at": "2026-12-07T10:00:00Z",
            },
        }
        gitwriter.project_to_dan_rule(env.state, rec)

    threads = [threading.Thread(target=project_item, args=(i,)) for i in range(1, 7)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive()

    final_run = oc_desk.read_run(env.cfg, run["run"])[1]
    assert [it["ruling"] for it in final_run["items"]] == [f"DR-20261207-{i:03d}" for i in range(1, 7)]
    assert all(it["receipt_synced"] is True for it in final_run["items"])
    assert final_run["receipts_synced"] is True
    cards = sorted(oc_desk.read_json(rdir / "cards.json"))
    assert cards == [f"DR-20261207-{i:03d}" for i in range(1, 7)]


# ------------------------------------------------------------------ 7. Zero-scan oc_desk.main & one-time migration


def test_s10_2_one_time_migration_and_desk_main_zero_scan(env, monkeypatch):
    """desk run and desk rule start with zero reads of other run folders and zero writer.lock before their own work;
    migrate_unsynced_runs_once converts finished unsynced runs into receipts requests once."""
    # Seed an old finished, unsynced run with a committed ruling.
    rid = "DR-20261206-001"
    rel = f"memory/rulings/2026/12/06/{rid}--31RYU5--old.md"
    ruling = records.build_ruling(
        _draft(outcome="settled"), records.Evaluation(bar=[1, 2]),
        {"ref": "B0.1", "program": "[ap:31RYU5]"},
        ruling_id=rid, desk="Desk-001", run="DK-20261206-100000", session="cc-old", now=NOW_MS,
    )
    env.repo.write(rel, formats.render_ruling(ruling).encode("utf-8"))
    env.repo.add([rel])
    env.repo.commit("seed old ruling\n")
    old_dir = oc_desk.run_dir(env.cfg, "DK-20261206-100000")
    oc_desk.write_json(old_dir / "run.json", {
        "format": "desk-run/1", "run": "DK-20261206-100000", "desk": "Desk-001", "session": "cc-old",
        "state": "finished", "receipts_synced": False,
        "items": [{"ref": "B0.1", "accepted": True, "outcome": "settled", "ruling": rid,
                   "path": rel, "sent": "delivered", "sent_at": "2026-12-06T10:01:00Z", "receipt": "ok"}],
    })

    # Spy on Repo.foreground and Path.glob during oc_desk.main(["run", ...]).
    fg_calls = []
    orig_fg = Repo.foreground
    monkeypatch.setattr(Repo, "foreground", lambda self, **kw: (fg_calls.append(self.path), orig_fg(self, **kw))[1])
    monkeypatch.setattr(oc_desk.config, "load", lambda: env.cfg)
    monkeypatch.setattr(oc_desk.seats, "caller_details", _caller())
    monkeypatch.setattr(oc_desk.seats, "start_seat", lambda kind, path, first, **kw: (first("cc-new"), {"execution_id": "cc-new"})[1])

    item_file = env.root / "new_item.md"
    item_file.write_text("New question?")
    orig_read_json = oc_desk.read_json
    read_paths = []
    monkeypatch.setattr(oc_desk, "read_json", lambda p: (read_paths.append(Path(p)), orig_read_json(p))[1])

    assert oc_desk.main(["run", "--item-file", str(item_file), "--program", "[ap:31RYU5]"]) == 0
    assert fg_calls == [], "desk run must never take writer.lock"
    assert not any("DK-20261206-100000" in str(p) for p in read_paths), "desk run must not scan other run folders"

    # One-time migration turns the finished unsynced run into 1 receipts request ONCE.
    m1 = gitwriter.migrate_unsynced_runs_once(env.repo.path, env.state)
    assert m1["ran"] is True and m1["submitted"] == 1 and m1["runs"] == ["DK-20261206-100000"]
    m2 = gitwriter.migrate_unsynced_runs_once(env.repo.path, env.state)
    assert m2["ran"] is False and m2["submitted"] == 0

    # Drain + advance_active completes the migrated receipts request and updates Git HEAD + run.json!
    exporter = oc_export.Exporter(env.repo, None, oc_export.Settings(repository=env.repo.path),
                                  memory_state_dir=env.state)
    exporter.drain_pending()
    gitwriter.advance_active(env.repo.path, env.state, spawn_deliverers=False)
    assert oc_desk.read_rulings(env.cfg, ruling_id=rid)[0][1]["sent"]["state"] == "delivered"
    assert oc_desk.read_run(env.cfg, "DK-20261206-100000")[1]["receipts_synced"] is True


# ------------------------------------------------------------------ 8. Three back-to-back exports + foreground turn


def test_s10_2_three_back_to_back_exports_foreground_wait_bounded_by_one_apply(env):
    """Three back-to-back export runs (the incident's shape): desk fate, desk rule, and HTML artifact land
    started mid-run each wait no longer than the single apply in flight before committing."""
    rdir, run = _launch_run(env, item_count=2)
    draft1 = _write_draft(rdir, _draft("B1.1", outcome="to-dan", title="Card one"), "1.yaml")
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(draft1)),
        env.cfg, db=env.db, caller_details=_caller(),
        ingest=lambda c: {"started": "oc-desk-ingest-seed"},
    ) == 0
    rid1 = oc_desk.read_rulings(env.cfg)[0][1]["id"]
    draft2 = _write_draft(rdir, _draft("B1.2", outcome="to-dan", title="Card two"), "2.yaml")

    # Prepare an artifact folder for HTML land.
    art_folder = env.repo.path / "reports/2026/12/RPT102"
    art_folder.mkdir(parents=True, exist_ok=True)
    (art_folder / "index.html").write_text("<!doctype html><title>T</title><p>[ap:RPT102]</p>", encoding="utf-8")

    apply_started = threading.Event()
    APPLY_HOLD_S = 0.25
    bulk_applies_done = []

    def three_back_to_back_exports():
        for run_idx in range(3):
            with env.repo.run_lock(wait=True):
                for unit_idx in range(3):
                    # Prepare outside writer.lock.
                    time.sleep(0.02)
                    with env.repo.bulk():
                        apply_started.set()
                        time.sleep(APPLY_HOLD_S)
                        rel = f"programs/run-{run_idx}-unit-{unit_idx}.md"
                        env.repo.write(rel, f"# r{run_idx}u{unit_idx}\n".encode("utf-8"))
                        env.repo.add([rel])
                        env.repo.commit(f"export run {run_idx} unit {unit_idx}\n")
                        bulk_applies_done.append((run_idx, unit_idx))

    export_thread = threading.Thread(target=three_back_to_back_exports, daemon=True)
    export_thread.start()
    assert apply_started.wait(5), "export apply never started"

    waits = {}
    t0 = time.monotonic()
    assert oc_desk.cmd_fate(_args("close", rid1, "--note", "Fast close."), env.cfg, caller_details=_caller()) == 0
    waits["fate"] = time.monotonic() - t0

    t1 = time.monotonic()
    assert oc_desk.cmd_rule(
        _args("rule", "--run", run["run"], "--file", str(draft2)),
        env.cfg, db=env.db, caller_details=_caller(),
        ingest=lambda c: {"started": "oc-desk-ingest-fg"},
    ) == 0
    waits["rule"] = time.monotonic() - t1

    t2 = time.monotonic()
    mw = MemoryWriter(env.repo.path, env.state)
    art_req = mw.submit("artifact", "artifact:RPT102", {
        "folder": "reports/2026/12/RPT102", "ident": "RPT102", "title": "Fast land",
        "reason": "oc.sh html land [ap:RPT102]", "lead_action": "write",
        "lead_bytes": '{"schema": 1, "markdown": "Lead.", "chars": 5, "sha256": "abc"}\n',
        "lead_sha256": "abc", "lead_markdown": "Lead.",
    })
    art_done = mw.complete(art_req["id"])
    waits["artifact"] = time.monotonic() - t2

    export_thread.join(timeout=15)
    assert not export_thread.is_alive()
    assert len(bulk_applies_done) == 9
    assert art_done["state"] == "done" and (art_folder / "lead.json").is_file()
    # Every foreground write finished well below the total 9 * 0.25s = 2.25s bulk export duration!
    for label, elapsed in waits.items():
        assert elapsed < 1.5, f"{label} waited {elapsed:.3f}s (waits={waits})"


# ------------------------------------------------------------------ 9. Queued exit 4, non-delivering done, prune, no send in writer


def test_s10_2_queued_exit_4_and_no_send_inside_writer_or_export_run(env, capsys):
    """Timeout prints 'queued · <identity>' and exits 4 leaving request standing; export run never sends inline."""
    rdir, run = _launch_run(env)
    draft_path = _write_draft(rdir, _draft(outcome="settled"))

    # Hold writer.lock so cmd_rule with lock_wait_s=0 times out -> exit 4, request persists in active/.
    with env.repo.foreground():
        rc = oc_desk.cmd_rule(
            _args("rule", "--run", run["run"], "--file", str(draft_path)),
            env.cfg, db=env.db, caller_details=_caller(),
            steer_fn=lambda argv: (_ for _ in ()).throw(AssertionError("never send while queued")),
            lock_wait_s=0.0,
        )
    assert rc == 4
    assert "queued · DR-" in capsys.readouterr().out
    assert gitwriter.has_pending_requests(env.state)

    # Export drain commits it under bulk() and advance_active spawns detached oc-desk-deliver-<id> (never sends inline!).
    exporter = oc_export.Exporter(env.repo, None, oc_export.Settings(repository=env.repo.path),
                                  memory_state_dir=env.state)
    drained = exporter.drain_pending()
    assert len(drained) == 1 and drained[0]["state"] == "committed"
    spawned = []
    actions = gitwriter.advance_active(
        env.repo.path, env.state,
        spawn=lambda cmd, **kw: spawned.append((cmd, kw)) or None,
    )
    assert len(spawned) == 1
    assert spawned[0][0][-2:] == ["deliver-request", drained[0]["id"]]
    assert spawned[0][1]["unit_name"] == f"oc-desk-deliver-{drained[0]['id']}"
    assert actions[0]["action"] == "spawned_deliverer"

    # cmd_finish refuses while the delivering request is still in flight (committed)!
    assert oc_desk.cmd_finish(_args("finish", "--run", run["run"]), env.cfg, caller_details=_caller()) == 1
    assert "still in flight" in capsys.readouterr().out

    # Now detached deliver-request executes outside writer.lock -> verifies writer.lock is NOT held during steer!
    def check_unlocked_steer(argv, on_dispatch=None):
        # Probe writer.lock with LOCK_NB: must succeed because deliver-request never holds writer.lock!
        probe = Repo(env.repo.path)
        with probe.foreground(wait_s=0.0):
            pass
        return 0, "delivered"

    assert oc_desk.cmd_deliver_request(
        _args("deliver-request", drained[0]["id"]), env.cfg, steer_fn=check_unlocked_steer,
    ) == 0
    assert gitwriter.read_request(env.state, drained[0]["id"])["state"] == "done"

    # Now cmd_finish drains the submitted receipts request and marks the run finished!
    assert oc_desk.cmd_finish(_args("finish", "--run", run["run"]), env.cfg, caller_details=_caller()) == 0
    assert oc_desk.read_run(env.cfg, run["run"])[1]["state"] == "finished"

    # Verify done/ pruning: 24h for done, 7d for failed.
    now = time.time()
    p_old_done = gitwriter.done_dir(env.state) / "000000000900-old-done.json"
    p_old_fail = gitwriter.done_dir(env.state) / "000000000901-old-fail.json"
    p_mid_fail = gitwriter.done_dir(env.state) / "000000000902-mid-fail.json"
    gitwriter._write_json_atomic(p_old_done, {"id": "old-done", "seq": 900, "state": "done",
                                              "finished_at": int((now - 25 * 3600) * 1000)})
    gitwriter._write_json_atomic(p_old_fail, {"id": "old-fail", "seq": 901, "state": "failed",
                                              "finished_at": int((now - 8 * 86400) * 1000)})
    gitwriter._write_json_atomic(p_mid_fail, {"id": "mid-fail", "seq": 902, "state": "failed",
                                              "finished_at": int((now - 3 * 86400) * 1000)})
    pruned = gitwriter.prune_done_requests(env.state, now=now)
    assert pruned == {"pruned_done": 1, "pruned_failed": 1}
    assert not p_old_done.exists() and not p_old_fail.exists() and p_mid_fail.exists()


def test_s10_2_seed_bootstraps_open_cards_and_artifact_writes_lead_only_under_writer(env):
    """seed applier (units.write_nexus_files) includes open-cards.json; artifact writes lead.json ONLY under writer."""
    res = units.write_nexus_files(env.cfg)
    assert res["desk_modes_commit"] and res["readme_commit"]
    assert l45_files.read_open_cards(env.repo.path) == []

    # Artifact: lead.json must NOT appear while writer.lock is held and request is queued.
    art = env.repo.path / "reports/2026/12/RPT777"
    art.mkdir(parents=True, exist_ok=True)
    (art / "index.html").write_text("<!doctype html><title>X</title><p>[ap:RPT777]</p>", encoding="utf-8")
    mw = MemoryWriter(env.repo.path, env.state)
    req = mw.submit("artifact", "artifact:RPT777", {
        "folder": "reports/2026/12/RPT777", "ident": "RPT777", "title": "X",
        "reason": "oc.sh html land [ap:RPT777]", "lead_action": "write",
        "lead_bytes": '{"schema": 1, "markdown": "Under lock", "chars": 10, "sha256": "h1"}\n',
        "lead_sha256": "h1", "lead_markdown": "Under lock",
    })
    assert not (art / "lead.json").exists()
    with env.repo.foreground():
        with pytest.raises(Queued):
            mw.complete(req["id"], wait_s=0.0)
        assert not (art / "lead.json").exists()
    done = mw.complete(req["id"])
    assert done["state"] == "done" and (art / "lead.json").is_file()
    assert json.loads((art / "lead.json").read_text())["markdown"] == "Under lock"
