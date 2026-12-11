"""W2-A Chain 1 Track B regression: Mail.ensure's dual-v2-lineage upgrade (WO-5) and Desk._hydrate's delivery
projection (WO-6 Desk half).

Every boundary is real: Store on an ext4 tmp path, Mail, MailWorker, Door, Desk, the Desk CLI and the Manager App's
``slim`` projection. Only the runtime adapter's native call is doubled (``OC_ENGINE_SENDS=off`` keeps the Door inert
wherever no adapter is injected). Nothing here names the store's file name or opens SQLite itself.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

import engine.desk as engine_desk
from engine.desk import Desk
from engine.door import Door, Native
from engine.msg import Mail, MailWorker
from engine.msg.schema import MSG_SCHEMA
from engine.seats import Seats, load
from engine.store import Store


SCRIPTS = Path(__file__).resolve().parent
PANES = SCRIPTS.parent / "transcription-pane"
T0 = 1_800_000_000.0
SESSION = "cc-11111111-2222-4333-8444-555555555555"
PROGRAM = "[ap:TRACKB1]"
RUN = "DK-20261210-140000"
REF = "B0901.1"
RECEIPT = "delivered via neon ok"
LEGACY_RECEIPT = "legacy steer receipt"


def iso(seconds: float) -> str:
    """The Desk's own second-precision UTC stamp, spelled here so the expectation is independent of the reader."""
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def columns(store, table: str) -> set[str]:
    """The table's live column names, read through the store's own admitted introspection pragma."""
    return {str(row["name"]) for row in store.read(f"PRAGMA table_info({table})")}


def tables(store) -> set[str]:
    return {str(row["name"]) for row in store.read("SELECT name FROM sqlite_master WHERE type='table'")}


def handed_over(store) -> tuple[Door, Seats, Mail]:
    """A real Door over inert adapters and a live primary tenure: only the native transport is absent."""
    door = Door(store)
    seats = Seats(store, load(), door=door)
    seats.hand_over("primary", to=SESSION, title="Manager-Session-901", tell=False, now=T0 - 100)
    return door, seats, Mail(store, seats, door=door, clock=lambda: T0, spawn=lambda *args, **kwargs: None)


class ReceiptAdapter:
    """The one doubled boundary: an exact-id native receipt provider that answers with a real consumption receipt."""

    def __init__(self, backend: str = "claude", receipt: str = RECEIPT):
        self.backend = backend
        self.receipt = receipt
        self.once_per_id = False
        self.calls: list[dict] = []

    def mint(self) -> str:
        return str(uuid.uuid4())

    def send_prepared(self, session, body, *, message_id, when, stamp=None, mail_meta=None, resume=False):
        self.calls.append(dict(session=session, body=body, message_id=message_id, when=when))
        return Native("delivered", "An exact offline receipt", body, consumed_state="consumed",
                      evidence={"receipt": self.receipt})

    def look(self, session, message_id):
        return None


# ------------------------------------------------------------------ WO-5 · dual v2 lineages

def test_wo5_upgrade_from_27e744d4_v2_lineage_adds_message_version_and_take_succeeds(tmp_path, monkeypatch):
    """A store built the 27e744d4 way: message_version absent, msg_counters already carrying a live counter."""
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    with Store.open(tmp_path / "v2-counters" / "mailbox.db") as store:
        # Step 1's tables plus the msg_counters step in step 2's slot is exactly the 27e744d4 shape.
        store.schema("msg", (MSG_SCHEMA[0], MSG_SCHEMA[2]))
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
        assert "message_version" not in columns(store, "msg_attempts")

        assert Mail.ensure(store) == 3
        assert "message_version" in columns(store, "msg_attempts")
        assert store.read("SELECT version FROM engine_schema WHERE name='msg'")[0]["version"] == 3
        counters = store.read("SELECT value, text_value FROM msg_counters WHERE key='cutover_state'")
        assert [(int(r["value"]), str(r["text_value"])) for r in counters] == [(1, "live")], (
            "the heal must never overwrite an existing cutover counter")

        door, seats, mail = handed_over(store)
        mail.send(key="trackb-wo5-take", kind="steer", sender=f"session:{SESSION}",
                  recipient="role:primary", body="A due message on the healed store.",
                  authority="manager", sender_actor="manager", sender_class="standing_role",
                  author_kind="agent_steer")
        worker = MailWorker(store, "claude", door=door, mail=mail, clock=lambda: T0)
        attempt = worker.take()
        assert attempt is not None and attempt["state"] == "sending"
        custodied = store.read("SELECT version FROM msg_messages WHERE id=?", (attempt["message"],))[0]["version"]
        assert attempt["message_version"] == custodied == 2, (
            "take must record the custodied msg_messages.version: the version its own delivery CAS just made")


