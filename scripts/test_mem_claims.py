"""Piece C: the claims store, its v2 schema, the claim commands, digests, seats and I-3 identity.

Every repository, index, claims database and state directory is pytest's private
``tmp_path``; no test reads or writes a live store, and every command receives an
explicit ``cfg`` plus the explicit injection hooks the module offers
(``room=``, ``env=``, ``dispatch=``, ``check_policy=``, ``resolve_backend=``,
``ingest_fn=``, ``close_session=``, ``send_notice=``).

A missing claims database is created by the store itself under test. The frozen
v1 DDL below is test data for the one-time v1->v2 upgrade, never imported from
production: the locked contract is the oracle, so a drift in the rebuilt schema
fails here instead of following the code.
"""
from __future__ import annotations

from argparse import Namespace
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine import identity
from memory import claims, formats, seats, store
from memory import config as memory_config
from memory.claims_store import ClaimsStore, RunNotRunningError
from oc_export_git import Repo

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
WORDS = "The small sure fix should be made without asking me again."
REF = "h:claude:cc-fixture#d394e9cc-1111¶2"
REAL_INGEST = claims._ingest
SESSION_VARS = identity.SESSION_ENV_VARS


# --------------------------------------------------------------------------- frozen schema


def claims_schema(*, version: int = 2) -> str:
    """The locked claims DDL, frozen here: v2, or v1 with only its two older declarations."""
    schema_version = 2 if version == 2 else 1
    run_states = ('starting', 'running', 'finished', 'failed') + (
        ('timed_out',) if version == 2 else ())
    run_index = ("CREATE INDEX mem_claim_runs_state_started "
                 "ON mem_claim_runs(state, started_at_ms);") if version == 2 else ""
    states = ", ".join(f"'{state}'" for state in run_states)
    return f"""
CREATE TABLE mem_claims_meta(
  id INTEGER PRIMARY KEY CHECK(id = 1),
  schema_version INTEGER NOT NULL CHECK(schema_version = {schema_version}),
  store_id TEXT NOT NULL,
  seq INTEGER NOT NULL DEFAULT 0 CHECK(seq >= 0),
  imported_from_git_sha TEXT,
  imported_at_ms INTEGER
);
CREATE TABLE mem_claim_topics(
  slug TEXT PRIMARY KEY CHECK(length(slug) > 0),
  title TEXT NOT NULL CHECK(length(title) > 0),
  updated_at_ms INTEGER NOT NULL
);
CREATE TABLE mem_claims(
  claim_id TEXT PRIMARY KEY,
  topic_slug TEXT NOT NULL REFERENCES mem_claim_topics(slug) ON DELETE RESTRICT,
  heading TEXT NOT NULL CHECK(length(heading) > 0),
  body TEXT NOT NULL CHECK(length(body) > 0),
  kind TEXT NOT NULL CHECK(kind IN ('decision','priority','rule','plan','circumstance','idea')),
  scope TEXT NOT NULL CHECK(scope IN ('one-off','time-bounded','standing')),
  state TEXT NOT NULL CHECK(state IN ('active','superseded','revoked')),
  said_at TEXT NOT NULL,
  holds_until TEXT,
  last_confirmed_at TEXT,
  revoked_at TEXT,
  revoked_reason TEXT,
  unverified INTEGER NOT NULL DEFAULT 0 CHECK(unverified IN (0, 1)),
  version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
  updated_seq INTEGER NOT NULL CHECK(updated_seq >= 1),
  created_at_ms INTEGER NOT NULL,
  updated_at_ms INTEGER NOT NULL,
  CHECK((state = 'revoked') = (revoked_at IS NOT NULL))
);
CREATE INDEX mem_claims_topic_state ON mem_claims(topic_slug, state);
CREATE INDEX mem_claims_seq ON mem_claims(updated_seq);
CREATE TABLE mem_claim_quotes(
  claim_id TEXT NOT NULL REFERENCES mem_claims(claim_id) ON DELETE CASCADE,
  ord INTEGER NOT NULL CHECK(ord >= 0),
  ref TEXT NOT NULL CHECK(length(ref) > 0),
  quote_text TEXT NOT NULL CHECK(length(quote_text) > 0),
  PRIMARY KEY(claim_id, ord)
);
CREATE TABLE mem_claim_programs(
  claim_id TEXT NOT NULL REFERENCES mem_claims(claim_id) ON DELETE CASCADE,
  program_ap TEXT NOT NULL,
  PRIMARY KEY(claim_id, program_ap)
);
CREATE INDEX mem_claim_programs_ap ON mem_claim_programs(program_ap);
CREATE TABLE mem_claim_supersedes(
  claim_id TEXT NOT NULL REFERENCES mem_claims(claim_id) ON DELETE CASCADE,
  superseded_claim_id TEXT NOT NULL REFERENCES mem_claims(claim_id) ON DELETE RESTRICT,
  PRIMARY KEY(claim_id, superseded_claim_id),
  CHECK(claim_id <> superseded_claim_id)
);
CREATE TABLE mem_claim_runs(
  run_id TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK(state IN ({states})),
  started_at_ms INTEGER NOT NULL,
  finished_at_ms INTEGER,
  session_id TEXT,
  seat TEXT,
  summary_json TEXT NOT NULL DEFAULT '{{}}' CHECK(json_valid(summary_json)),
  error TEXT
);
{run_index}
CREATE TABLE mem_claim_run_days(
  run_id TEXT NOT NULL REFERENCES mem_claim_runs(run_id) ON DELETE CASCADE,
  day TEXT NOT NULL CHECK(length(day) = 10),
  turn_count INTEGER NOT NULL DEFAULT 0 CHECK(turn_count >= 0),
  digest_sha TEXT,
  PRIMARY KEY(run_id, day)
);
CREATE INDEX mem_claim_run_days_day ON mem_claim_run_days(day);
CREATE TABLE mem_s10_applied_requests(
  request_id TEXT PRIMARY KEY,
  action TEXT NOT NULL CHECK(action IN ('render_topics','render_horizon','import_sync')),
  target_slug TEXT,
  git_sha TEXT,
  applied_at_ms INTEGER NOT NULL
);
PRAGMA user_version = {schema_version};
"""


