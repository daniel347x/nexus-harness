"""Immutable W2-B P3/P6/P7 acceptance: Strand, allocator, optimizer, and archive producers."""
from __future__ import annotations

import ast
import asyncio
import copy
import inspect
import json
from pathlib import Path

import pytest

from engine.alloc import Allocator
from engine.msg import Mail
from engine.strand import Strand
from engine.store import StoreError
from test_w2b_mail_gate_lock_order import (
    PROGRAM, SCRIPTS, T0, WORKER, invoke, live, mailbox, require_feature, tables,
)
from test_w2b_steer_ask_dr015 import cli_world


def inject_mail_construction(w, monkeypatch):
    original = Mail.__init__

    def initialize(instance, *args, **kwargs):
        kwargs.update(meta=w.facts, door=w.native, clock=w.clock, spawn=lambda *args, **kwargs: None)
        return original(instance, *args, **kwargs)

    monkeypatch.setattr(Mail, "__init__", initialize)


class Detector:
    """The retained detector's local observations; it is never a sender."""

    def __init__(self, losses):
        self.observed = losses

    def losses(self, now_ms, grace_s):
        return list(self.observed)

    def busy(self):
        return set()

    def send(self, *args, **kwargs):
        pytest.fail("P6 must remove native Strand sends, not add another fallback")

    def evidence(self, *args, **kwargs):
        pytest.fail("P6 must not reconcile a retired Strand send ledger")


@pytest.mark.parametrize("failure", [False, True], ids=["atomic commit", "rollback after enqueue"])
def test_strands_sweep_commits_losses_and_owner_notice_in_one_outbox(tmp_path, monkeypatch, failure):
    import oc_strands
    assert not hasattr(oc_strands, "Ledger"), "P6 must retire the Strand file ledger"
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        Strand.ensure(w.store)
        inject_mail_construction(w, monkeypatch)
        losses = [oc_strands.Loss("local-shell-1", WORKER, "restart", "wait for the worker", int((T0 - 20) * 1000),
                                  "cancelled"),
                  oc_strands.Loss("local-shell-2", WORKER, "reload", "collect the check", int((T0 - 30) * 1000),
                                  "cancelled")]
        observed, original = [], Mail.send

        def enqueue(instance, **kwargs):
            assert kwargs.get("tx") is not None and kwargs["tx"].modules == frozenset(("strand", "msg"))
            observed.append(kwargs.copy())
            result = original(instance, **kwargs)
            if failure:
                raise StoreError("A local Strand outbox failed after enqueue")
            return result

        monkeypatch.setattr(Mail, "send", enqueue)
        state = tmp_path / "strands"
        if failure:
            with pytest.raises(StoreError, match="A local Strand outbox failed"):
                oc_strands.sweep(wake=True, opencode=Detector(losses), now=w.clock, state=state, out=lambda text: None)
            assert not w.store.read("SELECT * FROM strand_losses")
            assert not w.store.read("SELECT * FROM msg_messages")
        else:
            oc_strands.sweep(wake=True, opencode=Detector(losses), now=w.clock, state=state, out=lambda text: None)
            loss_rows = w.store.read("SELECT * FROM strand_losses ORDER BY job")
            messages = w.store.read("SELECT * FROM msg_messages")
            assert len(loss_rows) == 2 and len(messages) == 1 and len(observed) == 1
            assert all(r["message"] == messages[0]["id"] for r in loss_rows)
            assert (messages[0]["recipient"], messages[0]["kind"], messages[0]["when"]) == (
                f"session:{WORKER}", "notice", "now")
            assert (state / "last.json").is_file(), "P6 retains the detector's last.json report"
            oc_strands.sweep(wake=True, opencode=Detector(losses), now=w.clock, state=state, out=lambda text: None)
            assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == 1
        assert not (state / "ledger.json").exists() and not (state / "ledger.lock").exists()
        assert not w.native.calls


def allocator_has_outbox():
    import engine.alloc.store as allocator_store
    tree = ast.parse(Path(allocator_store.__file__).read_text(encoding="utf-8"))
    declarations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "write" and node.args:
            try:
                value = ast.literal_eval(node.args[0])
            except (TypeError, ValueError):
                continue
            if isinstance(value, (tuple, list, set)):
                declarations.append(frozenset(value))
    assert frozenset(("alloc", "msg")) in declarations, (
        "P6 must add the Allocator-owned atomic policy and Mail outbox method"
    )


@pytest.mark.parametrize("failure", [False, True], ids=["atomic commit", "rollback after enqueue"])
def test_allocator_actuation_send_steer_commits_policy_and_mail_together(tmp_path, monkeypatch, failure):
    import allocator_actuation
    allocator_has_outbox()
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        inject_mail_construction(w, monkeypatch)
        original_init, original_send = Allocator.__init__, Mail.send

        def initialize(instance, *args, **kwargs):
            result = original_init(instance, *args, **kwargs)
            instance.mail = w.mail
            return result

        monkeypatch.setattr(Allocator, "__init__", initialize)
        Allocator(w.store)
        observed = []

        def enqueue(instance, **kwargs):
            assert kwargs.get("tx") is not None and kwargs["tx"].modules == frozenset(("alloc", "msg"))
            observed.append(kwargs.copy())
            result = original_send(instance, **kwargs)
            if failure:
                raise StoreError("The allocator outbox failed after enqueue")
            return result

        monkeypatch.setattr(Mail, "send", enqueue)
        monkeypatch.setattr(allocator_actuation, "_invoke", lambda *args, **kwargs: pytest.fail(
            "P6 must not send an allocator message through a subprocess before committing its policy"))
        decision = {"action": "pause", "why": "The allocation has reached its recorded spend line.",
                    "look": "2026-12-10 11:00"}
        try:
            allocator_actuation.send_steer(PROGRAM, decision, record=False)
        except StoreError:
            assert failure
        policies = w.store.read("SELECT * FROM alloc_program_policy")
        messages = w.store.read("SELECT * FROM msg_messages")
        assert observed, "The real allocator actuator must invoke Mail.send inside its policy transaction"
        if failure:
            assert not policies and not messages
        else:
            assert len(policies) == len(messages) == 1
            assert policies[0]["program"] == PROGRAM and policies[0]["state"] == "paused"
            assert messages[0]["recipient"] == f"program:{PROGRAM}" and messages[0]["when"] == "now"
        assert not w.native.calls


