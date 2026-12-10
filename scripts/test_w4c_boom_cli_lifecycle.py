"""Immutable W4-C rev 2 acceptance tests through the real detached-owner lifecycle."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_engine_boom import (DAY, EFFORT, MODEL, P, U, U2, blob, boot, claim, cli, key, lab,
                              live_witness, mappings, publish, room, row, run_id, update, values)


def row_data():
    return {"handle": P, "title": "An acceptance fixture program.",
            "card": {"purpose": {"text": "Keep the program's state truthful."}},
            "members": [], "conductors": [], "leads": [], "numbers": {}, "state": "running"}


def packet(changed=True):
    return {"program": U, "handle": P, "title": "An acceptance fixture program.",
            "text": "The whole report and the current Ledger.\n" * 100,
            "items": [{"id": "one", "text": "The whole report."}], "inventory": [{"id": "one"}],
            "cut": {"nodes": {"one": {"hash": "fixture", "modifiedAt": 100}}},
            "coverage": {"status": "complete", "characters": 100, "bytes": 100, "estimatedTokens": 25},
            "watermark": {"conductor": 1, "modifiedAt": 100}, "changed": changed,
            "purposeFingerprint": "fixture purpose", "registry": [], "history": "", "overlays": ""}


class Workflowy:
    """Only the existing marker and answer-node transport, with no external peer."""
    _invocation_capable = True

    def __init__(self):
        self.calls, self.notes = [], {}

    async def call(self, family, verb, params, **kwargs):
        self.calls.append((family, verb, params))
        if verb == "config.get":
            return json.dumps({"default_dock_parent_uuid": U})
        if verb == "point.capture":
            return json.dumps({"success": True, "detail": {"ap_id": "[ap:ANSWER]"}})
        if verb == "append_note":
            self.notes[params["node_handle"]] = self.notes.get(params["node_handle"], "") + params.get("text", "")
        return '{"success": true}'

    async def read_note_text(self, handle):
        return self.notes.get(handle, "")


def account(lab, text="The new complete account."):
    return {"status": "ready", "error": None, "text": text, "at": lab.clock(),
            "model": MODEL, "effort": EFFORT, "seconds": 1.0, "usage": {}, "account": None}


def requested(lab, *, now=None, configuration=None, **kwargs):
    import oc_view_run
    configuration = configuration or {"model": MODEL, "effort": EFFORT, "policy": lab.cache_module.POLICY}
    return oc_view_run.request(lab.cache, key=key(lab, kwargs.get("hint"), tools=kwargs.get("mode") == "tools"),
                               configuration=configuration, row=row_data(), json_mode=True,
                               now=lab.clock() if now is None else now,
                               start=lambda *args: live_witness()[:2], **kwargs)


def owner(lab, identifier, *, writer=None, researcher=None, changed=True, **kwargs):
    import oc_view_run

    async def gather(*args, **options):
        return packet(changed=changed)

    return asyncio.run(oc_view_run.owner(lab.cache, identifier, wf=Workflowy(), gather=gather,
                                        researcher=researcher,
                                        writer=writer or (lambda *args, **options: account(lab)),
                                        quota=lambda **options: (None, "A fixture quota reading."),
                                        clock=lab.clock, **kwargs))


def offline_material(monkeypatch):
    import oc_view_answer
    import oc_view_story
    monkeypatch.setattr(oc_view_story, "current_material",
                        lambda *args, **kwargs: {"text": "", "messages": [], "errors": []})
    monkeypatch.setattr(oc_view_answer, "read_conversation", lambda *args, **kwargs: [])


def test_canonical_program_and_recent_messages_read_room_tenures(lab, monkeypatch):
    boom = boot(lab)
    import oc_view_run
    import oc_view_story
    from engine.room import Room
    calls = []

    def resolve(handle):
        calls.append(handle)
        return {"uuid": U, "ap_id": P}

    assert oc_view_run.canonical_program("an unseen alias", root=lab.root, resolve=resolve) == U
    assert calls == ["an unseen alias"]
    assert row(lab, "prog_boom_programs")["program_uuid"] == U
    assert not list(lab.root.rglob("program.json"))
    for handle in (P, U, U[:8], "an unseen alias"):
        assert oc_view_run.canonical_program(handle, root=lab.root,
                                             resolve=lambda *args: pytest.fail("A known identity reached Workflowy.")) == U
    registry = [{"number": 7, "opencode_session_id": "ses_conductor", "state": "active",
                 "program": P, "session": "ses_conductor"}]
    observed, reads = [], []
    real_tenures, real_program = Room.tenures, Room.program

    def tenures(self, scope, **kwargs):
        reads.append(("tenures", scope))
        answer = real_tenures(self, scope, **kwargs)
        return {**answer, "ok": True, "items": registry, "has_more": False, "next_cursor": None}

    def program(self, handle, **kwargs):
        reads.append(("program", handle))
        answer = real_program(self, handle, **kwargs)
        return {**answer, "ok": True, "data": {**(answer.get("data") or {}), "tenures": registry,
                                             "registry": registry}, "items": registry}

    monkeypatch.setattr(Room, "tenures", tenures)
    monkeypatch.setattr(Room, "program", program)

    def recent(current, *, registry=None, **kwargs):
        observed.append(registry)
        return {"text": "", "messages": [], "errors": []}

    monkeypatch.setattr(oc_view_story, "recent_messages", recent)
    current = SimpleNamespace(**{name: row_data()[name] for name in ("handle", "title", "card")}, lead=None, number=None,
                              busy=[], group="running", reason="",
                              entry=SimpleNamespace(members=[], conductors=[], leads=[], numbers={}))
    window = SimpleNamespace(source_status={}, status={})
    result = oc_view_run.observe(current, window, model=MODEL, effort=EFFORT, cache=lab.cache,
                                  json_mode=True, now=lab.clock(), live_reader=recent,
                                  start=lambda *args: live_witness()[:2])
    assert result and reads and observed
    assert any("ses_conductor" in list(values(value)) for value in observed)
    assert not list(lab.root.rglob("program.json"))


def test_cli_gatherer_writer_stage_split_and_preserved_published(lab, monkeypatch):
    boot(lab)
    offline_material(monkeypatch)
    claim(lab, "1" * 32, at=100)
    publish(lab, "1" * 32)
    before = row(lab, "prog_boom_accounts", "is_standing=1")
    run = requested(lab, refresh=True)
    identifier = run_id(run)
    monkeypatch.setattr(lab.cache_module, "BUDGET_TOKENS", 5)
    manifest = lab.scratch / identifier / "research-manifest.txt"
    expected = "A complete gatherer manifest."

    async def researcher(run, packet, *, progress, **kwargs):
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(expected, encoding="utf-8")
        await progress(phase="rendering", manifestPath=str(manifest),
                       sessionId="ses_gatherer", gathererSocket="[ap:GATH11]")
        return {"text": "The selected useful evidence.", "sessionId": "ses_gatherer",
                "coverage": {"status": "complete"}, "cut": packet["cut"], "usage": {}}

    def failing_writer(*args, **kwargs):
        return {"status": "unavailable", "text": None, "error_code": "opencode_model_not_ready_404",
                "error": "Arbitrary unrelated writer words."}

    owner(lab, identifier, writer=failing_writer, researcher=researcher)
    failed = row(lab, "prog_boom_runs", "run_id=?", (identifier,))
    assert failed["state"] == "failed" and failed["failed_stage"] == "writer"
    assert failed["error_code"] == "opencode_model_not_ready_404"
    assert failed["gatherer_state"] == "completed" and failed["writer_state"] == "failed"
    assert failed["publication_state"] == "pending"
    assert failed["manifest_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
    after = row(lab, "prog_boom_accounts", "is_standing=1")
    for name in before:
        if name.startswith("published_"):
            assert after[name] == before[name]
    assert after["body_path"] == before["body_path"] and after["body_sha256"] == before["body_sha256"]
    assert after["last_attempt_error_code"] == "opencode_model_not_ready_404"
    assert after["retry_eligible_at"] == lab.clock() + 3600
    assert not list(lab.root.rglob("entry.json")) and not list(lab.root.rglob("run.json"))
    assert not list(lab.scratch.rglob("run.json"))


def test_cli_refresh_bypasses_cooldown_auto_honors_it(lab):
    boom = boot(lab)
    claim(lab, "1" * 32)
    boom.record_failure("1" * 32, failed_stage="writer", error_code="opencode_http_502",
                        error_detail="A typed failure.", now=lab.clock())
    import oc_view_run
    started = []
    config = {"model": MODEL, "effort": EFFORT, "policy": lab.cache_module.POLICY}

    def start(*args):
        started.append(args)
        return live_witness()[:2]

    for refresh in (False, True):
        result = oc_view_run.request(lab.cache, key=key(lab), configuration=config, row=row_data(),
                                      json_mode=True, now=lab.clock() + 1, refresh=refresh, start=start)
        if not refresh:
            assert started == []
            assert len(lab.store.read("SELECT * FROM prog_boom_runs")) == 1
        else:
            assert len(started) == 1 and run_id(result) != "1" * 32
            assert row(lab, "prog_boom_runs", "run_id=?", (run_id(result),))["state"] == "launching"


@pytest.mark.parametrize("draft", ["valid", "corrupt", "missing"])
def test_publish_only_recovery_sha256_and_missing_blob(lab, monkeypatch, draft):
    boom = boot(lab)
    import oc_view_run
    import oc_view_summary
    identifier = "1" * 32
    generated = {"account": account(lab), "bundle": packet(), "packet": None, "base": None}
    path, sha = blob(lab.scratch / identifier / "generation.json", json.dumps(generated))
    claim(lab, identifier, detail={"row": row_data(), "scratch_dir": str(Path(path).parent)})
    boom.record_stage(identifier, state="generated", writer_state="completed", generation_path=path,
                      generation_sha256=sha)
    if draft == "corrupt":
        Path(path).write_text("Corrupt content.", encoding="utf-8")
    elif draft == "missing":
        Path(path).unlink()

    def forbidden(*args, **kwargs):
        pytest.fail("Publication recovery called a writer or a gatherer.")

    monkeypatch.setattr(oc_view_summary, "summarize_one", forbidden)
    monkeypatch.setattr(oc_view_summary._writer(), "write", forbidden)
    import oc_view_story
    monkeypatch.setattr(oc_view_story, "gather_program", forbidden)
    code = cli(oc_view_run.main, ["--publish-only", "--run", identifier,
                                 "--root", str(lab.root), "--scratch", str(lab.scratch)])
    run = row(lab, "prog_boom_runs", "run_id=?", (identifier,))
    if draft == "valid":
        assert code == 0 and run["state"] == "ready" and run["publication_state"] == "published"
        stored = row(lab, "prog_boom_accounts", "is_standing=1")
        assert Path(stored["body_path"]).name == identifier + ".md"
        assert Path(stored["body_path"]).read_text(encoding="utf-8") == generated["account"]["text"]
    else:
        assert code != 0 and (run["state"], run["failed_stage"], run["error_code"]) == (
            "failed", "publication", "generation_blob_missing")
        assert row(lab, "prog_boom_accounts", "is_standing=1")["published_run_id"] is None


def test_overlapping_runs_late_publish_and_late_failure_fenced(lab, monkeypatch):
    boot(lab)
    offline_material(monkeypatch)
    a = run_id(requested(lab, now=100, refresh=True))
    config_b = {"model": MODEL, "effort": "xhigh", "policy": lab.cache_module.POLICY}
    b = run_id(requested(lab, now=200, refresh=True, configuration=config_b))
    config_c = {"model": "fixture/older-model", "effort": EFFORT, "policy": lab.cache_module.POLICY}
    c = run_id(requested(lab, now=150, refresh=True, configuration=config_c))
    winner = []

    def writer_a(*args, **kwargs):
        owner(lab, b, writer=lambda *args: account(lab, "The newer winning account."))
        winner.append(row(lab, "prog_boom_accounts", "is_standing=1"))
        return account(lab, "The older answer arriving late.")

    owner(lab, a, writer=writer_a)
    assert winner and row(lab, "prog_boom_accounts", "is_standing=1") == winner[0]
    late = row(lab, "prog_boom_runs", "run_id=?", (a,))
    assert late["state"] == "ready" and late["publication_state"] == "superseded"
    assert late["failed_stage"] is None
    owner(lab, c, writer=lambda *args: {"status": "unavailable", "text": None,
                                       "error_code": "opencode_http_502", "error": "An older writer failed."})
    assert row(lab, "prog_boom_accounts", "is_standing=1") == winner[0]
    assert winner[0]["last_attempt_state"] == "ready" and winner[0]["retry_eligible_at"] is None


def test_no_generation_probe_and_tool_question_isolation(lab, monkeypatch):
    boom = boot(lab)
    offline_material(monkeypatch)
    claim(lab, "1" * 32, at=lab.clock() - 7200)
    publish(lab, "1" * 32)
    before = row(lab, "prog_boom_accounts", "is_standing=1")
    claim(lab, "2" * 32, at=lab.clock(), kind="probe", detail={"row": row_data()})

    def forbidden(*args, **kwargs):
        pytest.fail("An unchanged probe called a writer.")

    owner(lab, "2" * 32, writer=forbidden, changed=False)
    probe = row(lab, "prog_boom_runs", "run_id=?", ("2" * 32,))
    assert (probe["state"], probe["no_generation"], probe["publication_state"]) == ("ready", 1, "not_needed")
    standing = row(lab, "prog_boom_accounts", "is_standing=1")
    for name in before:
        if name.startswith("published_"):
            assert standing[name] == before[name]
    question = "What remains after the no-op probe?"
    # Use the public request path and the real _tool_generation path. Only the
    # external gatherer and answering seat are fixture callbacks.
    tools = lab.cache_module.tool_numbers("small")
    question_run = requested(lab, hint=question, mode="tools", tools=tools, refresh=True)
    identifier = run_id(question_run)

    async def researcher(run, bundle, *, progress, **kwargs):
        manifest = lab.scratch / identifier / "research-manifest.txt"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text("The question's selected sources.", encoding="utf-8")
        await progress(manifestPath=str(manifest), sessionId="ses_question_gatherer",
                       gathererSocket="[ap:GATH11]")
        return {"text": "The whole selected evidence.", "outsideText": "", "usage": {},
                "coverage": {"status": "complete"}, "cut": bundle["cut"]}

    async def answerer(run, prompt, **kwargs):
        return account(lab, "The tool question's permanent answer.")

    async def sources(*args, **kwargs):
        return {"text": "", "references": "", "entries": [], "measure": {}}

    owner(lab, identifier, writer=forbidden, researcher=researcher, answerer=answerer, sources=sources)
    run = row(lab, "prog_boom_runs", "run_id=?", (identifier,))
    assert run["state"] == "ready" and run["is_standing"] == 0 and run["mode"] == "tools"
    stored = lab.cache.load_question(run["record_id"] or identifier)
    assert stored and stored["answer"] == "The tool question's permanent answer."
    assert row(lab, "prog_boom_accounts", "is_standing=1") == standing


def test_debounced_touch_spares_non_standing_preserves_published_at(lab):
    boom = boot(lab)
    question = "An answer opened on day six."
    question_key = key(lab, question, tools=True)
    origin = lab.clock() - 6 * DAY
    claim(lab, "1" * 32, at=origin)
    publish(lab, "1" * 32)
    claim(lab, "2" * 32, at=origin, account_key=question_key, is_standing=False,
          mode="tools", hint=question, record_id="2" * 32)
    lab.cache.save_question({"v": 1, "runId": "2" * 32, "program": U, "key": question_key,
                             "question": question, "answer": "The stored answer.", "askedAt": origin,
                             "answeredAt": origin, "asker": None, "nodes": [],
                             "size": len("The stored answer."), "partial": False})
    publish(lab, "2" * 32, "The stored answer.", record_id="2" * 32)
    update(lab, "prog_boom_accounts", "1", published_at=origin, last_used_at=None)
    published_at = row(lab, "prog_boom_accounts", "account_key=?", (question_key,))["published_at"]
    assert boom.touch(U, question_key, at=lab.clock()) is True
    touched = row(lab, "prog_boom_accounts", "account_key=?", (question_key,))
    assert touched["last_used_at"] == lab.clock() and touched["published_at"] == published_at
    before = lab.store.db.total_changes
    assert boom.touch(U, question_key, at=lab.clock() + 3599) is False
    assert boom.touch(U, key(lab), at=lab.clock()) is False
    assert lab.store.db.total_changes == before
    boom.sweep_idle_blobs(lab.clock() + 2 * DAY)
    assert not lab.store.read("SELECT * FROM prog_boom_reclaim WHERE account_key=?", (question_key,))
    assert row(lab, "prog_boom_accounts", "is_standing=1")["last_used_at"] is None