def write_claims_db(path: Path | str, *, version: int = 2, store_id: str = "fixture-store",
                    seq: int = 0) -> Path:
    """Create one real, empty claims database of the frozen schema at ``path``."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(target) as db:
        db.executescript(claims_schema(version=version))
        db.execute("INSERT INTO mem_claims_meta(id, schema_version, store_id, seq) VALUES(1,?,?,?)",
                   (version, store_id, seq))
        db.commit()
    return target


def claims_row(*, heading="A durable claim", claim=None, **fields):
    """One quotation draft entry as ``add_claims`` receives it (claim plus topic metadata)."""
    record = {"topic": "topic-one", "heading": heading, "kind": "rule",
              "scope": "standing", "said_at": "2026-12-02T12:00:00Z",
              "quotes": [{"ref": REF, "text": WORDS}], "programs": [], "supersedes": []}
    record.update(claim or {})
    entry = {"item": heading, "topic_title": "Topic one",
             "topic_header": "The topic header.", "claim": record}
    entry.update(fields)
    return entry


# --------------------------------------------------------------------------- fixtures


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
    """A private repository, index, state directory and claims database under tmp_path.

    The three I-3 session-identity variables are removed so the test process is the
    terminal caller this module documents; a test that wants another caller passes
    an explicit ``env=``/``room=`` to the handler under test.
    """
    for name in SESSION_VARS:
        monkeypatch.delenv(name, raising=False)
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    db = store.open_index(tmp_path / "index.sqlite3")
    (tmp_path / "state").mkdir()
    (tmp_path / "cache").mkdir()
    cfg = {
        "nexus_data": str(repo.path), "state_dir": str(tmp_path / "state"),
        "cache_dir": str(tmp_path / "cache"),
        "claims_db_path": str(tmp_path / "state/claims.sqlite3"),
        "index_path": str(tmp_path / "index.sqlite3"),
        "engine_store_path": str(tmp_path / "engine/engine.sqlite3"),
        "company_pattern": "Acme Project|AcmeCorp",
        "seats": {"claim_writer": {"model": "anthropic/claude-opus-5-5", "effort": "xhigh",
                                   "context_target": 0.6},
                  "helper_agent": "quick-ds41ollama-flash",
                  "company_helper_agent": "quick-haiku55-high"},
        "workflowy": {"working_parent": "[ap:U3KYEY]"},
    }
    monkeypatch.setattr(claims, "_now", lambda: NOW)
    monkeypatch.setattr(claims, "_ingest", lambda levels, **kwargs: None)
    add_turn(db)
    yield Namespace(repo=repo, db=db, cfg=cfg, root=tmp_path)
    db.close()


class FakeRoom:
    """The one read ``_caller_identity`` makes of ``engine.room.Room``, recorded."""

    def __init__(self, sessions=None):
        self.sessions = dict(sessions or {})
        self.asked = []

    def session(self, sid, *, live=False, tx=None):
        self.asked.append({"sid": sid, "live": live})
        row = self.sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "session_not_found", "message": sid}}
        return {"ok": True, "data": dict(row)}


def claim_writer_env(sid="cc-writer"):
    return {"CC_CONTEXT_EXECUTION_ID": sid}


def claim_writer_room(sid="cc-writer"):
    return FakeRoom({sid: {"engine": "claude", "started_by_job": "job:oc-mem-claims"}})


def other_room(sid="cc-other", **row):
    return FakeRoom({sid: {"engine": "claude", "started_by_job": "job:oc-something-else", **row}})


def draft(**kwargs):
    return {"topic": "audits-and-findings", "topic_title": "Audits and findings",
            "topic_header": "The small sure changes Dan wants made.\nHis rules across programs.",
            "heading": "Make the small sure fix without asking",
            "kind": "rule", "scope": "standing", "holds_until": None,
            "programs": ["[ap:31RYU5]"], "quotes": [{"ref": REF, "text": WORDS}],
            "supersedes": [], **kwargs}


def add(env, *items, dry=False, run=None, room=None, environ=None):
    path = env.root / "draft.yaml"
    path.write_text(yaml.safe_dump({"claims": list(items)}), encoding="utf-8")
    return claims.cmd_claim_add(
        Namespace(store=env.db, file=str(path), run=run, dry_run=dry, json=True),
        env.cfg, room=room, env={} if environ is None else environ)


def contents(env):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        return claims_store.list_claims()


def runs(env):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        return claims_store.list_runs()


# --------------------------------------------------------------------------- the claims store


def test_claims_store_creates_a_brand_new_database(tmp_path):
    """A missing claims file is created with the declared v2 schema and its pragmas."""
    path = tmp_path / "fresh/claims.sqlite3"
    with ClaimsStore(path) as claims_store:
        assert claims_store.meta()["schema_version"] == 2
        assert claims_store.db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert claims_store.db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert {row[0] for row in claims_store.db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table'")} >= {
                "mem_claims_meta", "mem_claims", "mem_claim_runs", "mem_s10_applied_requests"}


def test_claims_store_v2_pragmas_and_run_states(env):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        db = claims_store.db
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
        assert stat.S_IMODE(Path(env.cfg["claims_db_path"]).stat().st_mode) == 0o600
        assert claims_store.meta()["schema_version"] == 2
        indexes = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='index' AND tbl_name='mem_claim_runs'")}
        assert "mem_claim_runs_state_started" in indexes
        # timed_out is a first-class v2 run state; an undeclared one is refused by name.
        created = claims_store.create_run("CW-20261202-130000", state="timed_out",
                                          started_at_ms=1000)
        assert created["state"] == "timed_out"
        with pytest.raises(ValueError, match="claim run state"):
            claims_store.create_run("CW-20261202-130001", state="unknown", started_at_ms=1000)


def test_claims_store_refuses_an_unknown_schema_version(tmp_path):
    path = tmp_path / "claims.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=3")
    with pytest.raises(RuntimeError, match="claims_schema_mismatch"):
        ClaimsStore(path)


def test_claims_store_crud_sequences_and_refusals(env):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        refused = claims_row(item=1, claim={"topic": None})
        no_title = claims_row(item=2, topic_title=None, topic_header=None,
                              claim={"topic": "topic-new",
                                     "heading": "New topic without its header"})
        dangling = claims_row(item=3, claim={"heading": "Dangling supersession",
                                             "supersedes": ["CLM-20261209-001"]})
        unrevoked = claims_row(item=4, claim={"heading": "Revoked without its date",
                                              "state": "revoked"})
        empty = claims_row(item=5, claim={"heading": "", "quotes": []})
        result = claims_store.add_claims(
            [claims_row(heading="First"), refused, no_title, dangling, unrevoked, empty],
            day="20261202", now_ms=1000)
        assert [claim["id"] for claim in result["accepted"]] == ["CLM-20261202-001"]
        assert [item["item"] for item in result["refused"]] == [1, 2, 3, 4, 5]
        reasons = [item["reason"] for item in result["refused"]]
        assert reasons[0] == "quotation draft refused: claim needs a topic slug"
        assert reasons[1] == "quotation draft for a new topic needs topic_title and topic_header"
        assert reasons[2] == ("quotation draft supersedes a missing or non-active claim: "
                              "CLM-20261209-001")
        assert reasons[3] == "quotation draft refused: a revoked claim needs revoked_at"
        assert reasons[4] == "claim needs a body, a quotation or a heading"
        # Refusals never consume a counter.
        assert claims_store.next_claim_id("20261202") == "CLM-20261202-002"
        first = result["accepted"][0]
        assert (first["state"], first["version"], first["updated_seq"]) == ("active", 1, 1)
        assert first["body"] == WORDS and first["quotes"] == [{"ref": REF, "text": WORDS}]
        assert claims_store.meta()["seq"] == 1

        second = claims_store.add_claims(
            [claims_row(heading="Second", topic_title="Topic two",
                        claim={"topic": "topic-two", "supersedes": [first["id"]]})],
            day="20261202", now_ms=2000)
        assert second["superseded"] == [first["id"]]
        assert [claim["id"] for claim in second["accepted"]] == ["CLM-20261202-002"]
        # One bump for the new claim and one for the claim it replaced.
        assert claims_store.meta()["seq"] == 3
        superseded_row = claims_store.get_claim(first["id"])
        assert (superseded_row["state"], superseded_row["version"],
                superseded_row["updated_seq"]) == ("superseded", 2, 3)
        assert superseded_row["superseded_by"] == "CLM-20261202-002"
        assert claims_store.get_claim("CLM-20261202-002")["supersedes"] == [first["id"]]

        confirmed = claims_store.confirm_claim(
            "CLM-20261202-002", confirmed_at="2026-12-02T13:00:00Z", now_ms=3000)
        assert (confirmed["confirmed_at"], confirmed["version"], confirmed["updated_seq"]) == (
            "2026-12-02T13:00:00Z", 2, 4)
        revoked = claims_store.revoke_claim(
            "CLM-20261202-002", revoked_at="2026-12-02T14:00:00Z", reason="Dan replaced it.",
            now_ms=4000)
        assert revoked["state"] == "revoked"
        assert revoked["revoked"] == {"at": "2026-12-02T14:00:00Z", "reason": "Dan replaced it."}
        assert revoked["heading"] == "Second"

        for missing in ("confirm_claim", "revoke_claim"):
            with pytest.raises(ValueError, match="claim not found"):
                getattr(claims_store, missing)(
                    "CLM-20261209-009", **({"confirmed_at": "2026-12-02T13:00:00Z"}
                                           if missing == "confirm_claim"
                                           else {"revoked_at": "2026-12-02T14:00:00Z",
                                                 "reason": "x"}), now_ms=5000)
        assert claims_store.get_claim("CLM-20261209-009") is None
        assert [claim["id"] for claim in claims_store.list_claims(state="revoked")] == [
            "CLM-20261202-002"]
        assert [claim["id"] for claim in claims_store.list_claims(topic="topic-one")] == [
            "CLM-20261202-001"]
        assert [topic["slug"] for topic in claims_store.list_topics()] == ["topic-one", "topic-two"]
        assert [topic["claims"] for topic in claims_store.list_topics()] == [1, 1]

        payload = claims_store.topic_payload("topic-two")
        assert payload["header"] == "> Topic two"
        formatted = claims_store.topic_payload(
            "topic-two", header="First line\n> second line")
        assert formatted["header"] == "> First line\n> second line"
        assert [claim["id"] for claim in payload["claims"]] == ["CLM-20261202-002"]
        with pytest.raises(ValueError, match="claim topic not found"):
            claims_store.topic_payload("no-such-topic")


def test_claims_store_changed_since_reconciles_by_store_identity(env):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.add_claims([claims_row(heading="First")], day="20261202", now_ms=1000)
        identity_now = claims_store.meta()["store_id"]
        assert len(identity_now) == 32 and identity_now != "fixture-store"
        full = claims_store.changed_since(None, 0)
        assert full["full_rebuild"] is True and len(full["claims"]) == 1
        incremental = claims_store.changed_since(identity_now, 1)
        assert incremental["full_rebuild"] is False and incremental["claims"] == []
        claims_store.add_claims([claims_row(heading="Second")], day="20261202", now_ms=2000)
        changed = claims_store.changed_since(identity_now, 1)
        assert changed["full_rebuild"] is False and changed["seq"] == 2
        assert [claim["id"] for claim in changed["claims"]] == ["CLM-20261202-002"]
        assert changed["topics"]["topic-one"]["title"] == "Topic one"
        # A restored copy is a different instance: never trust a sequence across identities.
        restored = claims_store.changed_since("another-store", 2)
        assert restored["full_rebuild"] is True and len(restored["claims"]) == 2
        assert claims_store.changed_since(identity_now, 99)["full_rebuild"] is True
        assert claims_store.changed_since(identity_now, -1)["full_rebuild"] is True
        assert claims_store.changed_since(identity_now, 0, full=True)["full_rebuild"] is True


def test_claims_store_run_rows_timed_out_and_strict_cas(env):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        when = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        run = claims_store.allocate_run_id(when)
        assert run == "CW-20261202-120000"
        claims_store.create_run(run, state="starting", started_at_ms=1000,
                                summary={"until": 1000, "digests": []})
        assert claims_store.allocate_run_id(when) == "CW-20261202-120001"
        with pytest.raises(sqlite3.IntegrityError):
            claims_store.create_run(run, state="starting", started_at_ms=1000)
        assert [row["run"] for row in claims_store.interrupted_starting()] == [run]
        assert claims_store.active_or_awaiting_drain() == []
        assert claims_store.has_finished_since(0) is False
        assert claims_store.newest_finished() is None

        running = claims_store.mark_running_if_starting(run, "ses_claims")
        assert (running["state"], running["session"]) == ("running", "ses_claims")
        # Monotone: a second writeback after running never regresses the state or the id.
        again = claims_store.mark_running_if_starting(run, "ses_other")
        assert (again["state"], again["session"]) == ("running", "ses_claims")
        assert claims_store.interrupted_starting() == []

        merged = claims_store.update_run(run, summary={"counts": {"written": 2}})
        assert merged["counts"] == {"written": 2} and merged["until"] == 1000
        claims_store.record_run_day(run, "2026-12-02", turn_count=4, digest_sha="a" * 64)
        claims_store.record_run_day(run, "2026-12-02", turn_count=5, digest_sha="b" * 64)
        assert claims_store.get_run(run)["days"] == [
            {"day": "2026-12-02", "turn_count": 5, "digest_sha": "b" * 64}]

        timed = claims_store.mark_timed_out(run, error="timed out: 1-hour cutoff")
        assert (timed["state"], timed["finished_at_ms"]) == ("timed_out", None)
        with pytest.raises(RunNotRunningError, match="run_not_running"):
            claims_store.mark_timed_out(run, error="again")
        with pytest.raises(RunNotRunningError, match="run_not_running"):
            claims_store.finish_run(run, 2000)
        assert [row["run"] for row in claims_store.active_or_awaiting_drain()] == [run]
        with pytest.raises(RunNotRunningError):
            claims_store.require_running(run)

        drained = claims_store.update_run(run, finished_at_ms=2000)
        assert drained["finished_at_ms"] == 2000
        assert claims_store.active_or_awaiting_drain() == []

        claims_store.create_run("CW-20261202-130000", state="running", started_at_ms=3000,
                                session_id="ses_done")
        finished = claims_store.finish_run("CW-20261202-130000", 4000)
        assert (finished["state"], finished["finished_at_ms"]) == ("finished", 4000)
        assert claims_store.has_finished_since(3999) is True
        assert claims_store.has_finished_since(4001) is False
        assert claims_store.newest_finished()["run"] == "CW-20261202-130000"
        assert [row["run"] for row in claims_store.list_runs(limit=1)] == [
            "CW-20261202-130000"]
        assert claims_store.list_runs()[0]["run"] == "CW-20261202-130000"

        failed = claims_store.mark_failed_null_session(
            "CW-20261202-130000", finished_at_ms=5000, error="launcher exited")
        assert (failed["state"], failed["session"], failed["error"]) == (
            "failed", None, "launcher exited")
        with pytest.raises(ValueError, match="claim-writer run not found"):
            claims_store.finish_run("CW-20261209-999999", 6000)


def test_claims_store_upgrades_a_v1_database_to_v2(env):
    """One atomic upgrade: widened run states, the new index, every row and identity kept."""
    path = Path(env.cfg["claims_db_path"])
    path.unlink(missing_ok=True)
    write_claims_db(path, version=1, store_id="v1-store", seq=4)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO mem_claim_topics VALUES('topic-one','Topic one',1000)")
        db.execute(
            "INSERT INTO mem_claims(claim_id,topic_slug,heading,body,kind,scope,state,said_at,"
            "holds_until,last_confirmed_at,revoked_at,revoked_reason,unverified,version,"
            "updated_seq,created_at_ms,updated_at_ms) VALUES('CLM-20261201-001','topic-one',"
            "'An older rule','Its wording','rule','standing','active','2026-12-01T12:00:00Z',"
            "NULL,NULL,NULL,NULL,0,2,3,1000,1000)")
        db.execute("INSERT INTO mem_claim_quotes VALUES('CLM-20261201-001',0,?,'Its wording')",
                   (REF,))
        db.execute("INSERT INTO mem_claim_programs VALUES('CLM-20261201-001','[ap:31RYU5]')")
        db.execute("INSERT INTO mem_claim_runs(run_id,state,started_at_ms,finished_at_ms,error) "
                   "VALUES('CW-20261201-120000','failed',1000,2000,'quota')")
        db.execute("PRAGMA user_version=1")
        db.commit()

    with ClaimsStore(path) as claims_store:
        db = claims_store.db
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        meta = claims_store.meta()
        assert (meta["schema_version"], meta["store_id"], meta["seq"]) == (2, "v1-store", 4)
        claim = claims_store.get_claim("CLM-20261201-001")
        assert (claim["state"], claim["version"], claim["updated_seq"], claim["said_at"]) == (
            "active", 2, 3, "2026-12-01T12:00:00Z")
        assert claim["quotes"] == [{"ref": REF, "text": "Its wording"}]
        assert claim["programs"] == ["[ap:31RYU5]"]
        assert claims_store.get_run("CW-20261201-120000")["state"] == "failed"
        assert {row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='index' AND tbl_name='mem_claim_runs'")} >= {
                "mem_claim_runs_state_started"}
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        # The widened CHECK now accepts the state that motivated the upgrade.
        assert claims_store.create_run("CW-20261202-120000", state="timed_out",
                                       started_at_ms=3000)["state"] == "timed_out"

    # A second open is a no-op: the version is already the declared one.
    with ClaimsStore(path) as claims_store:
        assert claims_store.meta()["store_id"] == "v1-store"
        assert claims_store.db.execute("PRAGMA user_version").fetchone()[0] == 2


@pytest.mark.parametrize("marker_text, rotates", [
    ('{"group": "P", "consumed_at": null}', True),
    ('{"group": "P", "consumed_at": "2026-12-11T12:00:00Z"}', False),
    ("{not json at all", True),
    ("[]", True),
])
def test_restore_marker_rotates_identity_once_and_is_consumed(env, marker_text, rotates):
    path = Path(env.cfg["claims_db_path"])
    marker = path.parent / "claims-restore-marker.json"
    with ClaimsStore(path) as claims_store:
        before = claims_store.meta()["store_id"]
    assert not marker.exists()
    marker.write_text(marker_text, encoding="utf-8")
    with ClaimsStore(path) as claims_store:
        after = claims_store.meta()["store_id"]
    assert (after != before) is rotates
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload["consumed_at"] is not None
    if rotates:
        assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    with ClaimsStore(path) as claims_store:
        assert claims_store.meta()["store_id"] == after


# --------------------------------------------------------------------------- configuration


def test_config_load_reads_defaults_then_one_explicit_user_overlay(tmp_path):
    """Explicit paths are the only config seam: no environment variable selects a file."""
    defaults_path = Path(__file__).resolve().parent.parent / "config/memory.json"
    defaults = memory_config.load(defaults_path, user_path=tmp_path / "no-user.json")
    assert defaults["claims_db_path"] == "~/.local/state/opencode-companion/memory/claims.sqlite3"
    assert defaults["retention_days"]["2"] == 730
    user = tmp_path / "user.json"
    user.write_text(json.dumps({
        "state_dir": str(tmp_path / "state"),
        "cache_dir": "~/probe-cache",
        "nexus_data": str(tmp_path / "nexus"),
        "company_pattern": "Only This",
        "seats": {"claim_writer": {"model": "fixture/model#low"}},
    }), encoding="utf-8")
    merged = memory_config.load(defaults_path, user_path=user)
    assert merged["state_dir"] == str(tmp_path / "state")
    assert merged["cache_dir"] == str(Path("~/probe-cache").expanduser())
    assert merged["company_pattern"] == "Only This"
    assert merged["seats"]["claim_writer"]["model"] == "fixture/model#low"
    assert merged["seats"]["helper_agent"] == defaults["seats"]["helper_agent"]
    assert merged["retention_days"] == defaults["retention_days"]


# --------------------------------------------------------------------------- I-3 caller identity


def test_caller_identity_is_terminal_without_a_session_identity():
    assert claims._caller_identity(env={}) == ("terminal", None)
    assert claims._caller_identity(env={"UNRELATED": "x"}) == ("terminal", None)


def test_caller_identity_reads_the_one_i3_session_and_its_starting_job():
    room = claim_writer_room()
    assert claims._caller_identity(room=room, env=claim_writer_env()) == (
        "claim-writer", "cc-writer")
    assert room.asked == [{"sid": "cc-writer", "live": False}]


@pytest.mark.parametrize("room", [
    other_room(),
    FakeRoom(),  # the session has no row at all
    FakeRoom({"cc-other": {"engine": "opencode"}}),  # no starting job
])
def test_caller_identity_is_other_for_a_foreign_or_unknown_session(room):
    category, sid = claims._caller_identity(room=room, env={"OPENCODE_SESSION_ID": "cc-other"})
    assert (category, sid) == ("other", "cc-other")


def test_caller_identity_refuses_several_identities():
    with pytest.raises(identity.IdentityRefused) as caught:
        claims._caller_identity(room=claim_writer_room(),
                                env={"CC_CONTEXT_EXECUTION_ID": "cc-writer",
                                     "OPENCODE_SESSION_ID": "ses_worker"})
    assert caught.value.code == "several_identities"


def test_allowed_admits_terminal_and_claim_writer_and_refuses_other(capsys):
    args = Namespace(json=True)
    assert claims._allowed(args, env={}) == ("terminal", None)
    assert claims._allowed(args, room=claim_writer_room(), env=claim_writer_env()) == (
        "claim-writer", "cc-writer")
    refused = claims._allowed(args, room=other_room(), env={"CC_CONTEXT_EXECUTION_ID": "cc-other"})
    assert refused is None
    data = json.loads(capsys.readouterr().out)
    assert "caller is other (cc-other)" in data["error"]


@pytest.mark.parametrize("category", ["terminal", "claim-writer"])
def test_permitted_callers_may_write_and_are_named_in_the_commit(env, capsys, category):
    room = None if category == "terminal" else claim_writer_room()
    environ = {} if category == "terminal" else claim_writer_env()
    assert add(env, draft(), room=room, environ=environ) == 0
    assert contents(env)[0]["id"] == "CLM-20261202-001"
    expected = "terminal" if category == "terminal" else "claim-writer cc-writer"
    assert "Written-By: " + expected in env.repo.head_message()


def test_dry_run_needs_no_write_permission_and_writes_nothing(env, capsys):
    before = env.repo.head()
    assert add(env, draft(), dry=True, room=other_room(),
               environ={"CC_CONTEXT_EXECUTION_ID": "cc-other"}) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["dry_run"] is True and data["written"] == []
    assert [claim["id"] for claim in data["accepted"]] == ["CLM-20261202-001"]
    assert env.repo.head() == before
    assert not contents(env)
    assert not (env.repo.path / "memory/claims/audits-and-findings.md").exists()


def test_write_commands_refuse_an_other_caller(env, capsys):
    ident = seed_claim(env)["id"]
    before = env.repo.head()
    room = other_room("cc-other")
    environ = {"CC_CONTEXT_EXECUTION_ID": "cc-other"}
    args = Namespace(store=env.db, claim_id=ident, by_turn=REF, reason="No permission.",
                     run="CW-20261202-120000", json=True)
    assert add(env, draft(heading="Another"), room=room, environ=environ) == 1
    assert claims.cmd_claims_horizon(args, env.cfg, room=room, env=environ) == 1
    assert claims.cmd_claims_finish(args, env.cfg, room=room, env=environ) == 1
    assert "caller is other (cc-other)" in capsys.readouterr().out
    assert env.repo.head() == before
    assert len(contents(env)) == 1
    assert runs(env) == []


# --------------------------------------------------------------------------- claim add


def test_exact_quotation_and_topic_round_trip(env, capsys):
    assert add(env, draft()) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["commit"] == env.repo.head()
    value = contents(env)[0]
    assert value["id"] == "CLM-20261202-001"
    assert value["quotes"] == [{"ref": REF, "text": WORDS}]
    assert value["said_at"] == "2026-12-02T12:00:00Z"
    assert value["programs"] == ["[ap:31RYU5]"]
    assert value["body"] == WORDS
    text = env.repo.show("memory/claims/audits-and-findings.md")
    topic = formats.parse_topic_file(text)
    assert formats.parse_topic_file(formats.render_topic_file(topic)) == topic
    assert topic["header"].startswith("> The small sure changes")
    assert topic["claims"][0]["id"] == value["id"]
    assert topic["claims"][0]["quotes"] == [{"ref": REF, "text": WORDS}]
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


@pytest.mark.parametrize("relayed", [False, True])
def test_said_to_pasted_ellipsis_is_refused_even_with_a_first_piece_reader(env, monkeypatch, capsys, relayed):
    from memory.quote import QuoteResult

    pasted = "These are an agent's pasted instructions and never Dan's words."
    original = add_turn(env.db, "h:claude:cc-fixture#mixed-pieces", extra=[
        {"class": "pasted", "text": pasted}])
    text = WORDS + " ... " + pasted
    ref = (add_turn(env.db, "h:claude:cc-fixture#relay-of-mixed", cls="relayed",
                    text="Dan rules: " + WORDS + "\n\n" + pasted)
           if relayed else original)
    # The said-only check must remain independently effective even if the shared
    # reader merely validates the class of the first quotation piece.
    def first_piece_reader(db, text, *, source_ref=None, **kwargs):
        selected = source_ref or original
        source = db.chunk_by_ref(selected)
        return QuoteResult(True, ref=selected, doc=source["doc_key"], turn_ts=source["event_ts"],
                           session=source["session"], class_=source["class"])

    monkeypatch.setattr(claims.quote, "find", first_piece_reader)
    before = env.repo.head()
    assert add(env, draft(quotes=[{"ref": ref, "text": text}])) == 1
    data = json.loads(capsys.readouterr().out)
    assert "quotation" in data["refused"][0]["reason"]
    assert "said paragraphs" in data["refused"][0]["reason"]
    assert env.repo.head() == before


def test_ellipsis_across_two_said_paragraphs_still_passes(env):
    second = "This second paragraph is also Dan's own exact statement."
    ref = add_turn(env.db, "h:claude:cc-fixture#two-said-pieces",
                   extra=[{"class": "said", "text": second}])
    assert add(env, draft(quotes=[{"ref": ref, "text": WORDS + " ... " + second}])) == 0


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
    assert sorted(env.repo.git(
        "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()) == [
        "memory/claims/audits-and-findings.md", "memory/claims/fixing.md"]


def test_claim_ids_follow_recovered_request_without_reusing_or_losing_claims(env, monkeypatch, capsys):
    from memory import gitwriter

    assert add(env, draft()) == 0
    before = env.repo.head()
    original_add = Repo.add

    def crash(repo, paths):
        original_add(repo, paths)
        raise RuntimeError("simulated crash after staging claims")

    with monkeypatch.context() as patch:
        patch.setattr(Repo, "add", crash)
        with pytest.raises(RuntimeError, match="simulated crash"):
            add(env, draft(heading="Interrupted claim in the existing topic"),
                draft(topic="recovered-topic", heading="Interrupted claim in a new topic"))
    active = gitwriter.list_requests(Path(env.cfg["state_dir"]))["active"]
    assert len(active) == 1 and active[0]["state"] == "pending" and active[0]["kind"] == "claim"
    # SQLite-first: the claims committed durably before their render request, so
    # the crash cost only the Markdown. Git still shows the first claim alone.
    assert env.repo.head() == before
    assert [item["id"] for item in formats.parse_topic_file(
        env.repo.show("memory/claims/audits-and-findings.md"))["claims"]] == ["CLM-20261202-001"]
    assert [item["id"] for item in contents(env)] == [
        f"CLM-20261202-{n:03d}" for n in range(1, 4)]
    capsys.readouterr()

    assert add(env, draft(heading="Next claim in the existing topic"),
               draft(topic="next-topic", heading="Next claim in a new topic")) == 0
    data = json.loads(capsys.readouterr().out)
    assert [item["id"] for item in data["written"]] == ["CLM-20261202-004", "CLM-20261202-005"]
    final = contents(env)
    assert sorted(item["id"] for item in final) == [
        f"CLM-20261202-{n:03d}" for n in range(1, 6)]
    # The recovered request drained first, rendering the same durable store; the
    # second request follows it. No id was reused and the queue is empty.
    recovered = env.repo.git("rev-parse", "HEAD^").strip()
    assert env.repo.git("rev-parse", f"{recovered}^").strip() == before
    recovered_claims = [
        item
        for rel in ("memory/claims/audits-and-findings.md", "memory/claims/recovered-topic.md")
        for item in formats.parse_topic_file(env.repo.git("show", f"{recovered}:{rel}"))["claims"]]
    recovered_ids = {item["id"] for item in recovered_claims}
    assert {"CLM-20261202-002", "CLM-20261202-003"} <= recovered_ids
    assert recovered_ids <= {item["id"] for item in final}
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        head_claims = [
            item
            for topic in claims_store.list_topics()
            for item in formats.parse_topic_file(
                env.repo.show(f"memory/claims/{topic['slug']}.md"))["claims"]]
    assert sorted(item["id"] for item in head_claims) == [
        f"CLM-20261202-{n:03d}" for n in range(1, 6)]
    assert gitwriter.list_requests(Path(env.cfg["state_dir"]))["active"] == []


def test_inventory_and_ids_ignore_uncommitted_files(env, capsys):
    env.repo.write("memory/claims/fake.md",
                   "# Fake\n\n## CLM-20261202-999 · Not committed\n".encode())
    assert add(env, draft()) == 0
    assert contents(env)[0]["id"] == "CLM-20261202-001"
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        assert "fake" not in {topic["slug"] for topic in claims_store.list_topics()}
    capsys.readouterr()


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


def test_quote_dates_preserve_level_one_milliseconds(env):
    stamp = NOW.replace(microsecond=123000)
    ref = add_turn(env.db, "h:claude:cc-fixture#millisecond-time", at=stamp)
    assert add(env, draft(kind="priority", quotes=[{"ref": ref, "text": WORDS},
                                                  {"ref": REF, "text": WORDS}])) == 0
    claim = contents(env)[0]
    assert claim["said_at"] == "2026-12-02T12:00:00.123Z"
    assert claim["quotes"][0]["ref"] == ref
    assert claim["holds_until"] == "2026-12-09T12:00:00.123Z"


# --------------------------------------------------------------------------- confirm, revoke, list, horizon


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
                                          "reason": "Dan replaced the rule."}
    assert contents(env)[0]["heading"] == draft()["heading"]


def test_confirm_requires_a_said_level_one_turn(env, capsys):
    ident = seed_claim(env)["id"]
    ref = add_turn(env.db, "h:claude:cc-fixture#pasted-turn", cls="pasted")
    args = Namespace(store=env.db, claim_id=ident, by_turn=ref, json=True)
    assert claims.cmd_claim_confirm(args, env.cfg) == 1
    assert "said level-1 turn" in capsys.readouterr().out
    assert contents(env)[0]["confirmed_at"] is None


def test_horizon_sections_cap_and_unchanged_commit(env, capsys):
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
    capsys.readouterr()


# --------------------------------------------------------------------------- digest, inventory, l2 leads


def test_digest_eastern_day_classes_context_abbreviation_and_fate(env):
    key = "h:claude:cc-fixture#11223344-abcd"
    said = "I confirm DR-20261202-001 and want the small fix made."
    pasted = "a pasted block " * 200 + "AcmeCorp"
    add_turn(env.db, key, text=said, at=NOW - timedelta(hours=2), extra=[
        {"class": "pasted", "text": pasted}, {"class": "relayed", "text": "Dan rules: " + WORDS},
        {"class": "unsure", "text": "| A table | not his own words |"}])
    env.db.add_edges([{"src": key + "¶2", "rel": "confirms", "dst": "ruling:DR-20261202-001"}])
    env.db.commit()
    bundle = claims.build_digest(env.db, "2026-12-02", company_pattern="AcmeCorp")
    assert bundle.day == "2026-12-02"
    assert bundle.turns == 2 and bundle.characters > len(pasted)
    assert bundle.company is True
    text = bundle.markdown
    assert "### 05:00 EST · Manager-Session-351 · turn 11223344 · " + key in text
    assert "> answering the Manager: " in text
    assert "Manager context:" not in text  # Only its last 600 characters.
    assert "[said ¶2] [answers DR-20261202-001] " + said in text
    assert f"[pasted ¶3 · {len(pasted):,} characters: {pasted[:200]}…]" in text
    assert pasted not in text
    assert "[relayed ¶4]" in text and "[unsure ¶5]" in text
    assert text.index("turn 11223344") < text.index("turn d394e9cc")
    # Before 05:00 UTC is still the prior Eastern day.
    add_turn(env.db, "h:claude:cc-fixture#previous-day", at=NOW.replace(hour=4))
    assert "previous" not in claims.build_digest(env.db, "2026-12-02").markdown
    # The printed zone follows daylight saving time, not a hard-coded EST.
    add_turn(env.db, "h:claude:cc-fixture#summer", at=NOW.replace(month=7))
    assert "08:00 EDT" in claims.build_digest(env.db, "2026-07-02").markdown


def test_inventory_lists_active_and_stale_claims_and_topic_counts(env):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.add_claims(
            [claims_row(heading="Make the small sure fix without asking",
                        topic_title="Audits and findings",
                        claim={"topic": "audits-and-findings"}),
             claims_row(heading="Make the small sure fix without asking",
                        topic_title="Audits and findings",
                        claim={"topic": "audits-and-findings", "kind": "priority",
                               "holds_until": "2026-12-01T12:00:00Z"})],
            day="20261202", now_ms=int(NOW.timestamp() * 1000))
        text = claims._inventory(claims_store, NOW)
    assert text.startswith("# Claims inventory\n")
    assert "Active and stale claims (stale is computed, never stored):" in text
    assert ("CLM-20261202-001 · rule · standing · active · until replaced · "
            "audits-and-findings · Make the small sure fix without asking") in text
    assert ("CLM-20261202-002 · priority · standing · stale · 2026-12-01T12:00:00Z · "
            "audits-and-findings · Make the small sure fix without asking") in text
    assert "\n## Topics\n" in text
    assert "audits-and-findings · Audits and findings · 2 claims" in text


def test_l2_leads_reuse_verified_quote_and_relay_edges(env):
    key = "wf:edge-lead"
    env.db.upsert_doc({"key": key, "level": 2, "author": "manager", "kind": "anchor-point",
                       "event_ts": int(NOW.timestamp() * 1000) - 1000,
                       "session": "Manager-Session-351", "title": "A relayed lead"},
                      [{"class": "manager", "text": "The original span was cut across source chunks."}],
                      [{"src": key + "¶0", "rel": "relays", "dst": REF, "how": "verified",
                        "meta_json": {"quote": WORDS}}])
    env.db.commit()
    text = claims._l2_leads(env.db, int((NOW - timedelta(days=1)).timestamp() * 1000),
                           int(NOW.timestamp() * 1000))
    assert WORDS in text and "✓ " + REF in text


def test_no_l2_leads_is_one_line(env):
    assert claims._l2_leads(env.db, int(NOW.timestamp() * 1000) - 1000,
                            int(NOW.timestamp() * 1000)) == (
        "No level-2 leads are indexed in this window.\n")


# --------------------------------------------------------------------------- seats: the U2-P5 wrapper


def test_seats_start_seat_resolves_backend_row_policy_and_receipt(monkeypatch, tmp_path):
    """The wrapper's own decisions; the dispatch hook records the U2-P5 call it makes.

    ``oc_seat.dispatch_two_tx`` in this worktree does not yet accept the
    ``cwd``/``system_prompt`` keywords this module passes (an unmerged producer,
    reported in this job's Result), so this test asserts only the keywords both
    sides share and never pretends the producer accepts the rest.
    """
    calls = {}

    def dispatch(**kwargs):
        calls.update(kwargs)
        return {"session": "ses_dispatch", "message_id": "M-9", "key": kwargs["m1_key"]}

    def check_policy(**kwargs):
        calls["policy"] = kwargs

    def resolve_backend(ref):
        calls["backend_for"] = ref
        return "opencode"

    receipt = seats.start_seat(
        "claim-writer", tmp_path, "Assignment body", model="anthropic/claude-opus-5-5",
        effort="xhigh", context_target=0.6, title="Claims CW-20261202-120000",
        m1_key="claims:CW-20261202-120000", attested_job_start=True, close_on_done=1,
        system_prompt="Seat doctrine.", store=object(), room=object(), host="host",
        env={"CC_CONTEXT_EXECUTION_ID": "cc-caller"}, dispatch=dispatch,
        check_policy=check_policy, resolve_backend=resolve_backend)
    assert receipt == {"execution_id": "ses_dispatch", "session": "ses_dispatch",
                       "message_id": "M-9", "key": "claims:CW-20261202-120000",
                       "deduped": False, "engine": "opencode"}
    assert calls["backend_for"] == "anthropic/claude-opus-5-5"
    assert calls["policy"] == {"backend": "opencode", "row": "MGR_TOOL",
                              "launcher": "memory.claim-writer"}
    assert (calls["engine"], calls["role"], calls["row"], calls["target"]) == (
        "opencode", "worker", "MGR_TOOL", 0.6)
    assert (calls["program"], calls["socket"], calls["parent"]) == (None, None, None)
    assert (calls["m1_key"], calls["model"], calls["variant"], calls["agent"]) == (
        "claims:CW-20261202-120000", "anthropic/claude-opus-5-5", "xhigh", None)
    assert (calls["no_wait"], calls["close_on_done"], calls["attested_job_start"]) == (
        True, 1, True)
    assert calls["body"]("ses_x") == "You are the claim-writer (session ses_x).\n\nAssignment body"


def test_seats_start_seat_refuses_unknown_kinds_models_and_policy_denials(tmp_path):
    from oc_backend import SeatError

    def denied(**kwargs):
        raise ValueError("Neon is banned for background seats")

    with pytest.raises(SeatError, match="requires agent or model"):
        seats.start_seat("claim-writer", tmp_path, "body", system_prompt="x")
    with pytest.raises(SeatError, match="unknown memory seat kind"):
        seats.start_seat("no-such-seat", tmp_path, "body", model="m/x", system_prompt="x",
                         dispatch=lambda **kwargs: {"session": "ses"},
                         resolve_backend=lambda ref: "opencode",
                         check_policy=lambda **kwargs: None)
    seen_policy = []
    desk_receipt = seats.start_seat(
        "desk", tmp_path, "body", model="openai/gpt-6-luna", system_prompt="x",
        dispatch=lambda **kwargs: {"session": "ses_desk"},
        resolve_backend=lambda ref: "opencode",
        check_policy=lambda **kwargs: seen_policy.append(kwargs),
    )
    assert desk_receipt["session"] == "ses_desk"
    assert seen_policy == [{"backend": "opencode", "row": "MGR_TOOL.desk", "launcher": "memory.desk"}]
    with pytest.raises(SeatError, match="Neon is banned"):
        seats.start_seat("claim-writer", tmp_path, "body", model="m/x", system_prompt="x",
                         dispatch=lambda **kwargs: {"session": "ses"},
                         resolve_backend=lambda ref: "antigravity",
                         check_policy=denied)
    with pytest.raises(SeatError, match="returned no session id"):
        seats.start_seat("claim-writer", tmp_path, "body", model="m/x", system_prompt="x",
                         dispatch=lambda **kwargs: {}, resolve_backend=lambda ref: "opencode",
                         check_policy=lambda **kwargs: None)


def test_seats_start_seat_maps_kind_rows(tmp_path):
    from oc_backend import SeatError

    seen = []
    for kind in ("desk_report", "finder"):
        seats.start_seat(kind, tmp_path, "body", model="m/x", system_prompt="x",
                         dispatch=lambda **kwargs: seen.append(kwargs) or {"session": "ses"},
                         resolve_backend=lambda ref: "opencode",
                         check_policy=lambda **kwargs: None)
    assert [row["row"] for row in seen] == ["MGR_TOOL.desk_report", "MGR_TOOL.finder"]
    with pytest.raises(SeatError, match="unknown memory seat kind"):
        seats.start_seat("no-row-kind", tmp_path, "body", model="m/x", system_prompt="x",
                         dispatch=lambda **kwargs: {"session": "ses"},
                         resolve_backend=lambda ref: "opencode",
                         check_policy=lambda **kwargs: None)


# --------------------------------------------------------------------------- the claim-writer run


def fake_seat(monkeypatch, *, error=None, before_launch=None):
    """Replace the seat launch, recording exactly what _start_run asks for."""
    calls = []

    def start_seat(kind, folder, first_message, **kwargs):
        calls.append({"kind": kind, "folder": folder, "first_message": first_message, **kwargs})
        if before_launch is not None:
            before_launch()
        if error is not None:
            raise error
        return {"execution_id": "ses_claims_0001", "session": "ses_claims_0001"}

    monkeypatch.setattr(seats, "start_seat", start_seat)
    return calls


def run_args(env, **overrides):
    values = {"store": env.db, "since": "1d", "no_wait": True, "json": True}
    values.update(overrides)
    return Namespace(**values)


def seed_claim(env, heading="A seeded claim", **fields):
    """A durable claim written straight to the store, for tests about something else."""
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        return claims_store.add_claims(
            [claims_row(heading=heading, claim=fields)], day="20261202",
            now_ms=int(NOW.timestamp() * 1000))["accepted"][0]


def test_run_files_first_message_and_u2_p5_launch(env, monkeypatch, capsys):
    env.repo.write("memory/horizon.md", b"# Horizon fixture\n")
    env.repo.add(["memory/horizon.md"])
    env.repo.commit("A committed horizon fixture\n")
    lead = 'Dan said "' + WORDS + '" and "A quotation with no exact original here."'
    env.db.upsert_doc({"key": "wf:lead", "level": 2, "author": "manager", "kind": "anchor-point",
                       "event_ts": int(NOW.timestamp() * 1000) - 1000,
                       "session": "Manager-Session-351", "title": "Manager lead", "ap": "[ap:LEAD]"},
                      [{"class": "manager", "text": lead}])
    env.db.commit()
    add_turn(env.db, "h:claude:cc-fixture#company",
             text="Acme Project has a restricted-policy requirement.", at=NOW - timedelta(minutes=1))
    calls = fake_seat(monkeypatch)
    assert claims.cmd_claims_run(run_args(env), env.cfg) == 0
    data = json.loads(capsys.readouterr().out.splitlines()[-1])
    run = data["run"]
    folder = Path(env.cfg["state_dir"]) / "claims/runs" / run
    record = runs(env)[0]
    assert record["state"] == "running"
    assert record["session"] == "ses_claims_0001" and record["session_id"] == "ses_claims_0001"
    assert record["since"] == int((NOW - timedelta(days=1)).timestamp() * 1000)
    assert record["until"] == int(NOW.timestamp() * 1000)
    assert sorted(p.name for p in folder.iterdir()) == [
        "candidates", "digest-2026-12-01.md", "digest-2026-12-02.md", "drafts", "helpers",
        "horizon.md", "inventory.md", "l2-leads.md"]
    leads = (folder / "l2-leads.md").read_text()
    assert "Manager lead · [ap:LEAD] · Manager-Session-351 · ref wf:lead" in leads
    assert "✓ " + REF in leads and "✗ not found" in leads
    inventory = (folder / "inventory.md").read_text()
    assert inventory.startswith("# Claims inventory\n")
    assert "## Topics" in inventory
    assert "until replaced" not in inventory  # no claim line yet

    # The U2-P5 launch request: kind, seat settings, run identity and the one store handle.
    call = calls[0]
    assert call["kind"] == "claim-writer" and call["folder"] == folder
    assert call["model"] == "anthropic/claude-opus-5-5"
    assert call["effort"] == "xhigh" and call["context_target"] == 0.6
    assert (call["agent"], call["row"], call["role"]) == (None, None, "worker")
    assert (call["attested_job_start"], call["close_on_done"]) == (True, 1)
    assert call["m1_key"] == f"claims:{run}" and call["title"] == f"Claims {run}"
    assert call["store"] is None and call["room"] is None and call["host"] is None
    assert call["dispatch"] is None and call["check_policy"] is None
    assert call["resolve_backend"] is None and call["env"] is None

    prompt = call["first_message"]("ses_x")
    assert prompt.startswith(f"Run {run}. Your session id is ses_x.\n")
    assert f"Run folder: {folder}" in prompt
    assert "Window: 2026-12-01T12:00:00Z through 2026-12-02T12:00:00Z." in prompt
    assert "quick-ds41ollama-flash" in prompt and "quick-haiku55-high" in prompt
    assert "[ap:U3KYEY]" in prompt
    assert str(claims.stable_entry("scripts/oc.sh", origin=claims.__file__)) in prompt
    assert "mem claim add --run " + run in prompt
    assert "mem claims horizon --run " + run in prompt
    assert "mem claims finish --run " + run in prompt
    assert "a cut-off earlier run's included: never write one again" in prompt
    assert "mem search" in prompt and "mem show" in prompt and "mem verify" in prompt
    digest = next(item for item in record["digests"] if item["company"])
    assert digest["agent"] == "quick-haiku55-high"
    filled = Path(digest["helper_prompt"]).read_text()
    assert digest["path"] in filled and digest["output"] in filled
    assert "‹digest path›" not in filled and "‹output path›" not in filled


def test_run_without_l2_leads_and_missing_horizon(env, monkeypatch, capsys):
    calls = fake_seat(monkeypatch)
    assert claims.cmd_claims_run(run_args(env), env.cfg) == 0
    folder = Path(env.cfg["state_dir"]) / "claims/runs" / runs(env)[0]["run"]
    assert not (folder / "horizon.md").exists()
    assert (folder / "l2-leads.md").read_text() == "No level-2 leads are indexed in this window.\n"
    assert len(calls) == 1
    capsys.readouterr()


def test_run_seat_error_is_exit_three_and_failed_without_retry(env, monkeypatch):
    from oc_backend import SeatError

    calls = fake_seat(monkeypatch, error=SeatError("Quota will not admit this seat."))
    assert claims.cmd_claims_run(run_args(env), env.cfg) == 3
    record = runs(env)[0]
    assert record["state"] == "failed"
    assert record["session"] is None and record["session_id"] is None
    assert record["finished_at"] == int(NOW.timestamp() * 1000)
    assert "Quota" in record["error"]
    assert len(calls) == 1


def test_refused_run_never_writes_prelaunch_session_and_next_run_recovers(env, monkeypatch, capsys):
    from oc_backend import SeatError

    observed = []

    def refused():
        observed.append(runs(env)[0]["session"])

    fake_seat(monkeypatch, error=SeatError("Max quota guard refused launch.\n(nothing started)"),
              before_launch=refused)
    assert claims.cmd_claims_run(run_args(env), env.cfg) == 3
    # The run row is durable as 'starting' with no session before the seat starts.
    assert observed == [None]
    failed = runs(env)[0]
    assert failed["state"] == "failed" and failed["session"] is None

    monkeypatch.setattr(claims, "_now", lambda: NOW + timedelta(days=1))
    calls = fake_seat(monkeypatch)
    assert claims.cmd_claims_run(run_args(env, since=None), env.cfg) == 0
    records = runs(env)
    assert len(records) == 2
    assert records[0]["state"] == "running"
    assert records[0]["session"] == "ses_claims_0001"
    assert records[0]["since"] == int(NOW.timestamp() * 1000)
    assert len(calls) == 1
    capsys.readouterr()


def test_finish_counts_real_batches_and_horizon_receipt(env, monkeypatch, capsys):
    fake_seat(monkeypatch)
    assert claims.cmd_claims_run(run_args(env), env.cfg) == 0
    run = runs(env)[0]["run"]
    capsys.readouterr()
    assert add(env, draft(), draft(quotes=[{"ref": REF, "text": "A bad invented quotation here."}]),
               run=run) == 1
    assert add(env, draft(supersedes=["CLM-20261202-001"]), run=run) == 0
    assert claims.cmd_claims_horizon(Namespace(run=run, json=True), env.cfg) == 0
    horizon = env.repo.head()
    assert claims.cmd_claims_finish(Namespace(run=run, json=True), env.cfg) == 0
    data = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert data["state"] == "finished"
    assert data["finished_at"] == int(NOW.timestamp() * 1000)
    assert data["counts"] == {"written": 2, "refused": 1, "superseded": 1,
                              "topics": ["audits-and-findings"]}
    assert data["horizon_commit"] == horizon
    assert len(data["batches"]) == 2


def test_add_with_a_run_requires_a_running_run(env, capsys):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.create_run("CW-20261202-120000", state="finished", started_at_ms=1000)
        claims_store.update_run("CW-20261202-120000", finished_at_ms=2000)
    with pytest.raises(RunNotRunningError, match="run_not_running"):
        add(env, draft(), run="CW-20261202-120000")
    assert not contents(env)
    with pytest.raises(ValueError, match="claim-writer run not found"):
        add(env, draft(), run="CW-20261209-999999")
    assert not contents(env)
    capsys.readouterr()


def test_finish_refuses_a_run_that_is_not_running(env, capsys):
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.create_run("CW-20261202-120000", state="starting", started_at_ms=1000)
    with pytest.raises(RunNotRunningError, match="run_not_running"):
        claims.cmd_claims_finish(Namespace(run="CW-20261202-120000", json=True), env.cfg)
    assert runs(env)[0]["state"] == "starting"
    capsys.readouterr()


@pytest.mark.parametrize("returncode", [
    pytest.param("INGEST_SUCCESS", id="success"),
    pytest.param("INGEST_UNBUILT_ONLY", id="unbuilt-only"),
    pytest.param("INGEST_LOCK_HELD", id="lock-held"),
    pytest.param("INGEST_FAILED", id="failed"),
    pytest.param(7, id="unknown-nonzero"),
    pytest.param(-15, id="signal"),
])
def test_ingest_uses_only_the_declared_exit_codes(env, monkeypatch, capsys, returncode):
    import oc_mem

    code = getattr(oc_mem, returncode) if isinstance(returncode, str) else returncode
    monkeypatch.setattr(claims, "_ingest", REAL_INGEST)
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return Namespace(returncode=code, stdout="", stderr="")

    monkeypatch.setattr(claims.subprocess, "run", run)
    if code in (oc_mem.INGEST_SUCCESS, oc_mem.INGEST_UNBUILT_ONLY):
        claims._ingest("1,2")
    else:
        with pytest.raises(RuntimeError) as caught:
            claims._ingest("1,2")
        assert str(caught.value) == f"Memory ingest exited {code}: "
    assert calls[0][0] == ["bash", str(claims.REPO / "scripts/oc.sh"), "mem", "ingest",
                           "--levels", "1,2", "--no-embed"]
    assert calls[0][1] == {"capture_output": True, "text": True}
    assert capsys.readouterr().err == ""


def test_post_commit_lock_skip_keeps_add_confirm_and_revoke_successful(env, monkeypatch, capsys):
    """WO-4: a busy refresh cannot turn an emitted, durable claim commit into a failure."""
    import subprocess
    import oc_mem

    monkeypatch.setattr(claims, "_ingest", REAL_INGEST)
    real_run = subprocess.run
    refreshes = []

    def run(command, **kwargs):
        if command[:4] != ["bash", str(claims.REPO / "scripts/oc.sh"), "mem", "ingest"]:
            return real_run(command, **kwargs)
        assert command[4:] == ["--levels", "4", "--no-embed"]
        assert kwargs == {"capture_output": True, "text": True}
        # At the refresh boundary the authoritative row and its Git render already exist.
        row = contents(env)[0]
        assert row["id"] in env.repo.show("memory/claims/audits-and-findings.md")
        refreshes.append((row, env.repo.head()))
        # Deliberately misleading prose: the exit code alone decides the lock skip.
        return subprocess.CompletedProcess(command, oc_mem.INGEST_LOCK_HELD, "fatal failure", "")

    monkeypatch.setattr(claims.subprocess, "run", run)
    assert add(env, draft()) == 0
    addition = capsys.readouterr()
    assert "Claim committed; memory refresh skipped" in addition.err
    added = json.loads(addition.out.splitlines()[-1])
    ident = added["written"][0]["id"]
    assert added["commit"] == refreshes[-1][1]
    assert refreshes[-1][0]["state"] == "active"

    args = Namespace(store=env.db, claim_id=ident, by_turn=REF, json=True, reason="Dan replaced the rule.")
    assert claims.cmd_claim_confirm(args, env.cfg) == 0
    confirmed = capsys.readouterr()
    assert "Claim committed; memory refresh skipped" in confirmed.err
    assert json.loads(confirmed.out)["claim"]["confirmed_at"] == "2026-12-02T12:00:00Z"

    assert claims.cmd_claim_revoke(args, env.cfg) == 0
    revoked = capsys.readouterr()
    assert "Claim committed; memory refresh skipped" in revoked.err
    assert json.loads(revoked.out)["claim"]["state"] == "revoked"
    assert refreshes[-1][0]["state"] == "revoked"
    assert len(refreshes) == 3
    assert len({commit for _row, commit in refreshes}) == 3


@pytest.mark.parametrize("returncode", [2, 7, -15])
def test_post_commit_refresh_still_reports_real_failures(env, monkeypatch, returncode):
    """Only INGEST_LOCK_HELD is informational, never an arbitrary failure or signal."""
    monkeypatch.setattr(claims, "_ingest", REAL_INGEST)
    monkeypatch.setattr(claims.subprocess, "run", lambda *args, **kwargs: Namespace(
        returncode=returncode, stdout="another ingest holds the lock", stderr=""))
    with pytest.raises(RuntimeError, match=f"Memory ingest exited {returncode}:"):
        claims._ingest("4", post_commit=True)


def test_held_ingest_lock_refuses_loudly_and_preserves_anchor(env, monkeypatch, capsys):
    """WO-14: held ingest.lock returns INGEST_LOCK_HELD, making claims._ingest raise RuntimeError,
    and _start_run stop before building digests, writing mem_claim_run_days, or moving newest_finished().
    """
    import contextlib
    import fcntl
    import io
    import subprocess

    import oc_mem

    monkeypatch.setattr(claims, "_ingest", REAL_INGEST)
    state_dir = Path(env.cfg["state_dir"])

    # Seed a prior finished run anchoring Condition 3a's since window.
    anchor_until = int((NOW - timedelta(days=2)).timestamp() * 1000)
    anchor_started = anchor_until - 600_000
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        claims_store.create_run(
            "CW-20261130-120000",
            state="running",
            started_at_ms=anchor_started,
            session_id="ses_prev_finished",
            summary={"since": anchor_until - 86_400_000, "until": anchor_until, "digests": []},
        )
        claims_store.finish_run("CW-20261130-120000", anchor_until)
        anchor_before = claims_store.newest_finished()
    assert anchor_before["run"] == "CW-20261130-120000"

    # Bridge claims._ingest's subprocess.run strictly to real oc_mem.cmd_ingest on tmp_path env.cfg.
    def run_local_ingest(command, **kwargs):
        assert command[:4] == ["bash", str(claims.REPO / "scripts/oc.sh"), "mem", "ingest"]
        out_buf, err_buf = io.StringIO(), io.StringIO()
        ingest_args = Namespace(store=env.db, levels=[1, 2], l6_dock=[], no_embed=True)
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = oc_mem.cmd_ingest(ingest_args, env.cfg)
        return subprocess.CompletedProcess(command, rc, out_buf.getvalue(), err_buf.getvalue())

    monkeypatch.setattr(claims.subprocess, "run", run_local_ingest)
    seat_calls = fake_seat(monkeypatch)

    with (state_dir / "ingest.lock").open("a") as held_lock:
        fcntl.flock(held_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        # (a) Direct claims._ingest("1,2") raises RuntimeError loudly on held ingest.lock.
        with pytest.raises(RuntimeError, match=rf"Memory ingest exited {oc_mem.INGEST_LOCK_HELD}:"):
            claims._ingest("1,2")
        log_rows = [json.loads(line) for line in (state_dir / "ingest.log").read_text(encoding="utf-8").splitlines()]
        assert log_rows[-1]["skipped"] is True
        assert log_rows[-1]["exit_code"] == oc_mem.INGEST_LOCK_HELD

        # (b) _start_run stops with non-zero return, builds zero digests, records zero run days,
        #     launches zero seats, and leaves claims.newest_finished() unchanged.
        rc = claims.cmd_claims_run(run_args(env, since=None), env.cfg)
        assert rc == 1
        assert seat_calls == []
        capsys.readouterr()

    # Verify post-failure state in claims.sqlite3 and run folder.
    with ClaimsStore(env.cfg["claims_db_path"]) as claims_store:
        anchor_after = claims_store.newest_finished()
        assert anchor_after == anchor_before
        all_runs = claims_store.list_runs()
        failed_runs = [row for row in all_runs if row["run"] != "CW-20261130-120000"]
        assert len(failed_runs) == 1
        failed = failed_runs[0]
        assert failed["state"] == "failed" and failed["session"] is None
        assert (failed["error"] or "").startswith(f"Memory ingest exited {oc_mem.INGEST_LOCK_HELD}:")
        assert claims_store.get_run(failed["run"])["days"] == []
        day_count = claims_store.db.execute(
            "SELECT count(*) FROM mem_claim_run_days WHERE run_id=?",
            (failed["run"],),
        ).fetchone()[0]
        assert day_count == 0
    failed_folder = state_dir / "claims/runs" / failed["run"]
    assert list(failed_folder.glob("digest-*.md")) == []
    assert not (failed_folder / "inventory.md").exists()


def test_close_and_notice_hooks_receive_the_documented_arguments():
    closes = []

    def close_session(sid, *, entry_point):
        closes.append((sid, entry_point))
        return {"ok": True, "session": sid}

    assert claims._close_claims_session(
        "ses_1", close_session=close_session) == {
            "ok": True, "session": "ses_1"}
    assert closes == [("ses_1", "claims._close_claims_session")]
    notices = []

    def send_notice(**kwargs):
        notices.append(kwargs)
        return {"ok": True, "message_id": "M-2", "created": True, "key": kwargs["key"]}

    assert claims._send_notice("claims-timed-out:CW-1", "body", send_notice=send_notice) == {
        "ok": True, "message_id": "M-2", "created": True, "key": "claims-timed-out:CW-1"}
    assert notices == [{"key": "claims-timed-out:CW-1", "body": "body", "to": "role:primary"}]


# --------------------------------------------------------------------------- window


@pytest.mark.parametrize(("previous_days", "expected_days"), [(0.2, 1), (3, 3), (10, 7)])
def test_default_window_clamps_to_one_through_seven_days(previous_days, expected_days):
    previous = {"state": "finished", "until": int((NOW - timedelta(days=previous_days)).timestamp() * 1000)}
    since, until = claims._window(None, previous, NOW)
    assert since == int((NOW - timedelta(days=expected_days)).timestamp() * 1000)
    assert until == int(NOW.timestamp() * 1000)
    assert claims._window("7d", previous, NOW)[0] == int((NOW - timedelta(days=7)).timestamp() * 1000)
    with pytest.raises(ValueError, match="--since must be 1d through 7d"):
        claims._window("8d", previous, NOW)


def test_default_window_anchors_on_the_newest_finished_run():
    """Only a finished run anchors _window; starting/failed/running days are covered again."""
    t_4d = int((NOW - timedelta(days=4)).timestamp() * 1000)
    t_3d = int((NOW - timedelta(days=3)).timestamp() * 1000)
    t_2d = int((NOW - timedelta(days=2)).timestamp() * 1000)
    t_1d = int((NOW - timedelta(days=1)).timestamp() * 1000)
    now_ms = int(NOW.timestamp() * 1000)

    assert claims._window(None, [{"state": "failed", "until": t_1d},
                                 {"state": "finished", "until": t_3d}], NOW) == (t_3d, now_ms)
    assert claims._window(None, [{"state": "starting", "until": t_1d},
                                 {"state": "finished", "until": t_3d}], NOW) == (t_3d, now_ms)
    assert claims._window(None, [{"state": "running", "until": t_2d},
                                 {"state": "finished", "until": t_4d}], NOW) == (t_4d, now_ms)
    assert claims._window(None, [{"state": "finished", "until": t_2d},
                                 {"state": "finished", "until": t_4d}], NOW) == (t_2d, now_ms)
    assert claims._window(None, [{"state": "failed", "until": t_3d},
                                 {"state": "starting", "until": t_4d}], NOW) == (t_1d, now_ms)
    assert claims._window(None, None, NOW) == (t_1d, now_ms)
    assert claims._window(None, {"state": "finished", "until": t_2d}, NOW) == (t_2d, now_ms)


# --------------------------------------------------------------------------- Group P restore


def _group_p_catalog(tmp_path):
    """The real Group P declaration (restore marker included) over pytest's private home."""
    from backup import catalog as backup_catalog

    value = json.loads((Path(__file__).resolve().parent.parent / "config/backup.json")
                       .read_text(encoding="utf-8"))
    value.update(home=str(tmp_path / "home"), local_root=str(tmp_path / "vault"),
                 state_dir=str(tmp_path / "backup-state"), library_root=None,
                 decisions_dir=str(tmp_path / "decisions"), stage_reserve_bytes=0)
    value["groups"] = {group: value["groups"][group] for group in ("P", "M")}
    (tmp_path / "home").mkdir(exist_ok=True)
    path = tmp_path / "backup-config.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return backup_catalog.load_catalog(path, Path(value["decisions_dir"]))


def _pack_group_p(catalog, claims_path, vault, zones, name):
    """A real online snapshot, packed under a clean snapshot receipt as the backup engine leaves it."""
    snapshot = vault.sqlite_snapshot(claims_path, "P", catalog, zones["stage"])
    assert snapshot["quick_check"] == "ok"
    staged = Path(snapshot["staged"])
    folder = zones["snapshots"].container / name
    folder.mkdir()
    packed = folder / "P.sqlite3.gz"
    with gzip.open(packed, "wb") as sink:
        sink.write(staged.read_bytes())
    checksum = hashlib.sha256(packed.read_bytes()).hexdigest()
    entry = {"status": "ok", "held_in": name, "mode": "packed", "kind": "sqlite",
             "bytes": staged.stat().st_size,
             "packed": [{"file": packed.name, "sha256": checksum,
                         "bytes": packed.stat().st_size}]}
    (folder / "receipt.json").write_text(json.dumps({
        "groups": {"P": entry}, "checksums": {packed.name: checksum},
        "started_at": "2026-12-11T12:00:00Z"}), encoding="utf-8")
    assert vault.guarded_delete(staged, zones["stage"], catalog) is True
    return name


def test_group_p_restore_rotates_identity_and_level_four_rebuilds(env, tmp_path, monkeypatch):
    """Restored claims.sqlite3 gets a fresh store_id; even a seq that caught up again rebuilds L4."""
    from backup import vault
    from memory import l45_files

    catalog = _group_p_catalog(tmp_path)
    marker = catalog.home / ".local/state/opencode-companion/memory/claims-restore-marker.json"
    declared = catalog.groups["P"].restore
    assert declared["restore_marker"] == (
        ".local/state/opencode-companion/memory/claims-restore-marker.json")
    claims_path = catalog.home / ".local/state/opencode-companion/memory/claims.sqlite3"
    cfg = {**env.cfg, "claims_db_path": str(claims_path)}
    now_ms = int(NOW.timestamp() * 1000)

    def draft(heading):
        return {"topic_title": "Restore checks",
                "topic_header": "The claims a restored copy must reconcile.",
                "claim": {"topic": "restore-checks", "heading": heading, "kind": "rule",
                          "scope": "standing", "said_at": "2026-12-02T12:00:00Z",
                          "quotes": [], "programs": [], "supersedes": []}}

    with ClaimsStore(claims_path) as claims_store:
        seeded = claims_store.add_claims([draft("Claim C before the backup")],
                                         day="20261202", now_ms=now_ms)
        assert [item["state"] for item in seeded["accepted"]] == ["active"]
        claim_c = seeded["accepted"][0]["id"]
        identity_before = claims_store.meta()["store_id"]

    vault.init_vaults(catalog)
    zones = vault.zones(catalog)
    name = _pack_group_p(catalog, claims_path, vault, zones, "20261211T1200Z-6h-claims")

    with ClaimsStore(claims_path) as claims_store:
        added = claims_store.add_claims([draft("Claim D after the backup")],
                                        day="20261202", now_ms=now_ms + 1)
        claim_d = added["accepted"][0]["id"]
        assert claim_d != claim_c and claims_store.meta()["seq"] == 2
        assert claims_store.meta()["store_id"] == identity_before

    args = Namespace(store=env.db, full=False, now_ms=now_ms)
    first = l45_files.ingest_claims(args, cfg)
    assert first["mode"] == "rebuild" and first["documents"] == 2
    watermark = store.get_watermark(env.db, "l4_claims")
    assert watermark["store_id"] == identity_before and watermark["cursor_int"] == 2

    monkeypatch.setattr(vault, "owner_running", lambda *args, **kwargs: [])
    restored = vault.restore_in_place(catalog, "P", name, now=NOW)
    assert restored["quick_check"] == restored["quick_check_in_place"] == "ok"
    assert Path(restored["restore_marker"]) == marker
    pending = json.loads(marker.read_text(encoding="utf-8"))
    assert pending["group"] == "P" and pending["consumed_at"] is None

    with ClaimsStore(claims_path) as claims_store:
        identity_after = claims_store.meta()["store_id"]
        assert identity_after != identity_before
        assert claims_store.meta()["seq"] == 1  # the restored copy holds claim C alone
        assert claims_store.get_claim(claim_d) is None
        revoked = claims_store.revoke_claim(
            claim_c, revoked_at="2026-12-02T13:00:00Z",
            reason="Restored-copy reconciliation check.", now_ms=now_ms + 2)
        assert revoked["state"] == "revoked"
        assert claims_store.meta()["seq"] == 2  # caught back up with the old watermark
    consumed = json.loads(marker.read_text(encoding="utf-8"))
    assert consumed["consumed_at"] is not None
    assert marker.stat().st_mode & 0o777 == 0o600

    second = l45_files.ingest_claims(args, cfg)
    assert second["mode"] == "rebuild"
    docs = {row["key"]: row["adjudication_state"] for row in env.db.execute(
        "SELECT key, adjudication_state FROM docs WHERE level=4")}
    assert docs["claim:" + claim_c] == "revoked"
    assert "claim:" + claim_d not in docs
    watermark = store.get_watermark(env.db, "l4_claims")
    assert watermark["store_id"] == identity_after and watermark["cursor_int"] == 2
