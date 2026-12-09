"""Range 2 local scheduler and additive CLI proofs; no real service or session is used."""
from dataclasses import asdict
import importlib
import json

import pytest

from engine.desk import Desk, CutoverNotLive, CutoverBlocked, sweep
from engine.seats import queue
from test_engine_desk import desk, ruling_payload, seed_run, issue, raw_delivery, NOW, RUN, SESSION


def live(desk):
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=1, text_value='live' WHERE key='cutover_state'")


@pytest.mark.parametrize("value,text", [(0, "pre_cutover"), (0, "live"), (2, "live"), (1, "importing")])
def test_sweep_exact_protocol_does_nothing_before_live(desk, value, text):
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=?, text_value=? WHERE key='cutover_state'", (value, text))
    before = [tuple(r) for r in desk.store.read("SELECT * FROM desk_counters")]
    with pytest.raises(CutoverNotLive):
        sweep(desk.store, spawn_fn=lambda *a: pytest.fail("Pre-cutover spawn."))
    assert [tuple(r) for r in desk.store.read("SELECT * FROM desk_counters")] == before


@pytest.mark.parametrize("state,dispatch,legacy,retry,due,expected", [
    ("pending", None, 0, 0, None, 1), ("pending", "m", 0, 0, None, 0),
    ("failed", None, 0, 0, NOW, 1), ("failed", None, 0, 2, NOW-1, 1),
    ("failed", None, 0, 3, NOW, 0), ("failed", None, 0, 2, None, 0),
    ("failed", None, 0, 0, NOW+1, 0), ("failed", "m", 0, 0, NOW, 0),
    ("pending", None, 1, 0, None, 0), ("uncertain", "m", 1, 0, None, 0),
    ("claimed", None, 0, 0, None, 1), ("dispatched", "m", 0, 0, None, 1),
    ("uncertain", "m", 0, 0, None, 1),
])
def test_exact_work_predicates_and_exhausted_retries_never_respawn(desk, ruling_payload,
        state, dispatch, legacy, retry, due, expected):
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload)
    live(desk)
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_deliveries SET state=?, dispatched_message_id=?, legacy_imported=?, retry_count=?,"
                   " next_retry_at_ms=?, claim_pid=99999999, claim_start_ticks='dead'",
                   (state, dispatch, legacy, retry, due))
    spawned = []
    for _ in range(2):
        report = sweep(desk.store, spawn_fn=lambda *a: spawned.append(a), proc_alive_fn=lambda *a: False, now_ms=NOW)
        assert len(report.spawned) == expected
    assert len(spawned) == 2*expected
    if expected:
        unit, argv = spawned[0]
        assert unit.startswith("oc-desk-deliver-")
        assert argv[-3:] == ["desk", "deliver", d["delivery_key"]]
    assert desk.store.read("SELECT value FROM desk_counters WHERE key='sweep_heartbeat'")[0][0] == NOW


@pytest.mark.parametrize("proof,token,run,stamp", [
    ("accepted", "token", RUN, True), ("accepted", "wrong", RUN, False),
    ("accepted", "token", "other-run", False), ("claimed", "token", RUN, False),
    ("released", "token", RUN, False), ("unknown", "token", RUN, False),
    ("withdrawn", "token", RUN, False),
])
def test_offer_transfer_matches_all_four_ownership_fields(desk, proof, token, run, stamp):
    seed_run(desk, offer={"role": "inbox", "batch": "B0001", "token": "token"})
    with queue.edit(desk.store, "inbox") as doc:
        doc["batches"]["B0001"] = {"state": "done", "created_at": NOW/1000,
                                   "desk": {"state": proof, "token": token, "run": run}}
    live(desk)
    sweep(desk.store, spawn_fn=lambda *a: None, proc_alive_fn=lambda *a: True, now_ms=NOW)
    row = desk.store.read("SELECT * FROM desk_runs WHERE run_id=?", (RUN,))[0]
    assert (row["offer_accepted_at_ms"] is not None) == stamp
    expected = "withdrawn" if proof in ("released", "unknown", "withdrawn") and token == "token" and run == RUN else "running" if stamp else "starting"
    assert row["state"] == expected


