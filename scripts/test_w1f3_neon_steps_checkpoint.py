"""Immutable W1-F3 rev 2 §9.1, P2a: real host SQLite and JSONL evidence.

The ACP transport and process census are outside these unit boundaries. Transcript
admission, worker frames, receipts, hook clocks and warm restaging are not mocked.
P2b's later W1-F2c reconciliation hook is deliberately not invented here (Q1).
"""
import asyncio
from copy import deepcopy
import hashlib
import json
import math
import sqlite3
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_context, agy_observer_worker, agy_reads, antigravity
from claude_headless import catalog, native_register
from claude_headless.catalog import cards as catalog_cards
from claude_headless.store import Store, private_dir


NOW = 1_800_000_000.0
MODEL = "gemini-4-neon-xhigh"


class Neon:
    """An actual Native and Runtime with no spawned frontend, over a private Store."""

    def __init__(self, root):
        self.store = Store(root / "host")
        sid = str(uuid.uuid4())
        run = private_dir(root / "runs" / sid)
        native = str(uuid.uuid4())
        self.path = root / "native" / native / ".system_generated/logs/transcript_full.jsonl"
        self.path.parent.mkdir(parents=True)
        self.path.write_text("", encoding="utf-8")
        self.reference = {"conversationId": native, "transcriptPath": str(self.path),
                          "artifactDirectoryPath": str(self.path.parents[2]), "modelName": MODEL}
        account = {"identity": "a" * 16, "label": "neon:fixture"}
        self.record = {
            "host_uuid": sid, "execution_id": "agy-" + sid, "backend": "antigravity",
            "generation": 1, "native_session_id": native, "run_dir": str(run),
            "owner": "owned", "state": "ready", "durability": "verified", "setup_complete": True,
            "model": "gemini-4-neon", "effort": "xhigh", "choices": {"verified": True, "native_model_id": MODEL},
            "own_turn": "idle", "fully_idle": True, "turned_generation": 1, "context_epoch": 0,
            "pending_inputs": [], "unconsumed_inputs": [], "active_response": None,
            "final_response": {"stopReason": "end_turn"},
            "hook_coverage": {"state": "observed", "counts": {}},
            "tasks": {"coverage": "complete", "items": []}, "wake_pending": False,
            "schedule_scan": {"requests": {}, "prefix_through": -1, "live_from": 0},
            "schedule_denied": [], "account": account, "labels": {"kind": "seat"},
            "last_hook_reference": self.reference, "reported_window": 1048576, "context_target": .9,
        }
        self.store.agy_put("execution", sid, self.record)
        self.store.meta_put("lifecycle.neon_gate", {
            "state": "open", "epoch": 1, "account": account, "at": NOW,
            "decider": {"kind": "dan", "ref": "fixture"}, "reason": "fixture",
        })
        self.register = native_register.Register(self.store)
        self.host = SimpleNamespace(store=self.store, changed=asyncio.Event(), syncer=None, warm={},
                                    native_register=self.register)
        self.runtime = antigravity.Runtime(self.host)
        self.runtime.login_account_reader = lambda: dict(account)
        self.session = antigravity.Native(self.runtime, self.record, "fixture binding", None)
        self.session.ready.set()
        self.session.last_hook_reference = self.reference
        self.runtime.sessions[sid] = self.session
        self.record["context_binding_hash"] = hashlib.sha256(b"fixture binding").hexdigest()
        self.session.save()

    def write(self, rows):
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def observe(self):
        return self.runtime.reconcile_owned(self.session.view(self.reference))

    def close(self):
        self.store.db.close()


def row(step, kind="USER_INPUT", status="DONE", **extra):
    return {"step_index": step, "type": kind, "status": status,
            "source": "MODEL" if kind == "PLANNER_RESPONSE" else
                      "SYSTEM" if kind in ("CHECKPOINT", "SYSTEM_MESSAGE") else "USER_EXPLICIT",
            "content": "Synthetic native evidence", "created_at": "2027-01-15T08:00:00Z", **extra}


