"""W4-C Chain 1 Stage 1 regression tests: the core ``Boom`` state-machine fixes.

Every fixture is reused from the immutable ``test_engine_boom`` module (never modified); production imports
happen inside the test bodies so the unbuilt base still collects normally.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from test_engine_boom import (DAY, EFFORT, MODEL, P, U, boot, claim, envelope, key, lab,  # noqa: F401
                              live_witness, publish, room, row, update)


def request(lab, **changes):
    """The canonical request identity a claim for this account used."""
    fields = dict(program_uuid=U, program=P, account_key=key(lab), mode="summary",
                  config_model=MODEL, config_effort=EFFORT, config_policy=lab.cache_module.POLICY)
    fields.update(changes)
    return fields


def idle_question(lab, boom, identifier, *, at, hint):
    """One published, non-standing question account idle since ``at``, ready for the idle sweep."""
    question_key = key(lab, hint, tools=True)
    claim(lab, identifier, at=at, account_key=question_key, is_standing=False, mode="tools",
          hint=hint, record_id=identifier)
    publish(lab, identifier, "The permanent answer.", record_id=identifier)
    update(lab, "prog_boom_accounts", "account_key=?", (question_key,), last_used_at=at,
           published_at=at + 1)
    account = row(lab, "prog_boom_accounts", "account_key=?", (question_key,))
    assert account["body_path"] and Path(account["body_path"]).is_file()
    return question_key, Path(account["body_path"])


def enqueue(lab, boom, question_key, identifier):
    """Run the idle sweep and prove this account's reclaim row now exists."""
    boom.sweep_idle_blobs(lab.clock())
    queued = lab.store.read("SELECT * FROM prog_boom_reclaim WHERE kind='account_idle' AND account_key=?",
                            (question_key,))
    assert queued and queued[0]["record_id"] == identifier


def reclaimed_and_intact(lab, boom, question_key, body, *, label):
    """The idle claim dropped itself without unlinking: row, file and empty error list survive."""
    result = boom.reclaim_step(root=lab.root, scratch=lab.scratch, now=lab.clock())
    assert result["errors"] == [], (label, result)
    assert result["reclaimed"] == 0, (label, result)
    account = row(lab, "prog_boom_accounts", "account_key=?", (question_key,))
    assert account["body_path"] == str(body) and body.is_file(), label
    assert not lab.store.read("SELECT * FROM prog_boom_reclaim WHERE account_key=?", (question_key,)), label


def test_record_operation_binds_cached_run_idempotently_and_rejects_conflict(lab):
    boom = boot(lab, migrated=False)
    identifier = "1" * 32
    with pytest.raises(lab.module.BoomNotMigrated):
        boom.record_operation("op-cached", identifier, **request(lab))
    boom.mark_migrated(at=lab.clock())
    claim(lab, identifier, at=100)
    publish(lab, identifier)
    first = boom.record_operation("op-cached", identifier, **request(lab))
    assert first["recorded"] is True and first["run_id"] == identifier
    assert first["operation_id"] == "op-cached" and len(first["request_sha256"]) == 64
    # The same binding is durable and idempotent, even when a caller names a different (irrelevant) run.
    again = boom.record_operation("op-cached", "9" * 32, **request(lab))
    assert again["recorded"] is False and again["run_id"] == identifier
    assert again["request_sha256"] == first["request_sha256"]
    for changes in ({"hint": "Different words."}, {"no_chinese": True}, {"program": "[ap:OTHER]"}):
        with pytest.raises(lab.module.OperationConflictError):
            boom.record_operation("op-cached", identifier, **{**request(lab), **changes})
    with pytest.raises(lab.module.BoomError):
        boom.record_operation("op-unknown", "f" * 32, **request(lab))
    with pytest.raises(lab.module.BoomError):
        boom.record_operation("   ", identifier, **request(lab))
    with pytest.raises(lab.module.BoomError):
        boom.record_operation("op-unknown", identifier, **{**request(lab), "program": "  "})
    with room(lab) as reader:
        detail = envelope(reader.boom_run("op-cached"))["data"]
        envelope(reader.boom_run("op-unknown"), ok=False, error="not_found")
    assert detail["run_id"] == identifier and detail["operation_id"] == "op-cached"
    assert detail["state"] == "ready"


