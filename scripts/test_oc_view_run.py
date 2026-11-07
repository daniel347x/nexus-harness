"""Offline common-owner lifecycle, publication, coalescing and actual pipe/slot regressions."""
import asyncio
import copy
import io
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import oc_view_cache as C
import oc_view_run as R
import oc_view_story as T
import oc_view_summary as S

PROGRAM = "12345678-1234-1234-1234-123456789abc"
HANDLE = "[ap:PROGRM]"
CONFIG = {"model": "claude-opus-5-5", "effort": "high", "policy": C.POLICY}


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "current_material", lambda *a: {"text": "The current worker has unpublished work."})
    return C.Cache(PROGRAM, root=tmp_path / "v2", scratch=tmp_path / "scratch")


def row():
    return SimpleNamespace(handle=HANDLE, title="Meaningful program", card={"purpose": {"text": "A useful result."}},
                           lead=None, number=None, busy=[], group="running", reason="", entry=SimpleNamespace(
                               conductors=[], members=[], leads=[], numbers={}))


def row_data():
    return {"handle": HANDLE, "title": "Meaningful program", "card": row().card, "members": [],
            "state": "running", "conductors": [], "leads": [], "numbers": {}}


def window():
    return SimpleNamespace(source_status={"opencode": "ok", "claude": "ok"}, status={})


def requested(cache, **kw):
    key = C.account_key(PROGRAM, kw.get("hint"), kw.get("mode", "summary"))
    return R.request(cache, key=key, configuration=CONFIG, row=row_data(), now=10000,
                     start=lambda *a: (os.getpid(), R.process_start(os.getpid())), **kw)


def account(at=9000, text="FOR: Useful.\n\nTHE STORY SO FAR: Built the first part.\n\nSTATUS: Checking."):
    return {"status": "ready", "text": text, "at": at, "model": CONFIG["model"], "effort": "high", "seconds": 1,
            "usage": {"input_tokens": 10}, "account": "fixture"}


def seed(cache, *, at=9000, mode="summary", hint=None, **kw):
    key = C.account_key(PROGRAM, hint, mode)
    entry = {"program": PROGRAM, "mode": mode, "hint": hint, "account": account(at), "configuration": CONFIG,
             "cut": {"nodes": {"one": {"hash": "old"}}}, "deltaCount": 0, "lastFullAt": at,
             "estimatedTokens": 100000, "purposeFingerprint": "same", "cardPurpose": R._purpose(row().card), **kw}
    cache.save_entry(key, entry)
    return key, entry


def bundle(changed=True):
    return {"program": PROGRAM, "handle": HANDLE, "title": "Meaningful program", "text": "Whole report. Whole Ledger including Curation.",
            "items": [{"id": "one", "text": "Whole report."}], "inventory": [{"id": "one"}],
            "cut": {"nodes": {"one": {"hash": "new", "modifiedAt": 10001}}}, "purposeFingerprint": "same",
            "watermark": {"conductor": 2, "report": "[ap:REPORT]", "modifiedAt": 9999},
            "coverage": {"status": "complete", "characters": 20, "bytes": 20, "estimatedTokens": 5},
            "estimatedTokens": 5000, "fullEstimatedTokens": 100000, "gatheringAction": "supplement", "changed": changed,
            "registry": [{"number": 2, "opencode_session_id": "ses_current"}]}


class WF:
    def __init__(self, fail=None):
        self.calls, self.notes, self.fail = [], {}, fail
        self._invocation_capable = True

    async def call(self, family, verb, params, **kw):
        self.calls.append((family, verb, copy.deepcopy(params), kw))
        if self.fail == verb:
            raise RuntimeError("Fixture " + verb + " unavailable")
        if verb == "point.capture":
            return json.dumps({"success": True, "detail": {"ap_id": "[ap:ANSWER]"}})
        if verb == "append_note":
            text = Path(params["text_file"]).read_text(encoding="utf-8") if "text_file" in params else params["text"]
            self.notes[params["node_handle"]] = self.notes.get(params["node_handle"], "") + params.get("separator", "\n") + text
        return '{"success": true}'

    async def read_note_text(self, handle):
        return self.notes.get(handle, "")


async def gather(*a, **kw):
    return bundle()


def run_owner(cache, run, *, wf=None, **kw):
    return asyncio.run(R.owner(cache, run["runId"], wf=wf or WF(), gather=gather, writer=lambda *a, **k: account(11000),
                               quota=lambda: (None, "Fixture quota"), clock=lambda: 11000, **kw))