def worker_messages(fx):
    """Run the real observer worker entry point, including its read-only ShadowStore."""
    messages = []

    def send(header, payload=b"", raw=False):
        if raw:
            prefix = agy_observer_worker._PREFIX
            size, length = prefix.unpack(header[:prefix.size])
            payload = header[prefix.size + size:prefix.size + size + length]
            header = json.loads(header[prefix.size:prefix.size + size])
        messages.append((header, payload))

    agy_observer_worker.run_job({
        "type": "job", "sid": fx.session.sid, "generation": 1, "attempt": 1,
        "db": str(Path(fx.store.root) / "host.sqlite3"), "reference": fx.reference,
        "baseline": None, "dues": ["adoption"], "quiet": True, "owner": None,
    }, send)
    return messages


def apply_messages(fx, messages):
    fx.runtime._watch(fx.session).attempt = 1
    fx.runtime.observer.job = antigravity._Job(fx.session.sid, 1, 1, time.monotonic())
    frames = [(header, body) for header, body in messages if header.get("type") == "frame"]
    assert frames, messages
    for header, body in frames:
        assert fx.runtime.apply_frame(header, body), "The real observer frame must pass its version check"


def test_known_terminal_statuses_admitted_without_fabricating_done(tmp_path):
    """§6.4.1: all five step types accept known terminal facts, not synthetic success."""
    for kind in ("PLANNER_RESPONSE", "CHECKPOINT", "USER_INPUT", "SYSTEM_MESSAGE", "GENERIC"):
        for status in ("ERROR", "INVALID", "CANCELED"):
            fx = Neon(tmp_path / f"{kind}-{status}")
            try:
                mid = str(uuid.UUID(int=1001))
                fx.store.agy_put("receipt", fx.session.sid, {
                    "message_uuid": mid, "generation": 1, "native_before_step": 0, "accepted_at": NOW,
                    "original": "Synthetic native evidence", "submitted": "Synthetic native evidence",
                    "admitted": True, "consumed": False, "responded": False, "context_epoch": 0}, mid)
                fx.record["unconsumed_inputs"] = [mid]
                fx.session.save()
                fx.write([row(0), row(1, kind, status, model="different model", message_uuid=mid,
                                      input_tokens=999, cache_read_tokens=777, output_tokens=555)])
                source = fx.observe()
                assert source["prefix_ok"] is True and source["reconciled"] is True, (kind, status, source)
                entries = agy_context.native_entries_range(fx.store, fx.record)
                assert entries[-1]["normalized"]["status"] == status
                assert fx.record["context_epoch"] == 0, "A failed CHECKPOINT must not compact context"
                assert not fx.record.get("native_model_mismatch"), "A failed model step is not applied model evidence"
                ctx = agy_context.context_report(fx.store, fx.record, fx.session.delivery)
                assert ctx.get("occupancy") is None
                assert fx.store.agy_get("receipt", fx.session.sid, mid)["consumed"] is False
            finally:
                fx.close()
    assert agy_context.KNOWN_TERMINAL_STATUSES == tuple(sorted(
        agy_context.KNOWN_STEP_STATUSES - {"RUNNING"}))


def test_unrecognized_step_dual_path_live_and_observer_worker(tmp_path):
    """§6.4.1–2: removing either register site loses independently checked evidence."""
    outcomes = {}
    for path in ("live", "worker"):
        fx = Neon(tmp_path / path)
        try:
            fx.write([row(0)])
            assert fx.observe()["prefix_ok"] is True
            fx.write([row(0), row(1, "PLANNER_RESPONSE", "FUTURE_UNKNOWN", model=MODEL)])
            if path == "live":
                fx.observe()
            else:
                # run_job uses ObservedTranscript.native_register=None, never a fake live Transcript.
                apply_messages(fx, worker_messages(fx))
            source = fx.store.agy_get("source", fx.session.sid, 1)
            durable = fx.store.meta_get(native_register.META_KEY, {})
            unknown = (durable.get("records") or {}).get("antigravity/step_status/FUTURE_UNKNOWN")
            outcomes[path] = (source, unknown)
        finally:
            fx.close()
    for path, (source, unknown) in outcomes.items():
        assert source.get("committed_prefix_intact") is True, (path, source)
        assert not source.get("continuity_lost"), (path, source)
        assert source.get("unrecognized_step") == {
            "step_index": 1, "type": "PLANNER_RESPONSE", "status": "FUTURE_UNKNOWN"}
        assert unknown and unknown["effect"] == "observation_blocked", (path, unknown)
    # Healing clears the source marker; the historical register is allowed to remain.
    fx = Neon(tmp_path / "healed")
    try:
        fx.write([row(0, status="FUTURE_UNKNOWN")])
        fx.observe()
        fx.write([row(0)])
        source = fx.observe()
        assert source["prefix_ok"] and "unrecognized_step" not in source
    finally:
        fx.close()