def test_wo5_upgrade_from_1e3890ce_v2_lineage_creates_msg_counters_without_duplicate_column(tmp_path):
    """A store built the 1e3890ce way: message_version present, msg_counters absent."""
    path = tmp_path / "v2-version" / "mailbox.db"
    with Store.open(path) as store:
        store.schema("msg", (MSG_SCHEMA[0], MSG_SCHEMA[1]))
        assert "message_version" in columns(store, "msg_attempts")
        assert "msg_counters" not in tables(store)

        assert Mail.ensure(store) == 3
        seeded = store.read("SELECT value, text_value FROM msg_counters WHERE key='cutover_state'")
        assert [(int(r["value"]), str(r["text_value"])) for r in seeded] == [(0, "pre_cutover")]
        assert Mail.ensure(store) == 3, "a second ensure is an idempotent no-op"
        assert len(store.read("SELECT * FROM msg_counters WHERE key='cutover_state'")) == 1
        assert "message_version" in columns(store, "msg_attempts")

    with Store.reader(path) as reader:
        assert Mail.ensure(reader) == 3, "a read-only store answers the version and writes nothing"
    with Store.open(path) as reopened:
        assert "msg_counters" in tables(reopened) and "message_version" in columns(reopened, "msg_attempts")


def test_wo5_heals_already_v3_store_missing_message_version_and_fresh_store(tmp_path):
    """A fresh store and an already-version-3 store that lost the column both leave ensure() complete."""
    with Store.open(tmp_path / "fresh" / "mailbox.db") as fresh:
        assert "message_version" not in columns(fresh, "msg_attempts")
        assert "msg_counters" not in tables(fresh)
        assert Mail.ensure(fresh) == 3
        assert "message_version" in columns(fresh, "msg_attempts")
        seeded = fresh.read("SELECT value, text_value FROM msg_counters WHERE key='cutover_state'")
        assert [(int(r["value"]), str(r["text_value"])) for r in seeded] == [(0, "pre_cutover")]

    with Store.open(tmp_path / "v3-broken" / "mailbox.db") as broken:
        # Three recorded steps with the first two of the 27e744d4 shape: version 3, counters present, column absent.
        broken.schema("msg", (MSG_SCHEMA[0], MSG_SCHEMA[2], MSG_SCHEMA[2]))
        assert broken.read("SELECT version FROM engine_schema WHERE name='msg'")[0]["version"] == 3
        assert "message_version" not in columns(broken, "msg_attempts")
        assert Mail.ensure(broken) == 3
        assert "message_version" in columns(broken, "msg_attempts")
        assert len(broken.read("SELECT * FROM msg_counters WHERE key='cutover_state'")) == 1


# ------------------------------------------------------------------ WO-6 · Desk delivery projection

def create_run(desk) -> None:
    desk.create_run(RUN, "Desk-101", "B0901",
                    [{"ref": REF, "inbox_n": 901, "program": PROGRAM, "sender": "A local Conductor",
                      "reply_address": f"session:{SESSION}", "accepted": True}],
                    state="running", desk_session=SESSION, now_ms=int(T0 * 1000))


def ruling_payload() -> dict:
    return {"outcome": "to-manager", "title": "A live ruling",
            "question": "Keep the existing functionality?", "recommend": "Proceed.",
            "ruling": "Keep it working through the one mailbox.", "notes": [], "rests_on": []}


