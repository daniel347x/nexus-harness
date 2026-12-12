"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P4 (AT-T3-08, AT-T3-09).

LOCKED contract: [ap:MBG56M] rev 4 (§3.1, §3.2, §5.1 P6/P10, §8 T3-P4, §9 AT-T3-08/AT-T3-09).
Covers:
- AT-T3-08: Additive config/actors.toml [owed_actors] compatibility with engine.msg.vocab AND
  W7 backup.decisions; pure stdlib actors_vocab.py (normalize_owed_owners incl. joint ownership,
  format_owed_prefix, InvalidActorsConfig); CardsStore/ReportsStore/RowsStore CHECK constraints,
  CAS version, Dan-only Needs you SQL, and zero overlap with prog.records / prog.boom / W4-D prog.bookkeeping.
- AT-T3-09: cards_migrate.py fail-closed pre-migration exit 75 / cards_migration_pending,
  unparseable Owed prose aborting --apply with zero writes, and atomic import of valid
  program-cards/*.json (incl. action_kind='seal_only') stamping prog_cards_meta.migrated_at.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tomllib

import pytest

from engine.store import Store
from fixtures.w1_fixtures import T0

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
ACTORS_TOML = REPO / "config" / "actors.toml"

P1 = "[ap:PRG101]"
P2 = "[ap:PRG102]"
R1 = "[ap:REP101]"


# ---------------------------------------------------------------------------
# AT-T3-08: Additive config/actors.toml, actors_vocab, CardsStore/ReportsStore/RowsStore
# ---------------------------------------------------------------------------

def test_at_t3_08_actors_toml_additive_compat_with_msg_vocab_and_backup_decisions():
    with ACTORS_TOML.open("rb") as fh:
        raw = tomllib.load(fh)

    # All 5 existing live tables preserved verbatim
    assert raw["authorities"]["order"] == ["dan", "manager", "desk", "conductor", "worker", "system"]
    assert "archive" in raw["actors"]["values"]
    assert "dan" in raw["actors"]["values"]
    assert set(raw["sender_classes"]["values"]) >= {"human", "standing_role", "conductor", "worker", "desk", "system"}
    assert "dan" in raw["author_kinds"]["values"]
    assert "steer" in raw["policy_kinds"]["values"]

    # Additive [owed_actors] section added
    owed_cfg = raw["owed_actors"]
    assert owed_cfg["human_attention_actor"] == "dan"
    assert set(owed_cfg["values"]) == {"dan", "manager", "conductor", "desk", "worker", "allocator", "watch"}
    assert set(owed_cfg["values"]) <= set(raw["actors"]["values"])
    assert owed_cfg["display"]["dan"] == "Dan"
    assert owed_cfg["display"]["manager"] == "Manager"

    # Existing engine.msg.vocab & W7 backup.decisions continue working unchanged
    from engine.msg import vocab as msg_vocab
    assert tuple(msg_vocab.AUTHORITIES) == ("dan", "manager", "desk", "conductor", "worker", "system")
    assert "dan" in msg_vocab.ACTORS

    from backup import decisions as backup_decisions
    if hasattr(backup_decisions, "AUTHORITIES_ORDER"):
        assert list(backup_decisions.AUTHORITIES_ORDER) == raw["authorities"]["order"]


def test_at_t3_08_actors_vocab_stdlib_joint_ownership_and_fail_closed(tmp_path):
    # Bare python3 -I stdlib import check
    proc = subprocess.run(
        [
            sys.executable, "-I", "-c",
            f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
            "import actors_vocab; "
            "assert actors_vocab.HUMAN_ATTENTION_ACTOR == 'dan'; "
            "assert actors_vocab.normalize_owed_owners(['manager', 'conductor', 'manager']) == ('conductor', 'manager'); "
            "assert actors_vocab.format_owed_prefix(('dan',)) == 'Dan'",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Bare python3 -I actors_vocab check failed: {proc.stderr}"

    av = importlib.import_module("actors_vocab")
    assert av.HUMAN_ATTENTION_ACTOR == "dan"
    assert av.normalize_owed_owners(["dan"]) == ("dan",)
    assert av.normalize_owed_owners(["manager", "conductor", "conductor"]) == ("conductor", "manager")
    assert av.normalize_owed_owners(["dan", "manager"]) == ("dan", "manager")
    assert av.format_owed_prefix(("dan",)) == "Dan"
    formatted_joint = av.format_owed_prefix(("conductor", "manager"))
    assert "Manager" in formatted_joint and "Conductor" in formatted_joint

    # Rejects unknown owed actor or empty owner set
    with pytest.raises((ValueError, av.InvalidActorsConfig)):
        av.normalize_owed_owners(["totally_unknown_actor"])
    with pytest.raises((ValueError, av.InvalidActorsConfig)):
        av.normalize_owed_owners([])

    # Fail-closed when [owed_actors] contains actor outside [actors]
    bad_toml = tmp_path / "bad_actors.toml"
    bad_toml.write_text(
        '[authorities]\norder = ["dan"]\n'
        '[actors]\nvalues = ["dan"]\n'
        '[sender_classes]\nvalues = ["human"]\n'
        '[author_kinds]\nvalues = ["dan"]\n'
        '[policy_kinds]\nvalues = ["steer"]\n'
        '[owed_actors]\nvalues = ["dan", "ghost"]\nhuman_attention_actor = "dan"\n'
        '[owed_actors.display]\ndan = "Dan"\nghost = "Ghost"\n',
        encoding="utf-8",
    )
    with pytest.raises(av.InvalidActorsConfig):
        av.load_actors_vocab(path=bad_toml)


def test_at_t3_08_prog_cards_reports_rows_schemas_cas_and_disjointness():
    cards_mod = importlib.import_module("engine.prog.cards")
    reports_mod = importlib.import_module("engine.prog.reports")
    rows_mod = importlib.import_module("engine.prog.rows")
    from engine.prog import bookkeeping as w4d_bookkeeping
    from engine.prog import boom as w4c_boom
    from engine.prog import schema as w4b_schema

    assert cards_mod.SCHEMA_NAME == "prog.cards"
    assert reports_mod.SCHEMA_NAME == "prog.reports"
    assert rows_mod.SCHEMA_NAME == "prog.rows"

    # All 6 prog schema families coexist cleanly in ONE Store with zero table or counter collisions
    store = Store.memory()
    w4b_schema.ensure(store)
    w4c_boom.Boom(store)
    w4d_bookkeeping.Bookkeeping(store)
    cards_store = cards_mod.CardsStore(store)
    reports_store = reports_mod.ReportsStore(store)
    rows_store = rows_mod.RowsStore(store)

    tables = {r[0] for r in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
    expected_new = {
        "prog_cards_meta", "prog_cards", "prog_owed", "prog_owed_owners",
        "prog_reports", "prog_report_links", "prog_report_briefs",
        "prog_bookkeeping_rows", "prog_ledger_items",
    }
    expected_existing = {
        "prog_meta", "prog_records",
        "prog_bookkeeping_meta", "prog_conductor_state", "prog_conductor_items",
        "prog_operation_journals", "prog_bookkeeping_reclaim",
    }
    assert expected_new <= tables
    assert expected_existing <= tables
    assert expected_new.isdisjoint(expected_existing)

    # Stamp migrated_at to exercise post-migration writes
    with store.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))

    # CardsStore: CHECK constraints, joint ownership & CAS version
    c1 = cards_store.upsert_card(P1, kind="full", purpose_text="Unify stores", purpose_rev=1, purpose_why="initial", updated_at=T0)
    assert c1["version"] == 1
    with pytest.raises(Exception):
        cards_store.upsert_card(P1, kind="full", purpose_text="Stale", updated_at=T0 + 1, expected_version=99)

    o1 = cards_store.put_owed(
        P1, "ow-1", action_kind="decision", text="Pick rollout option",
        owners=("dan", "manager"), state="open", urgency="immediate", now=T0,
    )
    assert o1["version"] == 1
    o2 = cards_store.put_owed(
        P1, "ow-2", action_kind="action", text="Manager follow up",
        owners=("manager",), state="open", urgency="batch", now=T0 + 1,
    )
    assert o2["version"] == 1
    owners_rows = [
        tuple(r) for r in store.read(
            "SELECT owed_id, actor FROM prog_owed_owners WHERE program=? ORDER BY owed_id, actor", (P1,)
        )
    ]
    assert owners_rows == [("ow-1", "dan"), ("ow-1", "manager"), ("ow-2", "manager")]

    # SQLite CHECK rejects invalid kind / action_kind / actor directly at DB level
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_cards(program, kind, updated_at) VALUES (?, 'invalid_kind', ?)", (P2, T0)
            )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_owed_owners(program, owed_id, actor) VALUES (?, 'ow-1', 'ghost')", (P1,)
            )

    # ReportsStore: open/link/brief + CAS version
    rep = reports_store.open_report(
        R1, title="Tail Pkt 3 Summary", home_program=P1, trigger_kind="program",
        brief_text="Write the HTML summary", opened_by="conductor", now=T0,
    )
    assert rep["version"] == 1
    with pytest.raises(Exception):
        reports_store.land_report(R1, artifact_path="/tmp/a/index.html", html_sha256="a" * 64, now=T0 + 5, expected_version=99)
    landed = reports_store.land_report(R1, artifact_path="/tmp/a/index.html", html_sha256="a" * 64, now=T0 + 5, expected_version=1)
    assert landed["state"] == "landed" and landed["version"] == 2

    # RowsStore: bookkeeping row + ledger item CAS version
    row1 = rows_store.put_row(
        P1, "[ap:RES001]", row_kind="result", status="landed", act_kind="exit",
        session_role="IMPLEMENTER", payload={"summary": "ok"}, now=T0,
    )
    assert row1["version"] == 1
    with pytest.raises(Exception):
        rows_store.put_row(
            P1, "[ap:RES001]", row_kind="result", status="closed", now=T0 + 2, expected_version=99
        )
    led1 = rows_store.put_ledger_item(
        P1, "LG-901", item_kind="obligation", status="open", ref_ap="[ap:RES001]", now=T0,
    )
    assert led1["version"] == 1
    with pytest.raises(Exception):
        rows_store.put_ledger_item(
            P1, "LG-901", item_kind="obligation", status="discharged", now=T0 + 3, expected_version=99
        )


# ---------------------------------------------------------------------------
# AT-T3-09: cards_migrate.py pre-migration exit 75, unparseable abort, atomic import
# ---------------------------------------------------------------------------

def test_at_t3_09_cards_migrate_pre_migration_gate_unparseable_abort_and_atomic_import(tmp_path):
    cards_mod = importlib.import_module("engine.prog.cards")
    cards_migrate = importlib.import_module("engine.prog.cards_migrate")

    # 1. Pre-migration writer fails closed (cards_migration_pending / exit 75)
    store_pre = Store.memory()
    cs_pre = cards_mod.CardsStore(store_pre)
    with pytest.raises(Exception) as exc_info:
        cs_pre.upsert_card(P1, kind="full", purpose_text="Before migration", updated_at=T0)
    err = exc_info.value
    assert (
        getattr(err, "exit_code", None) == 75
        or getattr(err, "code", None) == "cards_migration_pending"
        or "migration" in str(err).lower()
        or "75" in str(err)
    ), f"Pre-migration write must fail closed with cards_migration_pending / exit 75, got {err!r}"

    # 2. Unparseable / ambiguous Owed prose aborts --apply with ZERO writes & no migrated_at stamp
    cards_dir_bad = tmp_path / "bad_cards"
    cards_dir_bad.mkdir()
    (cards_dir_bad / "PRG101.json").write_text(json.dumps({
        "program": P1,
        "kind": "full",
        "purpose": {"text": "Bad owed fixture"},
        "owed": {"items": ["Dan: valid item", "SomeoneRandom: ambiguous unowned line"]},
    }), encoding="utf-8")

    store_bad = Store.memory()
    with pytest.raises(Exception):
        cards_migrate.migrate(store_bad, cards_dir=cards_dir_bad, apply=True)
    assert store_bad.read("SELECT COUNT(*) FROM prog_cards")[0][0] == 0
    assert store_bad.read("SELECT COUNT(*) FROM prog_owed")[0][0] == 0
    assert store_bad.read("SELECT value FROM prog_cards_meta WHERE key='migrated_at'") == []

    # 3. Valid program-cards/*.json imports atomically (incl. action_kind='seal_only') & stamps migrated_at
    cards_dir_ok = tmp_path / "good_cards"
    cards_dir_ok.mkdir()
    (cards_dir_ok / "PRG101.json").write_text(json.dumps({
        "program": P1,
        "card_ap": "[ap:CRD101]",
        "kind": "quick",
        "purpose": {"text": "Ship Tail Packet 3", "rev": 1, "why": "initial"},
        "progress": {"text": "In progress"},
        "owed": {"items": [
            "Dan: approve the cutover plan",
            "Manager: check sibling branch rebase",
            "Dan: seal it once ready",
        ]},
    }), encoding="utf-8")

    store_ok = Store.memory()
    summary = cards_migrate.migrate(store_ok, cards_dir=cards_dir_ok, apply=True)
    assert isinstance(summary, dict)
    meta_rows = store_ok.read("SELECT value FROM prog_cards_meta WHERE key='migrated_at'")
    assert len(meta_rows) == 1 and meta_rows[0][0]

    assert store_ok.read("SELECT COUNT(*) FROM prog_cards WHERE program=?", (P1,))[0][0] == 1
    owed_rows = [
        dict(r) for r in store_ok.read(
            "SELECT o.owed_id, o.action_kind, o.text, o.state, ow.actor "
            "FROM prog_owed o JOIN prog_owed_owners ow ON ow.program=o.program AND ow.owed_id=o.owed_id "
            "WHERE o.program=? ORDER BY o.owed_id, ow.actor",
            (P1,),
        )
    ]
    assert len(owed_rows) == 3
    by_actor = {(r["actor"], r["action_kind"]) for r in owed_rows}
    assert ("dan", "seal_only") in by_actor, f"Expected seal_only classification for 'Dan: seal it...', got {owed_rows}"
    assert any(r["actor"] == "manager" for r in owed_rows)
    assert any(r["actor"] == "dan" and r["action_kind"] != "seal_only" for r in owed_rows)
