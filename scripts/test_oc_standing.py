"""Standing recovery from fake status, bands, Workflowy and launcher receipts; nothing goes to a live agent."""
import json
import time
from types import SimpleNamespace

import pytest

import oc_allocator_agent as allocator
import oc_common
import oc_inbox_agent as inbox
import oc_seat_posture as posture
import oc_standing as standing

INBOX_ID = "ses_inbox0001"
ALLOCATOR_ID = "cc-00000000-0000-0000-0000-000000000005"
INBOX_PROMPT = """You are **Inbox-001**, Dan's inbox agent: a standing OpenCode session, alone in this job. Your page is [ap:P4IUX5]; your job page is [ap:Z08PJ3].

Settle the queue, then arm your bell. You have no predecessor."""
ALLOCATOR_PROMPT = """## 🎛️ STATE · Allocator-005
- **mode:** DRY RUN per the Manager
- **wakes:** 1

---

You are **Allocator-005**, Dan's allocator agent: a top-level Claude Code session on Opus 5.5 max, alone in this job. Your page is [ap:9RVJM0]; your job page is [ap:51IP7G]. Your predecessor is Allocator-004 (page [ap:R7RI2Z]): read it, then run your first wake. You are in **live** mode (Manager-Session-305 rules [ap:VTV6ZY]); only Dan's word relayed by the Manager changes the mode. Your job is to decide."""


@pytest.mark.parametrize("state,alive,stood_down,band,boot_at,can_resume,action", [
    ("covering", True, None, "cold", 10, False, "leave"),
    ("covering", True, None, "hot", 10, False, "leave"),
    ("starting", True, None, "cold", 10, False, "leave"),
    ("overdue", True, None, "hot", 10, False, "wake"),
    ("stopped", True, None, "cold", 10, False, "wake"),
    ("overdue", False, None, "cold", 10, True, "wake"),
    ("covering", True, None, "cold", 50, False, "wake"),
    ("covering", True, None, "wall", 10, False, "successor"),
    ("overdue", False, None, None, 10, False, "successor"),
    ("stopped", False, 23, "wall", 50, False, "leave"),
    ("covering", None, None, None, 10, False, "leave"),
    ("overdue", None, None, None, 10, False, "wake"),
])
def test_recovery_plan(state, alive, stood_down, band, boot_at, can_resume, action):
    status = {"status": state, "session": INBOX_ID, "title": "Inbox-001", "page": "[ap:P4IUX5]",
              "alive": alive, "started_at": 20, "last_wake_at": 30, "stopped_at": stood_down, "reason": "status detail"}
    item = standing.plan("inbox_agent", status, family="grok", band=band, boot_at=boot_at, can_resume=can_resume)
    assert item["action"] == action
    if stood_down:
        assert "deliberately stood down" in item["reason"]
    if alive is None:
        assert "liveness unknown" in item["reason"]


def test_never_registered_is_not_a_successor():
    assert standing.plan("inbox_agent", {"status": "stopped", "reason": "never registered"},
                         family=None, band=None, boot_at=None)["action"] == "leave"


def test_copy_current_allocator_mode_and_only_the_launch_prompt():
    old, prompt = standing.successor_prompt(ALLOCATOR_PROMPT, "Allocator", "[ap:9RVJM0]", "Allocator-006")
    assert old == "Allocator-005"
    assert prompt.startswith("You are **Allocator-006**") and f"Your page is {standing.PAGE_SLOT}" in prompt
    assert "Your predecessor is Allocator-005 (page [ap:9RVJM0])" in prompt
    assert "Allocator-004" not in prompt and "Opus 5.5" not in prompt
    assert "You are in **dry run** mode" in prompt and "Your job is to decide." in prompt
    assert "STATE" not in prompt and "your job page is [ap:51IP7G]" in prompt


def test_inbox_prompt_can_be_used_again_after_a_successor():
    _, first = standing.successor_prompt(INBOX_PROMPT, "Inbox", "[ap:P4IUX5]", "Inbox-002")
    first = first.replace(standing.PAGE_SLOT, "[ap:INBX02]")
    old, second = standing.successor_prompt(first, "Inbox", "[ap:INBX02]", "Inbox-003")
    assert old == "Inbox-002" and "Your predecessor is Inbox-002 (page [ap:INBX02])." in second
    assert "Inbox-001" not in second and second.count("Your predecessor is") == 1


