"""T3-P7b focused relay return tests: ReturnLanes' relay lines against a real isolated Mail.

LOCKED contract: [ap:MBG56M] rev 7 and the T3-P7b micro-contract, with
``live_mail`` wired to a real ``engine.msg.Mail`` over the test's own engine store:
- A dead relay owner's recovery is one Mail note per Room.relay_status ``stop_generation``: the first generation
  queues exactly one keyed line, a repeated pass queues nothing, and RelayStore's next version bump (the next
  generation Room projects) queues exactly one more — never a relay start and never a route row.
- A terminal relay return keeps its deterministic source key end to end: the real series projects through Room to
  one route row (``sb:route_return:-:watch:<id>``), and its held lane-2 notice is one Mail note under
  ``u2:notice:sb:wake:-:return:watch:<id>``; a repeated child run and a rebuilt board add neither row nor note.
"""
from __future__ import annotations

from types import SimpleNamespace

import conductor_bookkeeping as B
from engine.door import Door
from engine.msg import Mail
from engine.relay import schema as relay_schema
from engine.relay.store import RelayStore
from engine.store import Store
from engine.switchboard import Switchboard, return_actions, return_lanes, watches
import test_engine_switchboard as base

P, COND, SERIES = base.P, base.COND, "[ap:SERIES]"
T0 = base.T0
ENDED = 1796256000.0
QUIET = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
         "ring": lambda *args, **kw: None, "alert": lambda *args, **kw: {"delivery": "batch"},
         "note": lambda handle: ""}


def live_mail(store):
    """A real mailbox at the mailbox authority's live cutover: the one gate flipped the way the acceptance does."""
    Mail.ensure(store)
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    return Mail(store)


def migrated_series(store, owner=None):
    """One migrated relay series in this test's own store, written through its typed owner (never a JSON file)."""
    relay_schema.ensure(store)
    with store.write("relay") as tx:
        tx.execute("INSERT OR REPLACE INTO relay_meta(key, value) VALUES ('migrated_at', ?)", (str(T0 - 100),))
    relay = RelayStore(store)
    relay.create_series(SERIES, program_ap=P, standing_prompt_ap="[ap:PROMPT]", standing_prompt_sha256="a" * 64,
                        worktree_path="/w/tree", scratch_path=None, branch="erd/test", base_sha="1" * 40,
                        head_sha="1" * 40, started_at=T0 - 100, **(owner or {}))
    return relay


def relay_arm(operation="relay-A"):
    """One U1 arming request for the series' own return: a relay target and no authored rule (its terminal stop is
    the whole return)."""
    return {"schema_version": 1, "program": P, "page": "[ap:PAGE01]", "operation": operation,
            "input_sha256": "a" * 64,
            "targets": [{"kind": "relay", "series": SERIES, "job": "main", "label": "job:main", "max_s": 3000}],
            "then": {"schema_version": 1, "waits": [], "rules": []},
            "on_return": None}


def nobody_home(*args, **kw):
    """Meta's answer with no Conductor bound: lane 2 holds its notice for the successor."""
    return SimpleNamespace(conductor=None, tenures=(), coverage={}, lifecycle={})


def relay_evidence(store):
    """U1's relay stop identity over the same typed projection the lane reads: series, outcome and ended come from
    the real RelayStore through Room, with only the return-id digest computed here (U1's owner reads its own store)."""
    def evidence(series, *, program, observed_at=None):
        state = return_lanes._series_state(series, store=store)
        if not state.get("outcome") or not state.get("ended"):
            return None
        return {"program": program,
                "return_id": B._digest([program, state["series"], state["ended"], state["outcome"]]),
                "returned_at": B._utc(state["ended"]), "kind": "relay", "series": series,
                "completion_basis": "The relay owner's terminal outcome and ended clock"}
    return evidence


def mail_rows(store):
    """Every Mail row in this store, oldest first, with its deterministic source key."""
    return [dict(row) for row in store.read(
        "SELECT id, key, kind, \"when\", recipient, program, body, state FROM msg_messages ORDER BY id")]