def test_five_part_checkpoint_exclusion_and_pre_upgrade_hook_reconstruction(tmp_path):
    """§6.3.5: universal receipt-bound proof, strict typed clocks and zero fabrication."""
    fx = Neon(tmp_path)
    try:
        fx.write([row(0), row(1, "PLANNER_RESPONSE", model=MODEL, input_tokens=10, cache_read_tokens=2),
                  row(2, "CHECKPOINT"), row(3), row(4, "PLANNER_RESPONSE", model=MODEL)])
        source = fx.observe()
        assert source["prefix_ok"] is True
        receipts = {}
        mid = str(uuid.UUID(int=101))
        # The generation's one real observation stamp is the checkpoint's arrival: the committed prefix is
        # evidence from disk, never a body override. The turn window sits just after that observed arrival.
        entries = agy_context.native_entries_range(fx.store, fx.record)
        cp = next(e for e in entries if e["normalized"]["type"] == "CHECKPOINT")
        observed_at = cp["arrival_at"]
        turn_at = observed_at + 10
        receipt = {"message_uuid": mid, "generation": 1, "native_before_step": -1,
                   "accepted_at": observed_at - 20, "context_epoch": 0, "consumed": False,
                   "responded": True, "response_error": None, "response": {"stopReason": "end_turn"},
                   "response_at": observed_at - 10}
        fx.record["unconsumed_inputs"] = [mid]
        fx.session.save()
        exclude = getattr(antigravity, "unconsumed_inputs_checkpoint_excluded", None)
        reconstruct = getattr(antigravity, "reconstruct_pre_upgrade_turn_window", None)
        assert callable(exclude) and callable(reconstruct), "W1-F3 requires the two receipt proof helpers"

        def put(value):
            receipts[mid] = deepcopy(value)
            fx.store.agy_put("receipt", fx.session.sid, value, mid)

        def check(*, store_like=None, **overrides):
            reading = fx.store if store_like is None else store_like
            kwargs = {"generation": 1, "turn_step": 3, "turn_at": turn_at, "done_step": 4, **overrides}
            before = deepcopy(reading.agy_get("receipt", fx.session.sid, mid))
            result = exclude(reading, fx.record, **kwargs)
            assert reading.agy_get("receipt", fx.session.sid, mid) == before
            assert fx.record["unconsumed_inputs"] == [mid]
            return result

        put(receipt)
        assert check() is True
        # The unrelated successful planner step at 1 cannot prove that this receipt completed.
        uncorrelated = {**receipt, "responded": False, "response": None}
        put(uncorrelated)
        assert check() is False
        linked = {"result_id": "linked", "generation": 1, "input_uuid": mid, "state": "compacted",
                  "reason": "compacted_by_checkpoint", "context_epoch": 0}
        fx.store.agy_put("result", fx.session.sid, linked, "linked")
        assert check() is True
        fx.store.agy_put("result", fx.session.sid, {**linked, "reason": None,
                         "proof": {"intervening_checkpoint": {"step_index": 2}}}, "linked")
        assert check() is True
        for changes in ({"input_uuid": "another input"}, {"generation": 2}, {"state": "retained"},
                        {"context_epoch": 1}, {"reason": None, "proof": {}}):
            fx.store.agy_put("result", fx.session.sid, {**linked, **changes}, "linked")
            assert check() is False, changes
        fx.store.agy_put("result", fx.session.sid, {**linked, "input_uuid": "another input"}, "linked")
        put(receipt)

        def check_with(body):
            """`exclude` over a store that serves this one malformed receipt and delegates everything else."""
            class ReceiptOverride:
                def agy_get(self, kind, host_uuid, key=''):
                    if kind == "receipt" and str(key) == mid:
                        return deepcopy(body)
                    return fx.store.agy_get(kind, host_uuid, key)
                def agy_records(self, kind, host_uuid=None):
                    return fx.store.agy_records(kind, host_uuid)
            return check(store_like=ReceiptOverride())

        for name in ("native_before_step", "accepted_at"):
            for bad in (None, True, "0", float("nan"), float("inf")):
                assert check_with({**receipt, name: bad}) is False, (name, bad)
            missing = dict(receipt)
            missing.pop(name)
            assert check_with(missing) is False
        # The typed control table stores strict JSON, so a non-finite promoted clock cannot even be written.
        for name in ("native_before_step", "accepted_at"):
            with pytest.raises(sqlite3.IntegrityError):
                fx.store.agy_put("receipt", fx.session.sid, {**receipt, name: float("nan")}, mid)
            put(receipt)
        for changes in ({"accepted_at": NOW + 1}, {"native_before_step": 3}, {"context_epoch": 1},
                        {"response_at": NOW}, {"response_at": True}, {"response_error": "error"},
                        {"response": {"stopReason": "max_tokens"}}):
            put({**receipt, **changes})
            assert check() is False, changes
        # A typed receipt's message_uuid is its primary key; only the guard itself can see a tampered body identity.
        assert check_with({**receipt, "message_uuid": "another input"}) is False
        put(receipt)
        for changes in ({"observed_at": receipt["accepted_at"]}, {"observed_at": True},
                        {"observed_at": float("nan")}):
            from claude_headless.agy_shadow import ShadowStore
            shadow = ShadowStore(Path(fx.store.root) / "host.sqlite3")
            try:
                shadow.agy_put("source", fx.session.sid, {**source, **changes}, 1)
                assert check(store_like=shadow) is False, changes
            finally:
                shadow.close()

        def check_entry_with(changes):
            """The guard over this generation's verified entries, one checkpoint's own facts altered."""
            entries = agy_context.native_entries_range(fx.store, fx.record)
            next(e for e in entries if e["normalized"]["step_index"] == 2).update(changes)
            original = agy_context.native_entries_range
            agy_context.native_entries_range = lambda *a, **k: entries
            try:
                return check()
            finally:
                agy_context.native_entries_range = original

        for changes in ({"context_epoch": None}, {"context_epoch": 0}, {"generation": 2}):
            assert check_entry_with(changes) is False, changes
        assert check() is True
        for changes in ({"turn_step": None}, {"turn_step": True}, {"turn_at": None},
                        {"turn_at": True}, {"turn_at": float("nan")},
                        {"done_step": True}, {"done_step": 3}):
            assert check(**changes) is False
        fx.record["unconsumed_inputs"] = [mid, "missing receipt"]
        assert exclude(fx.store, fx.record, generation=1, turn_step=3, turn_at=turn_at, done_step=4) is False
        for value, expected in (([], True), (None, False), ("not a list", False), ([False], False)):
            fx.record["unconsumed_inputs"] = value
            assert exclude(fx.store, fx.record, generation=1, turn_step=3, turn_at=turn_at, done_step=4) is expected

        seq = fx.store.agy_event(fx.session.sid, 1, "native hook", {"event": "PreInvocation"}, at=NOW)
        hook = {"cursor": seq, "payload": {"initialNumSteps": 4}}
        assert reconstruct(fx.store, fx.session.sid, 1, hook) == (NOW, 3)
        for bad in (None, True, "1", seq + 100000):
            assert reconstruct(fx.store, fx.session.sid, 1, {**hook, "cursor": bad}) == (None, None)
        assert reconstruct(fx.store, fx.session.sid, 2, hook) == (None, None)
        assert reconstruct(fx.store, "another session", 1, hook) == (None, None)
        for bad in (None, True, "4"):
            assert reconstruct(fx.store, fx.session.sid, 1, {**hook, "payload": {"initialNumSteps": bad}}) == (
                None, None)
        wrong = fx.store.agy_event(fx.session.sid, 1, "another event", {}, at=NOW)
        assert reconstruct(fx.store, fx.session.sid, 1, {**hook, "cursor": wrong}) == (None, None)
        fx.store.db.execute("UPDATE agy_events SET time=? WHERE seq=?", (float("inf"), seq))
        fx.store.db.commit()
        assert reconstruct(fx.store, fx.session.sid, 1, hook) == (None, None)
    finally:
        fx.close()