def test_attach_owner_replace_dead_and_step_preserves_live_publish_recovery(lab):
    boom = boot(lab)
    pid, start, boot_id = live_witness()
    dead = "1" * 32
    claim(lab, dead, at=100)
    # A witness recorded on a different boot can never name a live process on this one.
    assert boom.attach_owner(dead, pid, "0", "a different boot")["applied"] is True
    boom.record_stage(dead, state="publishing")
    refused_default = boom.attach_owner(dead, pid, start, boot_id)
    assert refused_default["applied"] is False
    assert refused_default["reason"] == "already_abandoned_or_owned"
    attached = boom.attach_owner(dead, pid, start, boot_id, replace_dead=True)
    assert attached["applied"] is True and attached["run"]["owner_pid"] == pid
    assert attached["run"]["owner_start"] == start and attached["run"]["owner_boot_id"] == boot_id
    # A live owner is never clobbered by a different witness.
    live_owner = boom.attach_owner(dead, pid, "1", "another boot", replace_dead=True)
    assert live_owner["applied"] is False and live_owner["reason"] == "already_abandoned_or_owned"
    finished = "2" * 32
    claim(lab, finished, at=200, account_key="c1-finished", is_standing=False)
    publish(lab, finished)
    published = boom.attach_owner(finished, pid, start, boot_id, replace_dead=True)
    assert published["applied"] is False and published["reason"] == "already_abandoned_or_owned"
    # A spawned recovery child that is still alive becomes the run's live owner, and later passes leave it alone.
    recovery = "3" * 32
    claim(lab, recovery, at=300, account_key="c1-recovering", is_standing=False)
    boom.attach_owner(recovery, pid, "0", "a different boot")
    boom.record_stage(recovery, state="generated", writer_state="completed", generation_sha256="abc",
                      generation_path=str(lab.scratch / recovery / "draft.md"))
    result = boom.step(400)
    assert result["errors"] == [] and any(recovery in item for item in result["did"]), result
    after = row(lab, "prog_boom_runs", "run_id=?", (recovery,))
    assert (after["state"], after["publish_retries"], after["owner_pid"]) == ("publishing", 1, os.getpid())
    assert (after["owner_start"], after["owner_boot_id"]) == (start, boot_id)
    for tick in (401, 402, 403):
        quiet = boom.step(tick)
        assert quiet["did"] == [] and quiet["errors"] == [], (tick, quiet)
    recovered = row(lab, "prog_boom_runs", "run_id=?", (recovery,))
    assert (recovered["state"], recovered["publish_retries"]) == ("publishing", 1)
    assert recovered["failed_stage"] is None and recovered["error_code"] is None
    assert recovered["publication_state"] == "pending"


def test_reclaim_rechecks_touch_active_run_and_live_waiter_after_enqueue(lab):
    boom = boot(lab)
    old = lab.clock() - 40 * DAY
    # Variant A: a touch after enqueue bumps last_used_at and the claim drops itself.
    question_a = "Which answer was touched after the sweep?"
    question_key_a, body_a = idle_question(lab, boom, "1" * 32, at=old, hint=question_a)
    enqueue(lab, boom, question_key_a, "1" * 32)
    assert boom.touch(U, question_key_a, at=lab.clock()) is True
    reclaimed_and_intact(lab, boom, question_key_a, body_a, label="touch")
    # Variant B: a new active run on the account after enqueue blocks the delete.
    question_b = "Which answer gained a fresh run after the sweep?"
    question_key_b, body_b = idle_question(lab, boom, "2" * 32, at=old, hint=question_b)
    enqueue(lab, boom, question_key_b, "2" * 32)
    fresh = claim(lab, "3" * 32, at=lab.clock(), account_key=question_key_b, is_standing=False,
                  mode="tools", hint=question_b)
    assert fresh["action"] == "claimed" and fresh["run"]["state"] == "launching"
    reclaimed_and_intact(lab, boom, question_key_b, body_b, label="active run")
    # Variant C: a live waiter witness on the account's run blocks the delete.
    question_c = "Which answer is a live session still waiting on?"
    question_key_c, body_c = idle_question(lab, boom, "4" * 32, at=old, hint=question_c)
    enqueue(lab, boom, question_key_c, "4" * 32)
    assert boom.register_waiter("4" * 32, *live_witness()) is True
    reclaimed_and_intact(lab, boom, question_key_c, body_c, label="live waiter")
    assert row(lab, "prog_boom_accounts", "account_key=?", (question_key_c,))["is_standing"] == 0