def test_live_claim_stuck_alert_is_once_without_network_or_duplicate_send(desk, ruling_payload, monkeypatch):
    import engine.door
    import oc_steer
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload, standing=True)
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_deliveries SET state='claimed', claimed_at_ms=?", (NOW-3_300_001,))
    live(desk)
    monkeypatch.setattr(engine.door.Door, "receipt", lambda *a: pytest.fail("Serial Door receipt in sweep."))
    monkeypatch.setattr(oc_steer, "run", lambda *a: pytest.fail("Serial steer in sweep."))
    calls = []
    for _ in range(2):
        report = sweep(desk.store, spawn_fn=lambda *a: pytest.fail("Live claim was duplicated."),
            proc_alive_fn=lambda *a: True, standing_fn=lambda *a: calls.append(a), now_ms=NOW)
        assert report.stuck == [d["delivery_key"]]
    assert len(calls) == 1


def test_finish_notice_and_explain_progress_and_abandoned_work(desk, ruling_payload):
    seed_run(desk)
    issue(desk, ruling_payload, outcome="to-dan")
    desk.finish_run(RUN, enroll_explain=True, card_notice_payload={"message_text": "A card is waiting."}, now_ms=NOW)
    seed_run(desk, run_id="DK-abandoned", state="running", offer_accepted_at_ms=NOW)
    live(desk)
    spawned, calls = [], []
    report = sweep(desk.store, spawn_fn=lambda *a: spawned.append(a), standing_fn=lambda *a: calls.append(a),
        proc_alive_fn=lambda *a: False, meta_reader=lambda sid: {"state": "ended"}, now_ms=NOW)
    assert report.abandoned == ["DK-abandoned"]
    assert any(a[-1][-2:] == ["desk", "explain"] for a in spawned)
    assert any(a[-1][-1] == "notice:" + RUN for a in spawned)
    assert desk.store.read("SELECT accepted, ruling_id FROM desk_run_items WHERE run_id='DK-abandoned'")[0][0] == 1
    assert len(calls) == 1


def test_additive_cli_parses_gates_and_preserves_old_handler_dispatch(desk, monkeypatch):
    import oc_desk
    monkeypatch.setattr(oc_desk.config, "load", lambda: {"fixture": True})
    received = []
    monkeypatch.setattr(oc_desk, "cmd_rule", lambda args, cfg: received.append(("rule", args.run)) or 17)
    assert oc_desk.main(["rule", "--run", "fixture-run", "--file", "fixture.yaml"]) == 17
    monkeypatch.setattr(oc_desk, "cmd_sweep", lambda *a: (_ for _ in ()).throw(CutoverNotLive("Not live.")))
    assert oc_desk.main(["sweep", "--json"]) == 75
    monkeypatch.setattr(oc_desk, "cmd_import_legacy", lambda *a: (_ for _ in ()).throw(CutoverBlocked("Writer active.")))
    assert oc_desk.main(["import-legacy", "--flip", "--json"]) == 1
    args = oc_desk.build_parser().parse_args(["import-legacy", "--dry-run", "--json"])
    assert args.dry_run and not args.flip and args.json
    assert received == [("rule", "fixture-run")]
    # D-2, not this range, owns the new deliver implementation.
    assert not hasattr(oc_desk, "cmd_deliver")


def test_import_cli_uses_existing_manager_terminal_gate(desk, monkeypatch, capsys):
    import oc_desk
    import engine.store
    args = oc_desk.build_parser().parse_args(["import-legacy", "--dry-run", "--json"])
    monkeypatch.setattr(engine.store.Store, "open", lambda *a: pytest.fail("Unauthorized caller opened the Store."))
    assert oc_desk.cmd_import_legacy(args, {}, caller_details=lambda: {"category": "desk"}) == 1
    assert "caller category desk" in capsys.readouterr().err