class Board:
    """One test board over its own store and mailbox; the return child's spawn is recorded, never executed."""

    def __init__(self, store, mail):
        self.store, self.mail, self.spawns = store, mail, []

        def spy(store_, row, *, now=None):
            self.spawns.append({"id": row["id"], "key": row["key"], "rule": row.get("rule")})
            return return_actions.annotate(store_, row["id"], spawn={"pid": 99000002, "start": 1,
                                                                   "at": now or T0}) or row

        self.sb = Switchboard(store, base.Seats(Door(store, {"claude": base.Adapter()})), base.Meta(),
                               world={**QUIET, "spawn_action": spy}, mail=mail)
        self.sb.on(by="test", why="A temporary fixture program.", program=P, now=T0 - 20)

    def step(self, now):
        """Run the real returns pass only; unrelated scheduled-wait and Workflowy publishers are out of scope."""
        return self.sb.returns.step(now, [])

    def run(self, action_id, *, now=None):
        """The route child, in-process, against this board: its once intent is already durable."""
        return return_actions.run(action_id, store=self.store, now=T0 + 62 if now is None else now,
                                  alive=lambda claim: False)

    def watch(self, watch_id):
        return watches.view(self.store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))[0])


def test_dead_relay_owner_notifies_once_per_stop_generation(tmp_path, monkeypatch):
    """A dead owner's recovery is one Mail note per Room.relay_status stop_generation: v1 once, the same generation
    again nothing, and the next generation v2 exactly one more line — never a relay start or a route row."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    with Store.open() as store:
        mail = live_mail(store)
        relay = migrated_series(store, owner={"owner_pid": 99999999, "owner_start": "0",
                                              "owner_boot_id": "dead-boot"})
        board = Board(store, mail)
        watch = board.sb.returns.arm(relay_arm(), by=COND, now=T0)["watches"][0]

        state = return_lanes._series_state(SERIES, store=store)
        assert (state["owner_alive"], state["stop_generation"], state["outcome"]) == (False, "v1", None)

        report = board.step(T0 + 60)
        assert report["errors"] == [], report
        assert any("dead owner's recovery routed" in said for said in report["did"]), report
        lines = mail_rows(store)
        assert [line["key"] for line in lines] == [f"u2:relay-recovery:{watch}:v1"]
        assert (lines[0]["kind"], lines[0]["when"], lines[0]["program"], lines[0]["state"]) == (
            "note", "with_next", P, "pending")
        assert lines[0]["recipient"] == f"program:{P}"
        assert "owner is gone with no outcome" in lines[0]["body"]
        assert board.watch(watch)["mark"] == {"relay_recovery": "v1", "relay_recovery_digest": lines[0]["id"]}
        assert store.read("SELECT * FROM sb_actions") == []

        board.step(T0 + 70)                   # the same generation: the keyed line is told once
        assert [line["key"] for line in mail_rows(store)] == [f"u2:relay-recovery:{watch}:v1"]

        relay.resume_series(SERIES, state="running", owner_pid=99999999, owner_start="0",
                            owner_boot_id="dead-boot", now=T0 + 80)     # RelayStore's own version bump
        state = return_lanes._series_state(SERIES, store=store)
        assert (state["owner_alive"], state["stop_generation"], state["outcome"]) == (False, "v2", None)

        board.step(T0 + 90)
        lines = mail_rows(store)
        assert [line["key"] for line in lines] == [f"u2:relay-recovery:{watch}:v1",
                                                   f"u2:relay-recovery:{watch}:v2"]
        assert lines[1]["body"] == lines[0]["body"] and lines[1]["id"] != lines[0]["id"]
        assert board.watch(watch)["mark"] == {"relay_recovery": "v2",
                                              "relay_recovery_digest": lines[1]["id"]}
        assert store.read("SELECT * FROM sb_actions") == []


def test_terminal_relay_return_keeps_one_line_per_stop(tmp_path, monkeypatch):
    """A terminal relay return uses its deterministic source key and dedups end to end: the real RelayStore series
    projects through Room to one route row, its held lane-2 notice is one Mail note under that route's key, and a
    replayed child plus a rebuilt board add neither a route row nor a note."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(tmp_path / "returns.jsonl"))
    store = Store.open()
    try:
        mail = live_mail(store)
        relay = migrated_series(store)
        relay.finish_series(SERIES, outcome_code=0, outcome_reason="completed", outcome_detail="Done",
                            finished_at=ENDED)
        state = return_lanes._series_state(SERIES, store=store)
        assert state["ended"] == B._utc(ENDED) and state["outcome"]["reason"] == "completed"

        board = Board(store, mail)
        watch = board.sb.returns.arm(relay_arm(), by=COND, now=T0)["watches"][0]
        board.step(T0 + 60)                   # the terminal stop, read through Room over this store

        row, = [return_actions._view(r) for r in store.read("SELECT * FROM sb_actions WHERE kind='route_return'")]
        assert (row["rule"], row["key"]) == (f"watch:{watch}", f"sb:route_return:-:watch:{watch}")
        assert row["state"] == "intended" and board.spawns == [
            {"id": row["id"], "key": row["key"], "rule": row["rule"]}]

        line_key = f"u2:notice:sb:wake:-:return:watch:{watch}"
        monkeypatch.setattr(return_lanes, "BOARD", lambda s: board.sb)
        monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: "")
        monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
        monkeypatch.setattr(B, "relay_return_evidence", relay_evidence(store))
        monkeypatch.setattr(board.sb.meta, "program", nobody_home)     # nobody home: the line waits in Mail

        board.run(row["id"])
        lines = mail_rows(store)
        assert [line["key"] for line in lines] == [line_key]
        assert lines[0]["program"] == P and lines[0]["recipient"] == f"program:{P}"
        assert f"{SERIES} returned" in lines[0]["body"] and "Return id:" in lines[0]["body"]
        assert board.watch(watch)["episode"]["route_action"] == row["id"]
        held = return_actions._view(store.read("SELECT * FROM sb_actions WHERE id=?", (row["id"],))[0])
        assert held["receipt"]["delivery"]["digest_id"] == lines[0]["id"]     # the route names its one line

        board.run(row["id"], now=T0 + 90)     # the child again: the same source key, one line, one route
        assert [line["key"] for line in mail_rows(store)] == [line_key]
        again = return_actions._view(store.read("SELECT * FROM sb_actions WHERE id=?", (row["id"],))[0])
        assert again["receipt"]["delivery"]["digest_id"] == lines[0]["id"]    # the replay adopts, never mints
        assert len(store.read("SELECT * FROM sb_actions WHERE kind='route_return'")) == 1
    finally:
        store.close()

    with Store.open() as reopened:            # a rebuilt board over the same store: no second line
        rebuilt = Board(reopened, Mail(reopened))
        monkeypatch.setattr(return_lanes, "BOARD", lambda s: rebuilt.sb)
        monkeypatch.setattr(rebuilt.sb.meta, "program", nobody_home)
        report = rebuilt.step(T0 + 100)
        assert report["errors"] == [], report
        assert rebuilt.watch(watch)["episode"]["hold"]["kind"] == "delivery"   # still the one held notice
        rebuilt.run(row["id"], now=T0 + 102)  # the same stop after the restart: the same key, the same note
        assert [line["key"] for line in mail_rows(reopened)] == [line_key]
        restarted = return_actions._view(reopened.read("SELECT * FROM sb_actions WHERE id=?", (row["id"],))[0])
        assert restarted["receipt"]["delivery"]["digest_id"] == lines[0]["id"]
        assert len(reopened.read("SELECT * FROM sb_actions WHERE kind='route_return'")) == 1