def test_cache_display_precedes_quota_gather_and_writer(cache, monkeypatch):
    key, entry = seed(cache)
    monkeypatch.setattr(S, "quota_check", lambda: (_ for _ in ()).throw(AssertionError("No foreground quota admission")))
    monkeypatch.setattr(T, "gather_program", lambda *a, **k: (_ for _ in ()).throw(AssertionError("No foreground body read")))
    live = {"asOf": 10000, "since": 6400, "text": "Within the last hour: newest native words.", "messages": []}
    result = R.observe(row(), window(), model=CONFIG["model"], effort="high", cache=cache, now=10000,
                       json_mode=True, live_reader=lambda *a, **k: live, probe={"changed": False},
                       start=lambda *a: (_ for _ in ()).throw(AssertionError("A fresh hit starts no owner")))
    assert result["status"] == "ready" and result["at"] == 9000 and result["cached"]
    assert result["text"].count(live["text"]) == 1
    assert cache.load_entry(key)["account"] == entry["account"]
    assert result["update"] is None


def test_cross_focus_fallback_and_cold_response_are_truthful(cache):
    seed(cache)
    live = {"asOf": 10000, "since": 6400, "text": "Live words", "messages": []}
    result = R.observe(row(), window(), model=CONFIG["model"], effort="high", hint="A question", mode="research",
                       cache=cache, now=10000, json_mode=True, live_reader=lambda *a, **k: live,
                       start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert result["status"] == "ready" and "not yet the requested research answer" in result["text"]
    assert result["cache"]["displayed"] == {"mode": "summary", "hint": None} and not result["cache"]["focusMatched"]
    assert result["at"] == 9000 and result["update"]["kind"] == "focus"
    other = C.Cache("87654321-1234-1234-1234-123456789abc", root=cache.root, scratch=cache.scratch)
    cold = R.observe(row(), window(), model=CONFIG["model"], effort="high", cache=other, now=10000, json_mode=True,
                     live_reader=lambda *a, **k: live, start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    wire = S.summary_wire(cold)
    assert wire["status"] == "skipped" and wire["text"] is None and wire["at"] is None
    assert wire["live"]["text"] == "Live words" and wire["update"]["result"] is None


def test_coalesce_same_key_configuration_and_full_owed(cache):
    first = requested(cache)
    joined = R.request(cache, key=first["key"], configuration=CONFIG, row=row_data(), now=10001,
                       start=lambda *a: (_ for _ in ()).throw(AssertionError("No duplicate owner")))
    assert joined["runId"] == first["runId"]
    R._save_run(cache, first, state="summarizing", kind="delta")
    joined = R.request(cache, key=first["key"], configuration=CONFIG, row=row_data(), refresh=True, now=10002)
    assert joined["fullOwed"] and joined["kind"] == "delta"
    different = R.request(cache, key=first["key"], configuration={**CONFIG, "effort": "medium"}, row=row_data(), now=10003,
                          start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert different["runId"] != first["runId"]


def test_ordinary_json_owner_never_writes_workflowy_and_packet_survives(cache):
    run = requested(cache, json_mode=True)
    wf = WF()
    result = run_owner(cache, run, wf=wf)
    assert result["state"] == "ready" and result["localPublished"] and not wf.calls
    entry = cache.load_entry(run["key"])
    assert entry["account"]["text"] == account()["text"]
    assert entry["compactText"] is None and not (cache.scratch / run["runId"]).exists()
    assert cache.load_gathering()["text"] == bundle()["text"]
    assert R.update_wire({**result, "markers": ["[ap:TEXTWT]"]}, json_mode=True)["result"] is None
    assert R.update_wire({**result, "markers": ["[ap:TEXTWT]"]}, json_mode=True)["doorbell"] is None


def test_text_marker_is_stub_only_and_completion_warning_is_not_account_failure(cache):
    run = requested(cache)
    run = R.attach_marker(cache, run, capture=lambda: "[ap:WAITAP]")
    wf = WF(fail="complete")
    result = run_owner(cache, run, wf=wf)
    assert result["state"] == "ready" and cache.load_entry(run["key"])["account"]["text"]
    assert [(f, v) for f, v, _, _ in wf.calls] == [("node", "complete")]
    receipt = cache.load_run(run["runId"])
    assert "completion unconfirmed" in receipt["warning"] and receipt["error"] is None
    assert not any("text_file" in p for _, _, p, _ in wf.calls)


def test_marker_capture_failure_does_not_stop_local_run(cache):
    run = requested(cache, json_mode=True)
    marked = R.attach_marker(cache, run, capture=lambda: (_ for _ in ()).throw(RuntimeError("Fixture no writes")))
    assert not marked["markers"] and "unavailable" in marked["warning"]
    assert run_owner(cache, run)["state"] == "ready"


@pytest.mark.parametrize("cold", [True, False])
def test_failed_and_quota_attempts_preserve_success_and_wait_an_hour(cache, cold):
    key, before = (None, None) if cold else seed(cache, at=1000)
    run = requested(cache, json_mode=True)
    wf = WF()
    result = asyncio.run(R.owner(cache, run["runId"], wf=wf, gather=gather, quota=lambda: ("Fixture exhausted quota", "quota"), clock=lambda: 11000))
    assert result["state"] == "failed" and result["nextAutomaticAt"] == 14600
    saved = cache.load_entry(run["key"])
    if before:
        assert saved["account"] == before["account"] and saved["cut"] == before["cut"]
        assert saved["deltaCount"] == before["deltaCount"] and saved["lastFullAt"] == before["lastFullAt"]
    calls = []
    same = R.request(cache, key=run["key"], configuration={**CONFIG, "effort": "medium"}, row=row_data(), now=11001,
                     probe={"purposeChanged": True}, start=lambda *a: calls.append(a))
    assert not calls and same["runId"] == run["runId"]
    retried = R.request(cache, key=run["key"], configuration=CONFIG, row=row_data(), now=11002, refresh=True,
                        start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert retried["runId"] != run["runId"] and retried["regather"]
    assert not wf.calls


def test_research_acknowledged_answer_precedes_cache_and_exact_lf_file(cache, monkeypatch):
    run = requested(cache, mode="research", hint="Question", json_mode=True)
    monkeypatch.setattr(R, "result_parent", lambda *a: asyncio.sleep(0, result="[ap:MGRDOC]"))
    wf = WF()
    events = []
    original = cache.save_entry
    def save(key, value):
        assert any(v == "append_note" and "text_file" in p for _, v, p, _ in wf.calls)
        events.append("cache")
        original(key, value)
    monkeypatch.setattr(cache, "save_entry", save)
    async def research(run, bundle, **kw):
        assert run["result"] == "[ap:ANSWER]"
        return {"text": "Selected research source bodies", "items": [], "coverage": bundle["coverage"],
                "usage": {"gatherer": {"sessionId": "ses_research", "tokens": {"input": 20}}}, "sessionId": "ses_research"}
    result = run_owner(cache, run, wf=wf, researcher=research)
    assert result["state"] == "ready" and result["answerAcknowledged"] and events == ["cache"]
    assert result["usage"]["gatherer"]["sessionId"] == "ses_research" and "sealed" in result["usage"]
    note = wf.notes["[ap:ANSWER]"]
    assert account()["text"] in note and "\r" not in note
    assert note.index(account()["text"]) < note.index("## Boom update ready")
    assert R.update_wire(result, json_mode=True)["doorbell"]["target"] == "[ap:ANSWER]"


def test_lost_append_reply_is_read_back_not_appended_twice(cache):
    run = requested(cache, mode="research", json_mode=True)
    run.update(scratch=str(cache.scratch / run["runId"]), result="[ap:ANSWER]")
    Path(run["scratch"]).mkdir(parents=True)
    cache.save_run(run["runId"], run)
    class Lost(WF):
        async def call(self, *a, **kw):
            await super().call(*a, **kw)
            raise RuntimeError("Reply lost after effect")
    wf = Lost()
    with pytest.raises(RuntimeError, match="Reply lost"):
        asyncio.run(R.publish_answer(cache, run, account(), wf=wf))
    assert run["appendStarted"] and not run.get("answerAcknowledged")
    asyncio.run(R.publish_answer(cache, run, account(), wf=wf))
    assert run["answerAcknowledged"] and len(wf.calls) == 1


def test_research_answer_survives_cache_publication_failure(cache, monkeypatch):
    run = requested(cache, mode="research", json_mode=True)
    run.update(result="[ap:ANSWER]")
    cache.save_run(run["runId"], run)
    async def research(run, bundle, **kw):
        return {"text": bundle["text"], "coverage": bundle["coverage"]}
    save_entry = cache.save_entry
    monkeypatch.setattr(cache, "save_entry", lambda *a: (_ for _ in ()).throw(OSError("Fixture storage failure")))
    wf = WF()
    result = run_owner(cache, run, wf=wf, researcher=research)
    assert result["state"] == "failed" and result["answerAcknowledged"]
    assert account()["text"] in wf.notes["[ap:ANSWER]"]
    assert (cache.scratch / run["runId"] / "generation.json").exists()
    monkeypatch.setattr(cache, "save_entry", save_entry)
    recovering = R.request(cache, key=run["key"], configuration=CONFIG, row=row_data(), mode="research", now=11001,
                           start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert recovering["runId"] == run["runId"] and recovering["state"] == "publishing"
    recovered = asyncio.run(R.owner(cache, run["runId"], wf=wf,
                             writer=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("No new sealed call during local reconciliation")), clock=lambda: 11002))
    assert recovered["state"] == "ready" and recovered["localPublished"]
    assert sum("text_file" in p for _, _, p, _ in wf.calls) == 1


def test_unknown_probe_is_metadata_only_and_never_spends_on_unchanged_records(cache, monkeypatch):
    key, before = seed(cache)
    run = R.request(cache, key=key, configuration=CONFIG, row=row_data(), now=10000,
                    check_unknown=True, json_mode=True, start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert run["kind"] == "probe"
    async def no_bodies(*a, **kw):
        raise AssertionError("A metadata hit must not collect source bodies")
    no_bodies.__module__ = "oc_view_story"
    async def metadata(*a, **kw):
        return {"changed": False, "purposeChanged": False, "inventory": [], "coverage": {}}
    monkeypatch.setattr(T, "probe_program", metadata)
    monkeypatch.setattr(R, "_purpose_probe", lambda *a: asyncio.sleep(0, result=False))
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=no_bodies,
                                quota=lambda: (_ for _ in ()).throw(AssertionError("No admission on a hit")), clock=lambda: 10001))
    assert result["state"] == "ready" and result["noGeneration"]
    assert cache.load_entry(key)["account"] == before["account"]


def test_new_research_focus_receives_packet_and_identity_inventory_without_body_regather(cache, monkeypatch):
    seed(cache)
    cache.store_gathering({**bundle(), "text": "Old selected history", "hint": None, "policy": T.POLICY})
    run = requested(cache, mode="research", hint="New question", json_mode=True)
    async def no_bodies(*a, **kw):
        raise AssertionError("Changed-focus research must correspond the packet first")
    no_bodies.__module__ = "oc_view_story"
    async def metadata(*a, **kw):
        return {"program": PROGRAM, "handle": HANDLE, "inventory": [{"id": "missing-for-old-focus", "ranges": None}],
                "changed": None, "purposeChanged": None, "cut": {"nodes": {}}, "coverage": {"status": "complete"}}
    async def research(run, sources, *, packet, **kw):
        assert packet["text"] == "Old selected history" and packet["hint"] is None
        assert sources["inventory"] == [{"id": "missing-for-old-focus", "ranges": None}]
        assert "Fresh source identities" in sources["text"] and run["hint"] == "New question"
        return {"text": "Old history and a useful outside supplement.", "items": [], "coverage": {"status": "complete"}, "gatheringAction": "supplement"}
    monkeypatch.setattr(T, "probe_program", metadata)
    monkeypatch.setattr(R, "result_parent", lambda *a: asyncio.sleep(0, result="[ap:MGRDOC]"))
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=no_bodies, researcher=research,
                                writer=lambda *a, **kw: account(11000), quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "ready" and result["answerAcknowledged"]


def test_full_refresh_owed_runs_after_useful_delta_and_resets_count(cache):
    seed(cache, at=1000)
    run = requested(cache, json_mode=True)
    R._save_run(cache, run, kind="delta")
    calls = []
    def write(*a, **kw):
        calls.append(a)
        if len(calls) == 1:
            R._save_run(cache, run, fullOwed=True)
        return account(11000 + len(calls))
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, writer=write,
                                quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "ready" and len(calls) == 2 and result["regather"]
    assert cache.load_entry(run["key"])["deltaCount"] == 0
    assert len(result["priorCycles"]) == 1


def test_research_cut_does_not_claim_unrendered_sources_were_incorporated():
    sources = bundle()
    sources["cut"]["nodes"]["one"].update(incorporated=True, handle="[ap:ONEONE]")
    cut = R._research_cut(sources, {"items": []}, {})
    assert not cut["nodes"]["one"]["incorporated"] and cut["nodes"]["one"]["deliberatelyOmitted"]
    selected = {"items": [{"status": "rendered", "calls": [{"family": "node", "verb": "read", "params": {"node_handle": "[ap:ONEONE]"}}]}]}
    assert R._research_cut(sources, selected, {})["nodes"]["one"]["incorporated"]


def test_owner_loss_during_sealed_call_is_not_a_duplicate_launch(cache):
    key, before = seed(cache, at=1000)
    run = requested(cache, json_mode=True)
    R._save_run(cache, run, state="summarizing")
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(),
                                writer=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("No duplicate writer")), clock=lambda: 11000))
    assert result["state"] == "failed" and "not replayed" in result["error"]
    assert cache.load_entry(key)["account"] == before["account"]