def seed_imported_ruling(store, ruling_id: str, *, extra_sent: dict | None, delivery_state: str) -> None:
    """A Cohort-1-shaped ruling: its delivery_key, its Desk state, and whatever the importer preserved."""
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_runs(run_id,desk_label,state,started_at_ms)"
                   " VALUES (?,?,?,?)", (RUN, None, "imported_orphan", int(T0 * 1000)))
        tx.execute(
            "INSERT INTO desk_rulings(ruling_id,run_id,item_ref,program_ap,outcome,state,desk_label,"
            "written_at_ms,written_day,delivery_key,delivery_state,legacy_imported,updated_seq,updated_at_ms)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ruling_id, RUN, REF, PROGRAM, "settled", "active", None, int(T0 * 1000), "2027-01-15",
             "ruling:" + ruling_id, delivery_state, 1, 1, int(T0 * 1000)),
        )
        tx.execute("INSERT INTO desk_ruling_bodies(ruling_id,title,question,ruling_text,recommend,extra_json)"
                   " VALUES (?,?,?,?,?,?)",
                   (ruling_id, "An imported ruling", "Which authority holds the delivery?",
                    "The mailbox holds it.", "Keep one authority.",
                    json.dumps({"sent": extra_sent} if extra_sent is not None else {})))


def seed_imported_message(store, ruling_id: str) -> None:
    """The importer's own Mail row: canonical recipient, settlement instant, delivered session."""
    with store.write("msg") as tx:
        tx.execute(
            "INSERT INTO msg_messages(key,kind,sender,authority,sender_actor,sender_class,author_kind,"
            "recipient,program,\"when\",body,body_sha,state,created_at,due_at,delivered_at,settled_at,"
            "delivered_to,consumed_state,legacy) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("desk:ruling:" + ruling_id, "ruling", "desk", "desk", "desk", "system", "desk_ruling",
             f"program:{PROGRAM}", PROGRAM, "now", "The imported ruling.", "0" * 64, "delivered",
             T0 - 50, T0 - 50, T0 - 40, T0 - 40, SESSION, "unknown", 1),
        )


def test_wo6_hydrate_projects_post_flip_delivery_and_slim_receipt_chars(tmp_path, monkeypatch, capsys):
    """A ruling issued post-flip and delivered by a real MailWorker keeps its envelope and its receipt in history."""
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    with Store.open(tmp_path / "post-flip" / "mailbox.db") as store:
        Mail.ensure(store)
        adapter = ReceiptAdapter()
        door = Door(store, {"claude": adapter})
        seats = Seats(store, load(), door=door)
        seats.hand_over("primary", to=SESSION, title="Manager-Session-902", tell=False, now=T0 - 100)
        mail = Mail(store, seats, door=door, clock=lambda: T0, spawn=lambda *args, **kwargs: None)
        mail.desk_mirror = engine_desk.mirror_mail
        desk = Desk(store, mail=mail)
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
        with store.write("desk") as tx:
            tx.execute("UPDATE desk_counters SET value=1, text_value='live' WHERE key='cutover_state'")

        create_run(desk)
        ruling, message, created = desk.commit_ruling(
            RUN, REF, ruling_payload(),
            delivery={"target_address": "role:primary", "voice_label": "Desk-101",
                      "message_text": "The Desk's ruling reaches the primary."},
            now_ms=int(T0 * 1000),
        )
        assert created and message is not None and message["recipient"] == "role:primary"

        worker = MailWorker(store, "claude", door=door, mail=mail, clock=lambda: T0 + 500)
        worker.run_once(now=T0 + 500)
        assert adapter.calls and adapter.calls[0]["session"] == SESSION

        delivered = store.read("SELECT * FROM msg_messages WHERE id=?", (message["id"],))[0]
        assert delivered["state"] == "delivered" and delivered["settled_at"] == T0 + 500
        attempt = store.read("SELECT * FROM msg_attempts WHERE message=?", (message["id"],))[0]
        assert attempt["state"] == "admitted" and json.loads(attempt["evidence"]) == {"receipt": RECEIPT}

        record = desk.ruling_by_id(ruling["id"])
        sent = record["sent"]
        assert sent["to"] == "role:primary"
        assert sent["label"] == "Desk-101"
        assert sent["at"] == iso(T0 + 500), "sent.at is the settlement instant, never written_at_ms"
        assert sent["at"] != iso(T0)
        assert sent["state"] == "delivered"
        assert sent["receipt"] == RECEIPT
        assert set(sent) == {"at", "to", "label", "via", "state", "receipt"}

        assert desk.history()[0]["sent"] == sent, "the batched history read projects the same envelope"

        import oc_desk
        args = oc_desk.build_parser().parse_args(["history", "--since", "0", "--json"])
        assert oc_desk.cmd_history(args, {"nexus_data": str(tmp_path / "no-nexus")}, desk=desk) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["count"] == 1 and payload["rulings"][0]["sent"] == sent

        monkeypatch.syspath_prepend(str(PANES))
        import desk_history
        slim = desk_history.slim(record)
        assert "receipt" not in slim["sent"]
        assert slim["sent"]["receiptChars"] == len(RECEIPT)