@pytest.mark.parametrize("failure", [False, True], ids=["look commit", "look rollback"])
def test_real_allocator_look_uses_the_same_atomic_outbox_owner(tmp_path, monkeypatch, failure):
    import oc_allocator_loop as loop
    allocator_has_outbox()
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        inject_mail_construction(w, monkeypatch)
        # Reuse only committed input data, not another test's actuator or
        # assertion machinery. The whole decision/actuation loop remains real.
        inputs = json.loads((SCRIPTS / "fixtures" / "allocator" / "loop" / "look.json").read_text())
        p = inputs["programs"]["programs"][0]
        p["hard"] = True
        inputs["windows"][0]["used"] = 99
        inputs["prices"].pop("committed_p90", None)
        target = p["key"]
        state = loop.initial_state()
        state.update(mode="acting", acting_on=[target])
        state["programs"][target] = {
            "state": "running", "lines": 2, "audit_level": "standard", "since": inputs["now"] - 86400,
            "seats": {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]},
            "logins": {"chatgpt": "personal"},
        }
        state["pools"] = {}
        running = {"sessions": [{"sid": f"ses_w2blook000000000{n}", "program": target,
                                 "seat_role": "implementer"} for n in (1, 2)]}
        allocator = Allocator(w.store)
        allocator.mail = w.mail
        monkeypatch.setattr(loop, "decide", lambda problem, last, **kwargs: loop.greedy_fill(problem))
        monkeypatch.setattr(loop, "_launch", lambda *args, **kwargs: pytest.fail(
            "P6 must not emit a native/subprocess steer from the allocator look"))
        observed, original = [], Mail.send

        def enqueue(instance, **kwargs):
            if kwargs.get("recipient") == f"program:{target}":
                assert kwargs.get("tx") is not None and kwargs["tx"].modules == frozenset(("alloc", "msg"))
                observed.append(kwargs.copy())
            value = original(instance, **kwargs)
            if failure and kwargs.get("recipient") == f"program:{target}":
                raise StoreError("A local allocator look outbox failed")
            return value

        monkeypatch.setattr(Mail, "send", enqueue)
        try:
            loop.perform_look(inputs["windows"], inputs["programs"], inputs["prices"], running,
                              state, tmp_path / "look", inputs["now"], allocator=allocator)
        except (StoreError, ValueError):
            assert failure
        assert observed, "The real acting look must cross the Allocator/Mail transaction seam"
        policy = w.store.read("SELECT * FROM alloc_program_policy WHERE program=?", (target,))
        messages = w.store.read("SELECT * FROM msg_messages WHERE recipient=?", (f"program:{target}",))
        if failure:
            assert not policy and not messages
        else:
            assert policy and messages


@pytest.mark.parametrize("producer", ["optimizer", "archive notice"])
def test_optimizer_and_archive_notice_producers_enqueue_now_without_native_sends(tmp_path, monkeypatch, producer):
    import oc_archive_schedule
    import oc_optimizer
    with cli_world(tmp_path, monkeypatch) as w:
        if producer == "optimizer":
            code, _ = oc_optimizer.ring_conductor(PROGRAM, "The recorded wall-clock review is due.")
            assert code == 0
        else:
            notice = tmp_path / "archive-notice.json"
            notice.write_text(json.dumps({"kind": "archive", "held": [], "failed": [], "large": []}), encoding="utf-8")
            monkeypatch.setattr(oc_archive_schedule, "pending", lambda path: True)
            monkeypatch.setattr(oc_archive_schedule, "notice_text",
                                lambda *args: "The archive has one retained item requiring a ruling.")
            code = invoke(lambda: asyncio.run(oc_archive_schedule.deliver_notice(notice)))
            assert code in (0, 1), "A retained pending receipt is not a native-send fallback"
        messages = w.store.read("SELECT * FROM msg_messages")
        assert len(messages) == 1 and messages[0]["kind"] == "notice"
        assert messages[0]["when"] == "now" and messages[0]["wake_landed"] == 0
        assert not w.native.calls


def test_strand_and_allocator_senders_do_not_retain_the_retired_second_authority():
    import allocator_actuation
    import oc_strands
    assert not hasattr(oc_strands, "Ledger") and not hasattr(oc_strands.OpenCode, "send")
    for rel in ("oc_strands.py", "allocator_actuation.py"):
        tree = ast.parse((SCRIPTS / rel).read_text(encoding="utf-8"))
        sends = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr in ("_prompt", "send") and "mail" not in ast.unparse(n.func.value).lower()
                 and ast.unparse(n.func.value) in ("opencode", "self")]
        assert not sends, f"{rel} still owns a native message write"
    from test_w2b_mail_gate_lock_order import calls_in, function_tree
    assert "policy_receipt" not in calls_in(function_tree(allocator_actuation.__file__, "send_steer")), (
        "P6 must stop using the post-send policy receipt as a second commit"
    )