def test_answer_capture_owner_loss_recovers_original_invocation_not_another_ap(cache, monkeypatch):
    run = requested(cache, mode="research", json_mode=True)
    monkeypatch.setattr(R, "result_parent", lambda *a: asyncio.sleep(0, result="[ap:MGRDOC]"))
    class CaptureLost(WF):
        async def call(self, family, verb, params, **kw):
            await super().call(family, verb, params, **kw)
            raise RuntimeError("Capture reply lost")
        async def _send_tool(self, family, arguments):
            assert family == "anchor" and arguments["params"]["_nexus"]["intent"] == "recover"
            return {"content": [{"type": "text", "text": '{"success": true, "detail": {"ap_id": "[ap:ANSWER]"}}'}]}
    wf = CaptureLost()
    with pytest.raises(RuntimeError, match="Capture reply lost"):
        asyncio.run(R._capture(wf, run, ordinary=False, cache=cache))
    assert run["answerCapture"]["key"]
    assert asyncio.run(R._capture(wf, run, ordinary=False, cache=cache)) == "[ap:ANSWER]"
    assert len(wf.calls) == 1


def test_detachment_real_pipe_draining_parent_does_not_wait_for_child(tmp_path):
    """Pre-fix inherited stdout makes communicate() wait for the sleeping owner."""
    output = tmp_path / "owner-finished"
    code = '''import subprocess,sys
from types import SimpleNamespace
from pathlib import Path
import oc_view_run as R
def spawn(argv, **kwargs):
    return subprocess.Popen([sys.executable, '-c', "import time; from pathlib import Path; time.sleep(1.5); Path(" + repr(sys.argv[1]) + ").write_text('done')"], **kwargs)
R.spawn_owner(SimpleNamespace(directory=Path(sys.argv[2])/'program', scratch=Path(sys.argv[2])/'scratch'), {'program':'program','runId':'run'}, popen=spawn)
print('initial result', flush=True)
'''
    env = {**os.environ, "PYTHONPATH": str(Path(R.__file__).parent)}
    started = time.monotonic()
    parent = subprocess.Popen([sys.executable, "-c", code, str(output), str(tmp_path)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env)
    stdout, stderr = parent.communicate(timeout=1)
    assert parent.returncode == 0 and stdout == b"initial result\n" and not stderr
    assert time.monotonic() - started < 1 and not output.exists()
    # Collect the exact owned child before removing test scratch.
    deadline = time.monotonic() + 4
    while not output.exists() and time.monotonic() < deadline:
        time.sleep(.05)
    assert output.read_text() == "done"


def _slot_job(root, queue, gate):
    gate.wait()
    with R.writer_slot(root):
        queue.put(("start", os.getpid(), time.monotonic()))
        time.sleep(.15)
        queue.put(("end", os.getpid(), time.monotonic()))


def test_writer_slots_are_six_across_processes_not_six_per_owner(tmp_path):
    ctx = multiprocessing.get_context("fork")
    queue, gate = ctx.Queue(), ctx.Event()
    workers = [ctx.Process(target=_slot_job, args=(tmp_path, queue, gate)) for _ in range(9)]
    for process in workers:
        process.start()
    gate.set()
    events = [queue.get(timeout=5) for _ in range(18)]
    for process in workers:
        process.join(timeout=5)
        assert process.exitcode == 0
    active, peak = 0, 0
    for event, _, _at in sorted(events, key=lambda x: x[2]):
        active += 1 if event == "start" else -1
        peak = max(peak, active)
    assert peak <= 6 and peak > 1 and active == 0
