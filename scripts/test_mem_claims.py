"""Piece C: isolated index and Git tests, never History, a host or nexus-data."""
from __future__ import annotations

from argparse import Namespace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory import claims, formats, seats, store
from oc_export_git import Repo

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
WORDS = "The small sure fix should be made without asking me again."
REF = "h:claude:cc-fixture#d394e9cc-1111¶2"


def add_turn(db, key=REF.rsplit("¶", 1)[0], *, text=WORDS, cls="said", at=NOW, extra=()):
    db.upsert_doc({"key": key, "level": 1, "author": "dan", "kind": "turn",
                   "session": "Manager-Session-351", "event_ts": int(at.timestamp() * 1000)},
                  [{"class": "context", "text": "Dan's turn."},
                   {"class": "context", "text": "Manager context: " + "answering " * 100},
                   {"class": cls, "text": text}, *extra])
    db.commit()
    return key + "¶2"


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    db = store.open_index(tmp_path / "index.sqlite3")
    cfg = {"nexus_data": str(repo.path), "state_dir": str(tmp_path / "state"),
           "index_path": str(tmp_path / "index.sqlite3")}
    monkeypatch.setattr(claims, "_now", lambda: NOW)
    monkeypatch.setattr(claims, "_ingest", lambda levels: None)
    identity = {"backend": None, "conversation": None}
    monkeypatch.setattr(seats, "caller_category", lambda: seats.caller_details(
        identity_reader=lambda: identity, record_reader=lambda *_: {
            "labels": {"kind": identity.get("category", "other")}})["category"])
    real_details = seats.caller_details
    monkeypatch.setattr(seats, "caller_details", lambda **kw: real_details(
        **(kw or {"identity_reader": lambda: identity, "record_reader": lambda *_: {
            "labels": {"kind": identity.get("category", "other")}}})))
    add_turn(db)
    yield Namespace(repo=repo, db=db, cfg=cfg, root=tmp_path, identity=identity)
    db.close()


def draft(**kwargs):
    return {"topic": "audits-and-findings", "topic_title": "Audits and findings",
            "topic_header": "The small sure changes Dan wants made.\nHis rules across programs.",
            "heading": "Make the small sure fix without asking",
            "kind": "rule", "scope": "standing", "holds_until": None,
            "programs": ["[ap:31RYU5]"], "quotes": [{"ref": REF, "text": WORDS}],
            "supersedes": [], **kwargs}


def add(env, *items, dry=False, run=None):
    path = env.root / "draft.yaml"
    path.write_text(yaml.safe_dump({"claims": list(items)}), encoding="utf-8")
    return claims.cmd_claim_add(Namespace(store=env.db, file=str(path), run=run,
                                         dry_run=dry, json=True), env.cfg)


def contents(env):
    return claims._all_claims(claims.read_topics(env.repo))


def test_exact_quotation_and_topic_round_trip(env, capsys):
    assert add(env, draft()) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["commit"] == env.repo.head()
    value = contents(env)[0]
    assert value["id"] == "CLM-20261202-001"
    assert value["quotes"] == [{"ref": REF, "said_at": "2026-12-02T12:00:00Z",
                                "session": "Manager-Session-351", "class": "said", "text": WORDS}]
    assert value["written"] == {"by": "terminal", "at": "2026-12-02T12:00:00Z", "run": None}
    text = env.repo.show("memory/claims/audits-and-findings.md")
    topic = formats.parse_topic_file(text)
    assert formats.parse_topic_file(formats.render_topic_file(topic)) == topic
    assert topic["header"].startswith("> The small sure changes")
    assert "Reason: oc.sh mem claim add" in env.repo.head_message()
    assert "Level: 4\nWritten-By: terminal" in env.repo.head_message()


def test_changed_quotation_refused_and_other_claim_written(env, capsys):
    assert add(env, draft(quotes=[{"ref": REF, "text": WORDS.replace("small", "large")}]), draft()) == 1
    data = json.loads(capsys.readouterr().out)
    assert len(data["written"]) == 1
    assert "quotation" in data["refused"][0]["reason"]
    assert len(contents(env)) == 1