def test_read_both_backends_without_guessing_missing_or_legacy_agents(monkeypatch):
    import oc_backend
    import oc_client

    record = {"actual_model": "claude-fable-5-2", "requested_model": "claude-opus-5-5", "owner": "gone",
              "state": "exited", "last_input_uuid": "test"}
    monkeypatch.setattr(oc_backend, "connect", lambda **_k: SimpleNamespace(call=lambda *_a, **_k: record))
    claude = standing.read_session(ALLOCATOR_ID)
    assert claude.alive is False and claude.can_resume and claude.model == "anthropic/claude-fable-5-2"
    assert standing.read_session(ALLOCATOR_ID, resumable=True).alive
    record["archived"] = {"at": 10}
    assert not standing.read_session(ALLOCATOR_ID, resumable=True).can_resume
    record["archived"] = None
    record["owner"] = "unknown"
    assert standing.read_session(ALLOCATOR_ID).alive is None

    def fake_request(verb, path, timeout):
        assert (verb, path, timeout) == ("GET", f"/api/session/{INBOX_ID}", 5)
        return 200, {"id": INBOX_ID, "metadata": {"agent": "quick-grok47sub-high", "model": "xai/grok-4.7"}}

    monkeypatch.setattr(oc_client, "oc_request", fake_request)
    assert standing.read_session(INBOX_ID) == standing.SessionReading(
        True, "alive (OpenCode)", "quick-grok47sub-high", "xai/grok-4.7")
    monkeypatch.setattr(oc_client, "oc_request", lambda *_a, **_k: (404, {}))
    assert standing.read_session(INBOX_ID).alive is False
    monkeypatch.setattr(oc_client, "oc_request", lambda *_a, **_k: (503, {}))
    assert standing.read_session(INBOX_ID).alive is None


@pytest.fixture
def recovery(monkeypatch, tmp_path):
    now = time.time()
    monkeypatch.setattr(allocator, "STATE_DIR", tmp_path / "allocator")
    allocator.save({"current": ALLOCATOR_ID, "sessions": {ALLOCATOR_ID: {
        "title": "Allocator-005", "page": "[ap:9RVJM0]", "last_wake_at": now, "next_wake_at": now + 3000,
    }}})  # an older registration has no `agent` field
    inbox.save({"current": INBOX_ID, "sessions": {INBOX_ID: {
        "title": "Inbox-001", "page": "[ap:P4IUX5]", "agent": "quick-grok47sub-high", "started_at": now - 7200,
    }}})
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(standing, "boot_time", lambda: None)
    monkeypatch.setattr(standing, "read_session", lambda sid, **_k: standing.SessionReading(
        True, "alive", model="anthropic/claude-opus-5-5" if sid == ALLOCATOR_ID else None))
    calls = []

    def bands():
        calls.append("posture")
        return {"claude": "wall", "chatgpt": "cold", "grok": "on line"}, "14:19 UTC", None

    monkeypatch.setattr(posture, "read_bands", bands)
    monkeypatch.setattr(posture, "read_ladders", lambda: ({"allocator_agent": {
        "preferred": ["opus55-max", "fable52-max"], "last_resort": ["sol62-high"]}}, posture.LADDERS_PAGE))

    class Workflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def read_note(self, handle):
            calls.append(("note", handle))
            assert handle == "[ap:9RVJM0]"
            return "Allocator-005", ALLOCATOR_PROMPT

        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            if verb == "dock.peek":
                assert params["dock_handle"] == "[ap:5HJ140]"
                return json.dumps({"success": True, "rows": [{"name": "[ap:NEW66] Allocator-006"}]})
            if verb == "point.capture":
                assert params["name"] == "Allocator-007" and params["ap_id"] == "auto"
                assert "Your predecessor is Allocator-005" in params["content"]
                return json.dumps({"success": True, "ap_id": "NEW77"})
            if verb == "edit":
                assert params["node_handle"] == "[ap:NEW77]" and not params.get("note")
                assert params["note_replace"] == "Your page is [ap:NEW77]"
                return json.dumps({"success": True, "edits_applied": 1})
            raise AssertionError(f"unexpected operation: {verb}")

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", Workflowy)
    monkeypatch.setattr(standing, "wake", lambda item: calls.append(("wake", item["session"])))
    monkeypatch.setattr(standing, "command", lambda argv, **kw: calls.append(("command", argv, kw)))
    return calls


