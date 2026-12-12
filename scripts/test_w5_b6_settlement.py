"""W5-B.6 · Batch 9 Delta 2 — Desk / Mail / Docket / Prog atomic settlement.

Every test opens a private store under ``tmp_path`` and drives the real schemas; no live store, no native transport.
The proofs cover the W3-A D-n ruling identity, the dual instruction validity gate, full-fate Mail withdrawal with
and without a docket, the C13 manual ruling refusal and its post-update Desk mirror, the seven CHECK-safe closings
with Dan > Manager > Desk rank and idempotency, and the atomic seal convergence across Prog, Mail and Docket.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.desk import Desk, mirror_mail
from engine.desk.store import _ruling_id_from_mail, delivery_valid
from engine.dk import Docket
from engine.msg import Mail
from engine.msg.store import adapt_desk_valid
from engine.msg.worker import MailWorker
from engine.store import FILE_NAME, Store, WriteRefused

PROGRAM = "[ap:W5B6S]"
T0 = 1_796_000_000.0
RULING = "DR-20261212-0001"


class _Clock:
    def __init__(self, now: float = T0):
        self.now = now

    def __call__(self) -> float:
        return self.now


class _World:
    """One private engine store with Desk, Mail and Docket over it — all real schemas, no source feeds."""

    def __init__(self, tmp_path: Path):
        root = tmp_path / "store"
        root.mkdir(parents=True, exist_ok=True)
        self.clock = _Clock()
        self.store = Store.open(root / FILE_NAME)
        self.desk = Desk(self.store)
        Mail.ensure(self.store)
        Docket.ensure(self.store)
        self.mail = Mail(self.store, clock=self.clock)
        self.mail.desk_valid = adapt_desk_valid(self.store, delivery_valid)
        self.docket = Docket(self.store, mail=self.mail, desk=self.desk, clock=self.clock)
        self.mail.instruction_valid = self.docket.instruction_valid
        self.desk.mail = self.mail
        self._seq = 0

    def close(self) -> None:
        self.store.close()

    # -- seeding ------------------------------------------------------------
    def decision(self, key: str = "A settlement question") -> str:
        return self.docket.open(asker=f"program:{PROGRAM}", decider="desk", program=PROGRAM,
                                key=key, now=self.clock())["id"]

    def answer(self, did: str) -> dict:
        return self.docket.answer(did, authority="manager", body="The Manager's instruction.", now=self.clock())

    def ruling(self, rid: str = RULING, *, decision: str | None = None, state: str = "active",
               outcome: str = "settled", actor: str = "desk", delivery_state: str = "pending",
               program: str | None = PROGRAM) -> str:
        self._seq += 1
        with self.store.write("desk") as tx:
            tx.execute(
                "INSERT OR IGNORE INTO desk_runs (run_id, state, started_at_ms) VALUES ('DK-W5B6', 'finished', ?)",
                (int(T0 * 1000),))
            tx.execute(
                "INSERT INTO desk_rulings (ruling_id, run_id, item_ref, program_ap, outcome, state,"
                " authority_rev, authority_actor, written_by, written_at_ms, written_day, delivery_key,"
                " delivery_state, decision_id, legacy_imported, updated_seq, updated_at_ms)"
                " VALUES (?,?,?,?,?,?,1,?,?,?,?,?,?,?,0,?,?)",
                (rid, "DK-W5B6", rid, program, outcome, state, actor, "desk", int(T0 * 1000),
                 "2026-12-12", "ruling:" + rid, delivery_state, decision, 1_000_000 + self._seq,
                 int(T0 * 1000)))
        return rid

    def message(self, *, about: str | None = None, key: str | None = None, sender: str = "desk",
                kind: str = "ruling", about_rev: int | None = 1, recipient: str | None = None,
                program: str | None = PROGRAM, body: str = "A Desk ruling.") -> dict:
        return self.mail.send(
            key=key or f"desk:ruling:{about}", kind=kind, sender=sender, recipient=recipient or f"program:{PROGRAM}",
            program=program, body=body, authority="desk" if sender == "desk" else "manager",
            sender_actor=sender if sender in ("desk", "manager", "dan", "engine", "system") else "desk",
            sender_class="standing_role" if sender != "system" else "system",
            author_kind="desk_ruling" if kind == "ruling" else "system_notice",
            about=about, about_rev=about_rev if kind == "ruling" else None, wake_landed=False)

    def state(self, table: str, where: str, args: tuple):
        rows = self.store.read(f"SELECT * FROM {table} WHERE {where}", args)
        return dict(rows[0])

    def count(self, sql: str, args: tuple = ()) -> int:
        return int(self.store.read(sql, args)[0][0])


@pytest.fixture
def world(tmp_path):
    value = _World(tmp_path)
    try:
        yield value
    finally:
        value.close()


def test_ruling_identity_and_adapt_desk_valid(world):
    assert _ruling_id_from_mail("DR-1", None) == "DR-1"
    assert _ruling_id_from_mail("D-7", "desk:ruling:DR-9") == "DR-9"
    assert _ruling_id_from_mail("D-7", None) is None
    assert _ruling_id_from_mail(None, None) is None
    world.ruling("DR-1", state="active")
    check = adapt_desk_valid(world.store, delivery_valid)
    assert check({"about": "D-7", "key": "desk:ruling:DR-1"}) is True
    assert check({"about": "DR-1", "key": "desk:ruling:DR-1"}) is True
    with world.store.write("desk") as tx:
        tx.execute("UPDATE desk_rulings SET state='overruled' WHERE ruling_id='DR-1'")
    assert check({"about": "D-7", "key": "desk:ruling:DR-1"}) is False


def test_direct_desk_fate_preserves_dans_higher_authority(world):
    world.ruling("DR-DAN", actor="dan", state="confirmed")
    with pytest.raises(PermissionError, match="cannot override a Dan ruling"):
        world.desk.record_fate("DR-DAN", "overrule", actor_kind="manager")
    assert world.state("desk_rulings", "ruling_id=?", ("DR-DAN",))["authority_actor"] == "dan"
    assert world.count("SELECT COUNT(*) FROM desk_ruling_fates") == 0


def test_dual_instruction_and_desk_validity_for_w3a_carrier(world):
    did = world.decision()
    world.answer(did)
    world.ruling("DR-1", decision=did, state="active")
    carrier = world.message(about=did, key="desk:ruling:DR-1", about_rev=1)
    worker = MailWorker(world.store, "opencode", mail=world.mail, clock=world.clock)
    with world.store.write("msg") as tx:
        assert worker._check_validity(dict(carrier), T0, tx=tx) == ("ok", None)
    # The Desk half alone rejects an overruled ruling even when the docket revision is still effective.
    with world.store.write("desk") as tx:
        tx.execute("UPDATE desk_rulings SET state='overruled' WHERE ruling_id='DR-1'")
    with world.store.write("msg") as tx:
        status, reason = worker._check_validity(dict(carrier), T0, tx=tx)
    assert status == "invalid_withdraw" and reason != "validity_error"
    # The docket half alone rejects a moot decision even while the ruling row still looks active.
    with world.store.write("desk") as tx:
        tx.execute("UPDATE desk_rulings SET state='active' WHERE ruling_id='DR-1'")
    world.docket.close(did, closing="moot", by="dan", why="no longer needed", now=T0)
    with world.store.write("msg") as tx:
        assert worker._check_validity(dict(carrier), T0, tx=tx)[0] == "invalid_withdraw"


def test_instruction_valid_rejects_every_dead_closing(world):
    cases = {"withdrawn": ("withdrawn", "withdrawn"), "wiped": ("closed", "wiped"),
             "program_sealed": ("closed", "program_sealed"), "moot": ("closed", "moot")}
    for name, (state, closing) in cases.items():
        did = world.decision(name)
        world.answer(did)
        msg = {"about": did, "kind": "ruling", "about_rev": 1}
        with world.store.write("dk") as tx:
            assert world.docket.instruction_valid(tx, msg) == (True, None)
            tx.execute("UPDATE dk_decisions SET state=?, closing=?, closed_at=? WHERE id=?",
                       (state, closing, T0, did))
            assert world.docket.instruction_valid(tx, msg)[0] is False
    did = world.decision("open still fine")
    world.answer(did)
    with world.store.write("dk") as tx:
        assert world.docket.instruction_valid(tx, {"about": did, "kind": "ruling", "about_rev": 1}) == (True, None)


def test_withdraw_c13_refusal_and_post_update_mirror(world):
    did = world.decision()
    world.ruling("DR-1", decision=did, state="active")
    live = world.message(about="DR-1")
    with pytest.raises(WriteRefused, match="room decide close"):
        world.mail.withdraw(live["id"], by="dan", why="plain withdraw")
    # A Desk carrier with no ruling row but an open decision is refused the same way.
    bare = world.message(about=did, key="desk:ruleless:1")
    with pytest.raises(WriteRefused, match="D-1"):
        world.mail.withdraw(bare["id"], by="dan", why="plain withdraw")
    # An already-settled ruling with no open decision withdraws normally and its post-UPDATE row mirrors once.
    world.ruling("DR-2", decision=None, state="overruled", delivery_state="pending")
    settled = world.message(about="DR-2")
    world.mail.desk_mirror = mirror_mail
    updated = world.mail.withdraw(settled["id"], by="dan", why="stale carrier")
    assert updated["state"] == "withdrawn"
    row = world.state("desk_rulings", "ruling_id=?", ("DR-2",))
    assert row["delivery_state"] == "superseded"
    # The same withdraw with mirror_desk=False leaves the Desk row alone.
    world.ruling("DR-3", decision=None, state="overruled", delivery_state="pending")
    other = world.message(about="DR-3", key="desk:ruling:DR-3")
    world.mail.withdraw(other["id"], by="dan", why="closed elsewhere", mirror_desk=False)
    assert world.state("desk_rulings", "ruling_id=?", ("DR-3",))["delivery_state"] == "pending"


def test_withdraw_opens_msg_desk_upfront(world):
    world.ruling("DR-3", state="overruled", delivery_state="pending")
    row = world.message(about="DR-3")
    world.mail.desk_mirror = mirror_mail
    seen: list[frozenset[str]] = []

    real = world.mail.desk_mirror

    def mirror(tx, message, attempt=None):
        seen.append(tx.modules)
        return real(tx, message, attempt)

    world.mail.desk_mirror = mirror
    world.mail.withdraw(row["id"], by="dan", why="closed elsewhere")
    assert seen and seen[0] == frozenset({"msg", "desk"})
    assert world.state("desk_rulings", "ruling_id=?", ("DR-3",))["delivery_state"] == "superseded"


def test_record_fate_full_fate_without_docket(world):
    world.ruling("DR-4", decision=None, state="active", delivery_state="pending")
    pending = world.message(about="DR-4")
    held = world.message(about="DR-4", key="desk:ruling:DR-4:held")
    with world.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='held' WHERE id=?", (held["id"],))
    world.desk.record_fate("DR-4", "overrule", actor_kind="dan", note="A fixture fate")
    assert world.state("desk_rulings", "ruling_id=?", ("DR-4",))["state"] == "overruled"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-4",))["delivery_state"] == "superseded"
    assert world.state("msg_messages", "id=?", (pending["id"],))["state"] == "withdrawn"
    assert world.state("msg_messages", "id=?", (held["id"],))["state"] == "withdrawn"
    fate = world.state("desk_ruling_fates", "ruling_id=?", ("DR-4",))
    assert (fate["command"], fate["new_state"], fate["actor_kind"]) == ("overrule", "overruled", "dan")


def test_record_fate_never_withdraws_a_pending_manager_instruction(world):
    did = world.decision()
    world.ruling("DR-card-w", decision=did, state="active", outcome="to-manager")
    answer = world.docket.answer(did, authority="manager", body="The standing answer.")
    assert answer["about_rev"] == 1 and not answer["fenced"]
    assert world.state("msg_messages", "id=?", (answer["message"]["id"],))["state"] == "pending"
    world.desk.record_fate("DR-card-w", "overrule", actor_kind="dan", docket=world.docket, mail=world.mail)
    assert world.state("msg_messages", "id=?", (answer["message"]["id"],))["state"] == "pending"
    assert world.docket.effective(did)["about_rev"] == 1


def test_answer_closes_a_card_and_withdraws_its_carrier(world):
    did = world.decision()
    world.ruling("DR-card2", decision=did, state="active", outcome="to-manager", delivery_state="pending")
    carrier = world.message(about="DR-card2", key="desk:ruling:DR-card2")
    bare_desk = Desk(world.store)
    docket = Docket(world.store, mail=world.mail, desk=bare_desk, clock=world.clock)
    answer = docket.answer(did, authority="manager", body="The Manager answers the card.")
    assert answer["about_rev"] == 1 and not answer["fenced"]
    assert world.state("desk_rulings", "ruling_id=?", ("DR-card2",))["state"] == "answered"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-card2",))["delivery_state"] == "superseded"
    assert world.state("msg_messages", "id=?", (carrier["id"],))["state"] == "withdrawn"
    assert world.state("msg_messages", "id=?", (answer["message"]["id"],))["state"] == "pending"


def test_close_moot_on_dn_settles_active_and_confirmed_atomically(world):
    for state in ("active", "confirmed"):
        did = world.decision(f"moot {state}")
        world.ruling(f"DR-{state}", decision=did, state=state, delivery_state="pending")
        pending = world.message(about=did, key=f"desk:ruling:DR-{state}", about_rev=1)
        held = world.message(about=f"DR-{state}", key=f"desk:ruling:DR-{state}:held")
        with world.store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='held' WHERE id=?", (held["id"],))
        result = world.docket.close(did, closing="moot", by="dan", why="The question was moot.", now=T0)
        assert result["state"] == "closed" and result["closing"] == "moot"
        ruling = world.state("desk_rulings", "ruling_id=?", (f"DR-{state}",))
        assert (ruling["state"], ruling["delivery_state"], ruling["authority_actor"]) == (
            "overruled", "superseded", "dan")
        assert world.state("msg_messages", "id=?", (pending["id"],))["state"] == "withdrawn"
        assert world.state("msg_messages", "id=?", (held["id"],))["state"] == "withdrawn"
        fate = world.state("desk_ruling_fates", "ruling_id=?", (f"DR-{state}",))
        assert (fate["command"], fate["new_state"], fate["actor_kind"]) == ("overrule", "overruled", "dan")


def test_close_dr_target_and_legacy_without_decision(world):
    did = world.decision()
    world.ruling("DR-5", decision=did, state="active", delivery_state="pending")
    world.message(about="DR-5")
    result = world.docket.close("DR-5", closing="moot", by="dan", why="Moot by DR id", now=T0)
    assert result["id"] == did and result["closing"] == "moot"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-5",))["state"] == "overruled"
    # A legacy DR- row with no decision settles its desk row and its Mail and no decision row at all.
    world.ruling("DR-6", decision=None, state="active", delivery_state="pending")
    legacy = world.message(about="DR-6")
    before = world.count("SELECT COUNT(*) FROM dk_decisions")
    legacy_result = world.docket.close("DR-6", closing="moot", by="dan", why="Legacy moot", now=T0)
    assert legacy_result["id"] == "DR-6" and legacy_result["decision"] is None
    assert world.count("SELECT COUNT(*) FROM dk_decisions") == before
    assert world.state("desk_rulings", "ruling_id=?", ("DR-6",))["state"] == "overruled"
    assert world.state("msg_messages", "id=?", (legacy["id"],))["state"] == "withdrawn"


def test_close_total_closings_are_check_safe(world):
    expected = {"moot": ("overrule", "overruled"), "withdrawn": ("overrule", "overruled"),
                "wiped": ("wipe", "wiped"), "applied": ("close", "answered"),
                "delivered": ("close", "answered"), "answered": ("close", "answered")}
    for closing, (command, new_state) in expected.items():
        did = world.decision(f"total {closing}")
        world.ruling(f"DR-{closing}", decision=did, state="active")
        world.docket.close(did, closing=closing, by="dan", why="A close", now=T0)
        ruling = world.state("desk_rulings", "ruling_id=?", (f"DR-{closing}",))
        assert (ruling["state"], ruling["authority_actor"]) == (new_state, "dan")
        fate = world.state("desk_ruling_fates", "ruling_id=?", (f"DR-{closing}",))
        assert (fate["command"], fate["new_state"], fate["actor_kind"]) == (command, new_state, "dan")
    # program_sealed preserves the ruling state and fate and only supersedes a non-card delivery.
    did = world.decision("sealed")
    world.ruling("DR-seal", decision=did, state="active", delivery_state="pending")
    world.message(about=did, key="desk:ruling:DR-seal")
    world.docket.close(did, closing="program_sealed", by="engine", auto=True, now=T0)
    ruling = world.state("desk_rulings", "ruling_id=?", ("DR-seal",))
    assert (ruling["state"], ruling["delivery_state"]) == ("active", "superseded")
    assert world.count("SELECT COUNT(*) FROM desk_ruling_fates WHERE ruling_id='DR-seal'") == 0


def test_close_rank_and_engine_guard(world):
    from engine.msg.vocab import UnauthorizedAction
    for actor in ("manager", "dan", "legacy_fate"):
        did = world.decision(f"rank desk {actor}")
        world.ruling(f"DR-desk-{actor}", decision=did, state="active", actor=actor)
        with pytest.raises(UnauthorizedAction, match="Desk cannot override"):
            world.docket.close(did, closing="moot", by="desk", why="not allowed", now=T0)
    did = world.decision("rank manager dan")
    world.ruling("DR-manager-dan", decision=did, state="active", actor="dan")
    with pytest.raises(UnauthorizedAction, match="Manager cannot override"):
        world.docket.close(did, closing="moot", by="manager", why="not allowed", now=T0)
    world.docket.close(did, closing="moot", by="dan", why="Dan may", now=T0)
    # engine may settle only an automated program_sealed or a card-free closing and is never a fate actor.
    did = world.decision("engine guard")
    world.ruling("DR-engine", decision=did, state="active")
    with pytest.raises(UnauthorizedAction, match="engine"):
        world.docket.close(did, closing="moot", by="engine", auto=True, now=T0)
    assert world.count("SELECT COUNT(*) FROM desk_ruling_fates WHERE ruling_id='DR-engine'") == 0
    world.docket.close(did, closing="program_sealed", by="engine", auto=True, now=T0)
    assert world.count("SELECT COUNT(*) FROM desk_ruling_fates WHERE actor_kind='engine'") == 0


def test_close_is_idempotent(world):
    did = world.decision()
    world.ruling("DR-7", decision=did, state="active")
    world.docket.close(did, closing="moot", by="dan", why="First", now=T0)
    first = world.state("desk_rulings", "ruling_id=?", ("DR-7",))
    decision_first = world.state("dk_decisions", "id=?", (did,))
    events_first = world.count("SELECT COUNT(*) FROM engine_events WHERE kind='decision.closed' AND subject=?",
                               (did,))
    world.docket.close(did, closing="moot", by="dan", why="Second", now=T0 + 1)
    second = world.state("desk_rulings", "ruling_id=?", ("DR-7",))
    decision_second = world.state("dk_decisions", "id=?", (did,))
    events_second = world.count("SELECT COUNT(*) FROM engine_events WHERE kind='decision.closed' AND subject=?",
                                (did,))
    assert (first["state"], first["authority_rev"]) == ("overruled", 2)
    assert (second["state"], second["authority_rev"]) == ("overruled", 2)
    assert world.count("SELECT COUNT(*) FROM desk_ruling_fates WHERE ruling_id='DR-7'") == 1
    assert decision_second["version"] == decision_first["version"]
    assert decision_second["closed_at"] == decision_first["closed_at"]
    assert events_first == 1 and events_second == 1


def test_close_rejects_noncanonical_actors_as_unauthorized(world):
    from engine.msg.vocab import UnauthorizedAction
    did = world.decision()
    with pytest.raises(UnauthorizedAction, match="not 'session:"):
        world.docket.close(did, closing="moot", by="session:ses_abc123", why="A seat tries", now=T0)
    assert world.state("dk_decisions", "id=?", (did,))["state"] == "open"


def test_close_for_seal_withdraws_generic_ruling_mail_without_desk_rows(world):
    """A decision with no linked Desk row still settles its generic about=did ruling Mail."""
    did = world.decision()
    generic = world.answer(did)["message"]
    assert world.count("SELECT COUNT(*) FROM desk_rulings WHERE decision_id=?", (did,)) == 0
    world.docket.close_for_seal(PROGRAM, by="dan", now=T0)
    assert world.state("msg_messages", "id=?", (generic["id"],))["state"] == "withdrawn"
    assert world.state("dk_decisions", "id=?", (did,))["closing"] == "program_sealed"


def test_close_for_seal_pairing_preserves_cards_and_returned(world):
    did = world.decision()
    world.ruling("DR-8", decision=did, state="active", delivery_state="pending")
    world.message(about=did, key="desk:ruling:DR-8")
    world.ruling("DR-9", decision=did, state="active", outcome="returned", delivery_state="returned")
    world.ruling("DR-card", decision=did, state="active", outcome="to-manager", delivery_state="pending")
    card_mail = world.message(about="DR-card", key="desk:ruling:DR-card")
    world.docket.close_for_seal(PROGRAM, by="dan", now=T0)
    assert world.state("dk_decisions", "id=?", (did,))["closing"] == "program_sealed"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-8",))["delivery_state"] == "superseded"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-9",))["delivery_state"] == "returned"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-card",))["delivery_state"] == "pending"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-card",))["state"] == "active"
    assert world.state("msg_messages", "id=?", (card_mail["id"],))["state"] == "pending"


def test_close_for_seal_without_mail_never_flips_delivery(world):
    did = world.decision()
    world.ruling("DR-10", decision=did, state="active", delivery_state="pending")
    bare = Docket(world.store, mail=None, desk=None, clock=world.clock)
    bare.close_for_seal(PROGRAM, by="dan", now=T0)
    assert world.state("dk_decisions", "id=?", (did,))["closing"] == "program_sealed"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-10",))["delivery_state"] == "pending"


def test_return_for_seal_safe_sender_routing_and_desk_mirror(world):
    world.ruling("DR-11", state="active", delivery_state="pending")
    returned = world.message(about="DR-11", key="desk:ruling:DR-11")
    desk = world.message(about="desk:note", key="note:desk:1", sender="desk", kind="notice",
                         about_rev=None)
    system = world.message(about="system:note", key="note:system:1", sender="system", kind="notice",
                           about_rev=None)
    odd = world.message(about="odd:note", key="note:odd:1", sender="mystery-sender", kind="notice",
                        about_rev=None)
    world.mail.desk_mirror = mirror_mail
    result = world.mail.return_for_seal(PROGRAM, by="dan", now=T0)
    assert returned["id"] in result["returned_ids"]
    assert world.state("desk_rulings", "ruling_id=?", ("DR-11",))["delivery_state"] == "returned"
    for message in (desk, system, odd):
        assert world.state("msg_messages", "id=?", (message["id"],))["state"] == "returned"
    notices = [dict(row) for row in world.store.read(
        "SELECT * FROM msg_messages WHERE key LIKE 'seal-return:%' ORDER BY id")]
    recipients = {row["key"]: row["recipient"] for row in notices}
    assert recipients[f"seal-return:{PROGRAM}:{int(T0 * 1000)}:desk"] == "manager"
    assert all(row["recipient"] == "manager" for row in notices)
    assert not any(":system" in key or ":engine" in key for key in recipients)


def test_withdraw_with_mirror_on_a_msg_only_store_is_clean(tmp_path):
    root = tmp_path / "msg-only"
    root.mkdir(parents=True, exist_ok=True)
    store = Store.open(root / FILE_NAME)
    try:
        Mail.ensure(store)
        mail = Mail(store, clock=_Clock())
        mail.desk_mirror = mirror_mail
        msg = mail.send(key="ask:1", kind="ask", sender="manager", recipient="manager", body="A question",
                        authority="manager", sender_actor="manager", sender_class="standing_role",
                        author_kind="manager_coordination")
        assert mail.withdraw(msg["id"], by="manager", why="answered elsewhere")["state"] == "withdrawn"
    finally:
        store.close()


def test_desk_mail_is_desk_mirrored(world):
    fresh = Desk(world.store)
    assert fresh._mail().desk_mirror is mirror_mail


def test_prog_seal_opens_desk_module_and_converges(world):
    from engine.prog import ProgRecords
    ProgRecords.ensure(world.store)
    records = ProgRecords(world.store, mail=world.mail, docket=world.docket, roles=None, clock=world.clock)
    records.mark_migrated()
    did = world.decision("seal decision")
    world.ruling("DR-12", decision=did, state="active", delivery_state="pending")
    world.message(about=did, key="desk:ruling:DR-12")
    summary = records.seal(PROGRAM, outcome="completed", by="dan", now=T0)
    assert did in summary.decisions_closed
    assert world.state("dk_decisions", "id=?", (did,))["closing"] == "program_sealed"
    assert world.state("desk_rulings", "ruling_id=?", ("DR-12",))["delivery_state"] == "superseded"
    assert world.count("SELECT COUNT(*) FROM msg_messages WHERE state='pending' AND about=?",
                       (did,)) == 0


def test_oc_desk_stale_build_is_structured_exit_75(monkeypatch, capsys):
    import oc_desk
    from engine.store import StaleBuildError

    def stale():
        raise StaleBuildError("engine", 1, 0)

    monkeypatch.setattr(oc_desk.config, "load", stale)
    assert oc_desk.main(["status"]) == 75
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["ok"] is False and payload["error"]["code"] == "stale_build"
    assert "min_writer_version" not in payload["error"]["message"]
    assert "engine" in payload["error"]["message"]


def test_oc_seal_open_prog_records_mirrors_and_has_no_private_watch_wait():
    source = Path(__file__).resolve().parent / "oc_seal.py"
    text = source.read_text(encoding="utf-8")
    assert "_room_watch_wait" not in text
    assert "desk_mirror=mirror_mail" in text


def test_oc_seal_records_wire_the_desk_mail(tmp_path):
    import oc_seal
    root = tmp_path / "seal-store"
    root.mkdir(parents=True, exist_ok=True)
    store = Store.open(root / FILE_NAME)
    try:
        records = oc_seal._open_prog_records(store)
        assert records.mail.desk_mirror is mirror_mail
    finally:
        store.close()


def test_mail_and_docket_open_the_declared_module_pairs(world):
    """The pairs the settlement paths declare are legal outbox writes, not a widening error."""
    from engine.store import OUTBOX_WRITES
    assert ("prog", "desk") in OUTBOX_WRITES
    for pair in (("dk", "desk"), ("dk", "msg"), ("desk", "msg"), ("msg", "desk"), ("desk", "dk")):
        assert pair in OUTBOX_WRITES