def test_producer_stamps_and_runtime_close_clears_own_turn(tmp_path):
    """§6.3.1,4: real hook and send writes use the same durable clocks and epochs."""
    async def scenario():
        fx = Neon(tmp_path)
        try:
            fx.write([row(0)])
            assert fx.observe()["prefix_ok"]
            fx.record["context_epoch"] = 3
            fx.session.save()
            raw = json.dumps({**fx.reference, "hookEventName": "PreInvocation",
                              "initialNumSteps": 1, "invocationNum": 1})
            answer = await fx.runtime.hook(execution_id=fx.record["execution_id"], generation=1,
                                          binding="fixture binding", raw=raw, instance_id="fixture callback")
            hook = fx.store.agy_get("hook", fx.session.sid, answer["callback_id"])
            clock = fx.store.db.execute("SELECT time FROM agy_events WHERE seq=?", (hook["cursor"],)).fetchone()[0]
            assert hook.get("recorded_at") == fx.record.get("turn_started_at") == clock
            assert type(clock) in (int, float) and fx.record["turn_context_epoch"] == 3
            fx.record.update(own_turn="idle", active_response=None, active_responses={},
                             pending_inputs=[], unconsumed_inputs=[])
            fx.session.save()
            # Only ACP execution is inert. Native.send still owns admission and its SQLite receipt.
            async def no_transport(mid):
                return None
            fx.session.prompt = no_transport
            mid = str(uuid.UUID(int=104))
            await fx.session.send(1, mid, "Synthetic input", "Synthetic input")
            await asyncio.sleep(0)
            receipt = fx.store.agy_get("receipt", fx.session.sid, mid)
            assert receipt["context_epoch"] == 3
            assert type(receipt["accepted_at"]) in (int, float)
            fx.record.update(owner="gone", own_turn="running", stop_omission_due_at=NOW + 30)
            fx.session.save()
            await fx.runtime.close(fx.record["execution_id"])
            ended = fx.store.agy_get("execution", fx.session.sid)
            assert ended["own_turn"] == "idle" and ended["stop_omission_due_at"] is None
        finally:
            fx.close()
    asyncio.run(scenario())