@pytest.mark.parametrize("cls", ["pasted", "unsure", "context"])
def test_class_rule_refuses_non_said(env, cls, capsys):
    ref = add_turn(env.db, "h:claude:cc-fixture#bad-class", cls=cls)
    before = env.repo.head()
    assert add(env, draft(quotes=[{"ref": ref, "text": WORDS}])) == 1
    assert "quotation" in capsys.readouterr().out
    assert env.repo.head() == before


def test_said_ref_cannot_launder_pasted_words_in_same_turn(env, capsys):
    key = "h:claude:cc-fixture#mixed"
    ref = add_turn(env.db, key, text="An ordinary statement that is not the quotation.",
                   extra=[{"class": "pasted", "text": WORDS}])
    assert add(env, draft(quotes=[{"ref": ref, "text": WORDS}])) == 1
    assert "quotation" in capsys.readouterr().out


def test_relay_replaced_with_said_original(env):
    ref = add_turn(env.db, "h:claude:cc-fixture#relayed", cls="relayed",
                   text="Dan rules: " + WORDS, at=NOW + timedelta(hours=1))
    assert add(env, draft(quotes=[{"ref": ref, "text": WORDS}])) == 0
    assert contents(env)[0]["quotes"][0]["ref"] == REF
    assert contents(env)[0]["said_at"] == "2026-12-02T12:00:00Z"


def test_relay_without_original_is_refused(env, capsys):
    words = "Use a different exact statement with no original."
    ref = add_turn(env.db, "h:claude:cc-fixture#relayed-only", cls="relayed", text=words)
    assert add(env, draft(quotes=[{"ref": ref, "text": words}])) == 1
    assert "quotation" in capsys.readouterr().out
    assert not contents(env)


def test_superseding_and_id_allocation_share_one_commit(env):
    assert add(env, draft()) == 0
    old = contents(env)[0]
    before = env.repo.head()
    assert add(env, draft(topic="fixing", topic_title="Fixing", supersedes=[old["id"]])) == 0
    values = {item["id"]: item for item in contents(env)}
    assert sorted(values) == ["CLM-20261202-001", "CLM-20261202-002"]
    assert values[old["id"]]["state"] == "superseded"
    assert values[old["id"]]["superseded_by"] == "CLM-20261202-002"
    assert values["CLM-20261202-002"]["supersedes"] == [old["id"]]
    assert env.repo.git("rev-parse", "HEAD^").strip() == before
    assert env.repo.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines() == [
        "memory/claims/audits-and-findings.md", "memory/claims/fixing.md"]


def test_inventory_and_ids_ignore_uncommitted_files(env):
    env.repo.write("memory/claims/fake.md", "# Fake\n\n## CLM-20261202-999 · Not committed\n".encode())
    assert add(env, draft()) == 0
    assert contents(env)[0]["id"] == "CLM-20261202-001"
    assert "fake" not in claims.read_topics(env.repo)


def test_new_topic_requires_title_and_header(env, capsys):
    assert add(env, draft(topic_title=""), draft(topic_header="")) == 1
    assert capsys.readouterr().out.count("topic_title and topic_header") == 2
    assert not contents(env)
    assert add(env, draft()) == 0
    assert add(env, draft(topic_title="", topic_header="")) == 0


def test_default_holds_until_runs_from_said_at_not_written_at(env):
    old = NOW - timedelta(days=10)
    ref = add_turn(env.db, "h:claude:cc-fixture#old", at=old)
    assert add(env, draft(kind="priority", scope="time-bounded",
                          quotes=[{"ref": ref, "text": WORDS}])) == 0
    assert contents(env)[0]["holds_until"] == "2026-11-29T12:00:00Z"
    assert contents(env)[0]["said_at"] == "2026-11-22T12:00:00Z"
    assert "stale" not in contents(env)[0]