def test_wo6_hydrate_projects_pre_cutover_imported_ruling_after_drop_table(tmp_path, monkeypatch):
    """A Cohort-1-imported ruling reads its preserved label and receipt from Mail with no retired table present."""
    with Store.open(tmp_path / "imported" / "mailbox.db") as store:
        Mail.ensure(store)
        desk = Desk(store)
        assert "desk_deliveries" in tables(store)
        assert store.drop_retired_tables(["desk_deliveries"]) == ["desk_deliveries"]
        assert "desk_deliveries" not in tables(store)

        ruling_id = "DR-20261210-201"
        seed_imported_ruling(store, ruling_id, delivery_state="delivered",
                             extra_sent={"label": "Desk-311", "receipt": LEGACY_RECEIPT})
        seed_imported_message(store, ruling_id)

        record = desk.history()[0]
        sent = record["sent"]
        assert sent["to"] == f"program:{PROGRAM}"
        assert sent["label"] == "Desk-311", "the imported voice label survives the reset of desk_label"
        assert sent["at"] == iso(T0 - 40), "the Mail settlement instant wins over written_at_ms"
        assert sent["state"] == "delivered"
        assert sent["receipt"] == LEGACY_RECEIPT

        monkeypatch.syspath_prepend(str(PANES))
        import desk_history
        assert desk_history.slim(record)["sent"]["receiptChars"] == len(LEGACY_RECEIPT)

    # A store that never admitted the mailbox tables degrades to the five-field receipt, never an OperationalError.
    with Store.open(tmp_path / "uninitialized" / "mailbox.db") as plain:
        plain_desk = Desk(plain)
        plain.drop_retired_tables(["desk_deliveries"])
        ruling_id = "DR-20261210-202"
        seed_imported_ruling(plain, ruling_id, delivery_state="pending", extra_sent=None)
        assert "msg_messages" not in tables(plain)
        sent = plain_desk.history()[0]["sent"]
        assert sent == {"at": iso(T0), "to": None, "label": None, "via": "desk-voice", "state": "pending"}
        assert plain_desk.ruling_by_id(ruling_id)["sent"] == sent


# ------------------------------------------------------------------ Join · cross-track WO-6, end to end