def test_publish_account_advances_question_record_id_on_second_publication(lab):
    boom = boot(lab)
    question = "Which permanent record is current?"
    question_key = key(lab, question, tools=True)
    fields = dict(account_key=question_key, is_standing=False, mode="tools", hint=question)

    def record_id():
        return row(lab, "prog_boom_accounts", "account_key=?", (question_key,))["record_id"]

    claim(lab, "1" * 32, at=100, record_id="rec-1", **fields)
    publish(lab, "1" * 32, "The first answer.", record_id="rec-1")
    assert record_id() == "rec-1"
    claim(lab, "2" * 32, at=200, record_id="rec-2", **fields)
    publish(lab, "2" * 32, "The second answer.", record_id="rec-2")
    assert record_id() == "rec-2"
    # A late older run is superseded and never rewrites the account's current record.
    claim(lab, "3" * 32, at=50, record_id="rec-3", **fields)
    superseded = publish(lab, "3" * 32, "A late older answer.", record_id="rec-3")
    assert superseded["published"] is False and superseded["publication_state"] == "superseded"
    assert record_id() == "rec-2"
    assert row(lab, "prog_boom_runs", "run_id=?", ("3" * 32,))["record_id"] == "rec-3"


def test_claim_run_active_join_union_merges_keep_under_joined_and_human_joined(lab):
    boom = boot(lab)
    first = claim(lab, "1" * 32, at=100, detail={"keepUnder": ["[ap:KEEP01]"]})
    assert first["action"] == "claimed"
    joined = claim(lab, "2" * 32, at=110, detail={
        "keepUnder": ["[ap:KEEP02]", "[ap:keep01]"],
        "joined": [{"session": "ses_alpha", "promptAuthor": False}],
        "human_joined": True,
    })
    assert joined["action"] == "joined" and joined["run"]["run_id"] == "1" * 32
    assert joined["run"]["keepUnder"] == ["[ap:KEEP01]", "[ap:KEEP02]"]
    assert joined["run"]["humanJoined"] is True
    again = claim(lab, "3" * 32, at=120, detail={
        "joined": [{"session": "ses_beta", "promptAuthor": True},
                   {"session": "ses_alpha", "promptAuthor": False}],
        "humanJoined": False,
    })
    assert again["action"] == "joined"
    assert again["run"]["keepUnder"] == ["[ap:KEEP01]", "[ap:KEEP02]"]
    identities = [(item["session"], item["promptAuthor"]) for item in again["run"]["joined"]]
    assert identities == [("ses_alpha", False), ("ses_beta", True)]
    assert again["run"]["humanJoined"] is True
    stored = row(lab, "prog_boom_runs", "run_id=?", ("1" * 32,))
    assert stored["detail_json"] and "[ap:KEEP02]" in stored["detail_json"]
    with room(lab) as reader:
        detail = envelope(reader.boom_run("1" * 32))["data"]
    assert detail["keepUnder"] == ["[ap:KEEP01]", "[ap:KEEP02]"]
    assert detail["humanJoined"] is True
    assert len(detail["joined"]) == 2


def test_record_failure_keeps_publication_pending_on_transient_error_and_fails_on_permanent(lab):
    boom = boot(lab)
    transient = "1" * 32
    claim(lab, transient, at=100)
    boom.record_stage(transient, state="generated", writer_state="completed", generation_sha256="abc",
                      generation_path=str(lab.scratch / transient / "draft.md"))
    failed = boom.record_failure(transient, failed_stage="publication", error_code="publication_error",
                                 error_detail="The permanent history write failed transiently.",
                                 now=lab.clock())
    assert failed["applied"] is True
    run = row(lab, "prog_boom_runs", "run_id=?", (transient,))
    assert (run["state"], run["publication_state"], run["error_code"]) == (
        "failed", "pending", "publication_error")
    recovered = claim(lab, "2" * 32, at=lab.clock() + 5)
    assert recovered["action"] == "recover_publish" and recovered["run"]["run_id"] == transient
    missing = "3" * 32
    claim(lab, missing, at=1000, account_key="c1-missing", is_standing=False)
    boom.record_stage(missing, state="generated", writer_state="completed", generation_sha256="abc",
                      generation_path=str(lab.scratch / missing / "draft.md"))
    boom.record_failure(missing, failed_stage="publication", error_code="generation_blob_missing",
                        error_detail="The draft the retry expected disappeared.", now=lab.clock())
    assert row(lab, "prog_boom_runs", "run_id=?", (missing,))["publication_state"] == "failed"
    capped = "4" * 32
    claim(lab, capped, at=1100, account_key="c1-capped", is_standing=False)
    boom.record_stage(capped, state="generated", writer_state="completed", generation_sha256="abc",
                      generation_path=str(lab.scratch / capped / "draft.md"))
    update(lab, "prog_boom_runs", "run_id=?", (capped,),
           publish_retries=lab.module.MAX_PUBLISH_RETRIES)
    boom.record_failure(capped, failed_stage="publication", error_code="publication_error",
                        error_detail="A transient error with no retry left.", now=lab.clock())
    assert row(lab, "prog_boom_runs", "run_id=?", (capped,))["publication_state"] == "failed"