@pytest.mark.parametrize("category", ["proxy", "desk", "manager", "other", "terminal", "claim-writer"])
def test_caller_categories_and_dry_run(env, category, capsys):
    if category != "terminal":
        env.identity.update(backend="claude", conversation="cc-writer", category=category,
                            kind="manager" if category == "manager" else "worker")
    before = env.repo.head()
    assert add(env, draft(), dry=True) == 0
    assert env.repo.head() == before
    assert not (env.repo.path / "memory/claims/audits-and-findings.md").exists()
    code = add(env, draft())
    allowed = category in {"terminal", "claim-writer"}
    assert code == (0 if allowed else 1)
    if allowed:
        assert contents(env)[0]["written"]["by"] == (
            "terminal" if category == "terminal" else "claim-writer cc-writer")
    else:
        assert "caller is " + category in capsys.readouterr().out
        assert env.repo.head() == before
    # Listing never refuses a caller.
    assert claims.cmd_claims_list(Namespace(state="all", topic=None, json=True), env.cfg) == 0


def test_a1_selftest_json_draft_from_any_caller(env, capsys):
    env.identity.update(backend="opencode", conversation="ses-worker", kind="worker")
    path = env.root / "bad-quote.yaml"
    path.write_text(json.dumps({"claims": [draft(quotes=[{
        "ref": REF, "text": "A deliberately changed quotation: " + WORDS}])]}))
    before = env.repo.head()
    assert claims.cmd_claim_add(Namespace(store=env.db, file=str(path), run=None,
                                         dry_run=True, json=True), env.cfg) == 1
    assert "quotation" in capsys.readouterr().out
    assert env.repo.head() == before


def test_revoke_confirm_and_read_filters(env, capsys):
    assert add(env, draft(), draft(kind="priority", holds_until=NOW - timedelta(days=1))) == 0
    ident = contents(env)[0]["id"]
    args = Namespace(store=env.db, claim_id=ident, by_turn=REF, json=True)
    assert claims.cmd_claim_confirm(args, env.cfg) == 0
    assert contents(env)[0]["confirmed_at"] == "2026-12-02T12:00:00Z"
    assert claims.cmd_claims_list(Namespace(state="stale", topic=None, json=True), env.cfg) == 0
    rows = json.loads(capsys.readouterr().out.splitlines()[-1])["claims"]
    assert len(rows) == 1 and rows[0]["stale"]
    args.reason = "Dan replaced the rule."
    assert claims.cmd_claim_revoke(args, env.cfg) == 0
    assert contents(env)[0]["state"] == "revoked"
    assert contents(env)[0]["revoked"] == {"at": "2026-12-02T12:00:00Z",
                                          "reason": "Dan replaced the rule.", "by_turn": REF}
    assert contents(env)[0]["heading"] == draft()["heading"]


@pytest.mark.parametrize("category", ["desk", "proxy"])
def test_all_write_commands_refuse_desk_and_proxy(env, category):
    assert add(env, draft()) == 0
    env.identity.update(backend="claude", conversation="cc-other", category=category, kind="worker")
    args = Namespace(store=env.db, claim_id=contents(env)[0]["id"], by_turn=REF,
                     reason="No permission.", run="CW-20261202-120000", json=True)
    before = env.repo.head()
    for fn in (claims.cmd_claim_revoke, claims.cmd_claim_confirm, claims.cmd_claims_horizon):
        assert fn(args, env.cfg) == 1
        assert env.repo.head() == before


def test_horizon_sections_cap_and_unchanged_commit(env):
    items = [
        draft(kind="circumstance"), draft(kind="decision"), draft(kind="rule"),
        draft(kind="idea", scope="time-bounded", holds_until=NOW + timedelta(days=1)),
        draft(kind="plan", holds_until="2026-12-03T12:00:00Z"),
    ]
    assert add(env, *items) == 0
    args = Namespace(run=None, json=True)
    assert claims.cmd_claims_horizon(args, env.cfg) == 0
    sha = env.repo.head()
    text = env.repo.show("memory/horizon.md")
    for title in formats.HORIZON_SECTIONS:
        assert "## " + title in text
    assert "CLM-20261202-001" in text
    assert len(text.encode()) <= 15_360
    assert claims.cmd_claims_horizon(args, env.cfg) == 0
    assert env.repo.head() == sha
    # The cap applies in bytes even with non-ASCII headings.
    many = [{**contents(env)[0], "id": f"CLM-20261202-{n:03d}",
             "heading": "A dated rule about café choices " * 20} for n in range(300)]
    compiled = formats.render_horizon(many, NOW)
    assert len(compiled.encode()) <= 15_360
    assert "left out by cap" in compiled