def test_wo6_join_end_to_end_cohort1_and_post_flip_desk_history_slim(tmp_path, monkeypatch, capsys):
    """Join E2E: one real Cohort-1 import and one post-flip MailWorker delivery feed one Desk history.

    Track A's importer and Track B's ``Desk._hydrate`` only prove themselves together. The pre-cutover row is the
    exact seam shape: ``settled_at_ms`` absent, ``updated_at_ms`` present, a voice label and a receipt that survive
    only in the ruling's preserved ``extra_json['sent']`` once the retired table is dropped. The post-flip ruling is
    issued by the real Desk and delivered by a real MailWorker over the one doubled native adapter.
    """
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    from test_w2c_census_witness import cutover_api, cutover_world, data, flip_kwargs
    from test_w2c_store_retirement import SESSIONS as CUTOVER_SESSIONS
    from test_w2c_store_retirement import seed_delivery, tables as cutover_tables

    join_label, join_receipt = "Desk-311", "pre-cutover receipt"
    post_label, post_receipt = "Desk-312", "post-flip receipt"

    with cutover_world(tmp_path, monkeypatch, name="join-wo6") as world:
        source = seed_delivery(world.store, "join-wo6", state="delivered")
        with world.store.write("desk") as tx:
            tx.execute("UPDATE desk_deliveries SET settled_at_ms = NULL, voice_label = ?, receipt_text = ?"
                       " WHERE delivery_key = ?", (join_label, join_receipt, source.key))
        updated_ms = world.store.read("SELECT updated_at_ms FROM desk_deliveries WHERE delivery_key = ?",
                                      (source.key,))[0]["updated_at_ms"]
        assert updated_ms is not None and source.ruling is not None

        api = cutover_api()
        result = data(api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world)))
        assert result["phase"] == "live" and result["already_live"] is False
        assert "desk_deliveries" not in cutover_tables(world.store), "the flip drops the retired delivery table"

        # The post-flip world: a real Door over the one doubled adapter, a live primary tenure, one Desk facade.
        adapter = ReceiptAdapter(receipt=post_receipt)
        door = Door(world.store, {"claude": adapter})
        seats = Seats(world.store, load(), door=door)
        seats.hand_over("primary", to=SESSION, title="Manager-Session-903", tell=False, now=T0 - 100)
        mail = Mail(world.store, seats, door=door, clock=lambda: T0, spawn=lambda *args, **kwargs: None)
        mail.desk_mirror = engine_desk.mirror_mail
        desk = Desk(world.store, mail=mail)

        imported = desk.history(ruling_id=source.ruling)[0]
        assert imported["sent"]["to"] == f"session:{CUTOVER_SESSIONS['opencode']}"
        assert imported["sent"]["label"] == join_label, "the voice label the retired row carried survives the drop"
        assert imported["sent"]["at"] == iso(updated_ms / 1000.0), "sent.at falls back to updated_at_ms"
        assert imported["sent"]["at"] != iso(source.created), "the fallen-back stamp is never written_at_ms"
        assert imported["sent"]["receipt"] == join_receipt, "the receipt survives with no attempt row to read"

        create_run(desk)
        ruling, message, created = desk.commit_ruling(
            RUN, REF, ruling_payload(),
            delivery={"target_address": "role:primary", "voice_label": post_label,
                      "message_text": "The Desk's post-flip ruling reaches the primary."},
            now_ms=int(T0 * 1000),
        )
        assert created and message is not None and message["recipient"] == "role:primary"
        worker = MailWorker(world.store, "claude", door=door, mail=mail, clock=lambda: T0 + 500)
        worker.run_once(now=T0 + 500)
        assert adapter.calls and adapter.calls[0]["session"] == SESSION

        posted = desk.history(ruling_id=ruling["id"])[0]
        assert posted["sent"]["to"] == "role:primary"
        assert posted["sent"]["label"] == post_label
        assert posted["sent"]["at"] == iso(T0 + 500)
        assert posted["sent"]["receipt"] == post_receipt

        import oc_desk
        args = oc_desk.build_parser().parse_args(["history", "--since", "0", "--json"])
        assert oc_desk.cmd_history(args, {"nexus_data": str(tmp_path / "no-nexus")}, desk=desk) == 0
        payload = json.loads(capsys.readouterr().out)
        by_id = {row["id"]: row["sent"] for row in payload["rulings"]}
        assert by_id[source.ruling] == imported["sent"]
        assert by_id[ruling["id"]] == posted["sent"]

        monkeypatch.syspath_prepend(str(PANES))
        import desk_history
        for record, receipt, label in ((imported, join_receipt, join_label), (posted, post_receipt, post_label)):
            slim = desk_history.slim(record)
            assert "receipt" not in slim["sent"] and slim["sent"]["label"] == label
            assert slim["sent"]["receiptChars"] == len(receipt)