def test_dry_run_is_read_only_and_reports_both_actions_as_json(recovery, capsys):
    assert standing.main(["ensure", "--dry-run", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    woke, successor = output["agents"]
    assert output["dry_run"] and woke["action"] == "wake" and successor["action"] == "successor"
    assert successor["family"] == "claude" and successor["next_title"] == "Allocator-007"
    assert successor["next_agent"] == "quick-sol62-high" and "fable52-max (claude wall)" in successor["pick"]
    assert recovery == ["posture", ("note", "[ap:9RVJM0]"), ("anchor", "dock.peek", {
        "dock_handle": "[ap:5HJ140]", "detail": "full", "include_completed": True})]


def test_apply_uses_the_existing_launch_and_stand_down_paths_after_the_page_edit(recovery, capsys):
    assert standing.main(["ensure"]) == 0
    first, second = capsys.readouterr().out.splitlines()
    assert "Inbox-001: woke" in first and "Allocator-005: started Allocator-007 [ap:NEW77]" in second
    assert recovery[1] == ("wake", INBOX_ID)
    assert [(e[0], e[1]) for e in recovery[4:6]] == [("anchor", "point.capture"), ("node", "edit")]
    assert recovery[-2:] == [
        ("command", ["allocator_agent", "start", "--page", "[ap:NEW77]", "--title", "Allocator-007",
                     "--successor-of", ALLOCATOR_ID, "--agent", "quick-sol62-high"], {"selected": True}),
        ("command", ["allocator_agent", "stop", "--session", ALLOCATOR_ID], {}),
    ]


def test_failed_launch_leaves_the_old_session_unstopped(recovery, monkeypatch):
    def command(argv, **_kw):
        assert argv[1] == "start"
        raise RuntimeError("send failed")

    monkeypatch.setattr(standing, "command", command)
    _, successor = standing.ensure(dry_run=False)
    assert successor["outcome"] == "error" and successor["next_page"] == "[ap:NEW77]"
    assert successor["error"] == "send failed"


@pytest.mark.parametrize("role,target", [
    ("inbox_agent", ["--manager", "inbox"]),
    ("allocator_agent", ["[ap:PAGE01]", "--sid", ALLOCATOR_ID, "--socket", "[ap:PAGE01]", "--force", "--no-reminder"]),
])
def test_wake_uses_the_documented_steer_from_a_boot_terminal(monkeypatch, role, target):
    import oc_managers
    import oc_seat

    async def newest():
        return 308

    monkeypatch.setattr(oc_managers, "caller_identity", lambda: {})
    monkeypatch.setattr(oc_common, "newest_manager_session", newest)
    seen = []

    def wait_mcp(*, max_s):
        seen.append(max_s)
        raise SystemExit("cold connection")

    monkeypatch.setattr(oc_seat, "wait_quick_mcp", wait_mcp)

    def command(argv, *, text):
        assert argv == ["steer", *target, "--session", "308", "--asks", "--file", "-"]
        assert text.startswith("Standing agent recovery:") and "re-arm" in text.lower()

    monkeypatch.setattr(standing, "command", command)
    item = {"role": role, "page": "[ap:PAGE01]", "session": INBOX_ID if role == "inbox_agent" else ALLOCATOR_ID}
    standing.wake(item)
    if role == "inbox_agent":
        assert seen == [30] and "cold connection" in item["warning"]
    else:
        assert not seen and "warning" not in item


def test_boot_wait_retries_until_the_tab_answers_or_the_short_budget_expires():
    clock = [0]
    probes = iter(["OpenCode is not answering", "the Claude host is not answering", "no Workflowy tab is connected", None])

    def sleep(seconds):
        clock[0] += seconds

    assert standing.wait_ready(lambda: next(probes), seconds=20, clock=lambda: clock[0], sleep=sleep) is None
    assert clock == [15]
    assert standing.wait_ready(lambda: "no Workflowy tab is connected", seconds=2,
                               clock=lambda: clock[0], sleep=sleep) == "no Workflowy tab is connected"
    assert clock == [17]