def test_actual_additive_sweep_handler_maps_protocol_refusal_to_75(desk, monkeypatch):
    from contextlib import contextmanager
    import oc_desk
    @contextmanager
    def opened():
        yield desk
    monkeypatch.setattr(Desk, "open", lambda *a: opened())
    monkeypatch.setattr(oc_desk.config, "load", lambda: {})
    assert oc_desk.main(["sweep", "--json"]) == 75


def test_authorized_import_handler_uses_the_engine_connection_owner(monkeypatch, capsys):
    import oc_desk
    from engine.desk.migrate import ImportSummary
    owner = importlib.import_module("engine.desk.migrate")
    seen = []
    def imported(cfg, **kwargs):
        seen.append((cfg, kwargs))
        return ImportSummary(dry_run=True)
    monkeypatch.setattr(owner, "import_from_path", imported)
    args = oc_desk.build_parser().parse_args(["import-legacy", "--dry-run", "--json"])
    assert oc_desk.cmd_import_legacy(args, {"fixture": True},
        caller_details=lambda: {"category": "manager"}) == 0
    assert seen == [({"fixture": True}, {"flip": False, "dry_run": True})]
    assert json.loads(capsys.readouterr().out)["dry_run"]


def test_import_connection_adapter_opens_only_the_shared_store(desk, monkeypatch):
    from contextlib import contextmanager
    import engine.store
    from engine.desk.migrate import ImportSummary
    owner = importlib.import_module("engine.desk.migrate")
    seen = []
    @contextmanager
    def opened():
        yield desk.store
    monkeypatch.setattr(engine.store.Store, "reader", lambda *a: opened())
    def imported(store, cfg, **kwargs):
        assert store is desk.store
        seen.append(kwargs)
        return ImportSummary(dry_run=True)
    monkeypatch.setattr(owner, "import_legacy", imported)
    assert owner.import_from_path({}, dry_run=True).dry_run
    assert seen == [{"flip": False, "dry_run": True}]


def test_new_exports_preserve_every_producer_exception_and_core_symbol():
    import engine.desk as package
    from engine.desk import store, schema
    for name in ("Desk", "OfferWithdrawn", "DeliveryFenced", "CutoverNotLive", "CutoverBlocked",
                 "ruling_to_dict", "canonical_l5_payload_sha256", "seq_chain_hash", "VALIDITY_SQL"):
        assert getattr(package, name) is getattr(store, name)
    for name in ("DESK_SCHEMA", "PROTOCOL_VERSION", "SCHEMA_NAME", "ensure"):
        assert getattr(package, name) is getattr(schema, name)


def test_all_old_live_handlers_match_producer_and_diagrams_match_reconciled_main():
    import ast
    from pathlib import Path
    import subprocess
    root = Path(__file__).resolve().parent.parent
    base = "d2b2161eb8f844a1afe7923aa5fd805a7a3616fb"
    old = subprocess.run(["git", "show", base + ":scripts/oc_desk.py"], cwd=root, capture_output=True,
                         text=True, check=True, timeout=30).stdout
    new = (root / "scripts/oc_desk.py").read_text()
    names = ("cmd_run", "cmd_rule", "cmd_finish", "cmd_fate", "cmd_explain", "cmd_cards", "cmd_settled",
             "cmd_history", "cmd_mode", "cmd_status", "cmd_ask_proxy", "cmd_deliver_request",
             "cmd_resolve_delivery", "cmd_conversation")
    def bodies(source):
        return {n.name: ast.get_source_segment(source, n) for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name in names}
    assert len(bodies(old)) == len(names) and bodies(old) == bodies(new)
    # D1-G5 inherits upstream diagrams; only a D-1 change relative to reconciled main is forbidden.
    diagram_base = "244ee68ee4b9d8cb087d2cce20d659a97547373e"
    changed = subprocess.run(["git", "diff", "--name-only", diagram_base, "--", "docs/architecture"], cwd=root,
                             capture_output=True, text=True, check=True, timeout=30).stdout
    assert changed == ""