def test_card_format_5_and_warm_backfill_slice_restage_card_context(tmp_path, monkeypatch):
    """§6.6.2 / Q5: retained Claude rows and every non-forgotten Neon owner converge."""
    missing = []
    if catalog_cards.CARD_FORMAT != 5:
        missing.append("CARD_FORMAT is not 5")
    store = Store(tmp_path / "claude")
    previous = catalog._attached
    try:
        sid = str(uuid.UUID(int=201))
        record = {"execution_id": "cc-" + sid, "native_uuid": sid, "generation": 1,
                  "owner": "gone", "state": "ready", "role": "Manager", "labels": {"kind": "manager"},
                  "first_launched_at": NOW, "last_activity_at": NOW, "primary_turn_open": False,
                  "last_completed_model_call": {"generation": 1, "model": "fixture model",
                                               "message_id": "message-1", "measured_at": NOW,
                                               "usage": {"input_tokens": 100, "cache_read_input_tokens": 20,
                                                         "cache_creation_input_tokens": 5, "output_tokens": 999}},
                  "context_windows": {"fixture model": 200000}}
        store.put("sessions", sid, record)
        host = SimpleNamespace(
            store=store, sessions={}, stopping=False, monotonic=time.monotonic, collection_threshold=10800,
            health_parts=[], serve_parts=[], list_cursor_scope="w1f3",
            supervisor=SimpleNamespace(clock=lambda: NOW, attention_for=lambda sid: []))
        attached = catalog.attach(host)
        assert attached.run_pending(budget=1)
        from claude_headless.catalog import schema
        with store.batch():
            schema.meta_set(store.db, "rules_version", f"{catalog_cards.rules.RULES_VERSION}.4")
        store.record_hook = store.commit_hook = None
        store.db.close()
        store = Store(tmp_path / "claude")
        host.store = store
        attached = catalog.attach(host)
        if not any(work["kind"] == "restage" for work in attached.work):
            missing.append("The format 4 Catalog was not scheduled for background restaging")
        assert attached.run_pending(budget=1)
        from claude_headless.catalog.questions import inventory
        answer = inventory(store.db, by="all", purpose="maintenance")
        if (answer["rows"][0]["card1"].get("context") or {}).get("occupancy_tokens") != 125:
            missing.append("Claude warm restaging omitted its durable model call context")
        assert store.get("sessions", sid)["last_completed_model_call"] == record["last_completed_model_call"]
    finally:
        catalog._attached = previous
        store.db.close()

    fx = Neon(tmp_path / "neon")
    try:
        fx.write([row(0), row(1, "PLANNER_RESPONSE", model=MODEL, input_tokens=100,
                              cache_read_tokens=20, output_tokens=999)])
        assert fx.observe()["prefix_ok"]
        body = agy_reads.card_body(fx.store, fx.record)
        assert body["context"]["occupancy"] == 120  # The fat diagnostic sibling stays host-internal.
        if (body["card1"].get("context") or {}).get("occupancy_tokens") != 120:
            missing.append("Neon card_body omitted card/1 context")
        if isinstance(body["card1"].get("context"), dict):
            assert len(json.dumps(body["card1"]["context"], ensure_ascii=False,
                                  separators=(",", ":"), sort_keys=True).encode()) <= 512
        tomb = agy_reads.tombstone_card({**fx.record, "forgotten": {
            "at": NOW, "decider": {"kind": "history", "ref": "fixture", "attested": False}}})
        assert tomb["context"]["ok"] is False
        if (tomb["card1"].get("context") or {}).get("state") != "unknown":
            missing.append("The tombstone omitted honest unknown card/1 context")
        sids = []
        with fx.store.batch():
            for n, (owner, forgotten, present) in enumerate((
                ("owned", False, False), ("gone", False, False),
                ("owned", True, False), ("owned", False, True),
            ), 210):
                sid = str(uuid.UUID(int=n))
                sids.append(sid)
                rec = {**fx.record, "host_uuid": sid, "execution_id": "agy-" + sid, "owner": owner}
                fx.store.agy_put("execution", sid, rec)
                fx.store.db.execute(
                    "UPDATE agy_backfill SET card=1,forgotten=? WHERE host_uuid=?", (int(forgotten), sid))
                old = {"card1": {"context": {"state": "unknown"}}} if present else {"card1": {}}
                fx.store.db.execute(
                    "INSERT OR REPLACE INTO agy_cards(host_uuid,version,body) VALUES (?,1,?)",
                    (sid, json.dumps(old)))
        marked = []
        real_mark = fx.runtime.card_mark
        def mark(sid):
            marked.append(sid)
            return real_mark(sid)
        monkeypatch.setattr(fx.runtime, "card_mark", mark)
        fx.runtime._warm_done, fx.runtime._warm_cursor = False, ""
        fx.runtime._warm_backfill_slice()
        if not set(sids[:2]) <= set(marked):
            missing.append("Warm Neon backfill did not mark both owned and gone missing-context cards")
        assert not set(sids[2:]) & set(marked)
        for sid in sids[:2]:
            if fx.store.db.execute("SELECT card FROM agy_backfill WHERE host_uuid=?", (sid,)).fetchone()[0] != 0:
                missing.append("A missing-context card remained marked published")
            rec = fx.store.agy_get("execution", sid)
            fresh = agy_reads.card_body(fx.store, rec)
            fx.store.db.execute("UPDATE agy_cards SET body=? WHERE host_uuid=?", (json.dumps(fresh), sid))
            fx.store.db.execute("UPDATE agy_backfill SET card=1 WHERE host_uuid=?", (sid,))
        fx.store.db.commit()
        marked.clear()
        fx.runtime._warm_done, fx.runtime._warm_cursor = False, ""
        fx.runtime._warm_backfill_slice()
        assert not set(sids) & set(marked), "Fresh unknown context objects must not be restaged forever"
        assert all(eid != "agy-" + sids[0] for eid in fx.runtime.warm["pipe"])
        assert not missing, "; ".join(missing)
    finally:
        fx.close()
