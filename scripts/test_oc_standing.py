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


def test_the_launch_prompt_is_filled_from_the_role_template():
    """handover.fill: the role's template with {number}, {page} and {predecessor} filled, and the carry below it."""
    from engine.seats.handover import FIRST, PAGE_SLOT, fill
    from engine.seats.tenures import Tenure

    template = ("You are **{number}**, Dan's allocator: your page is {page}. Your predecessor: {predecessor}. "
                "Read your job page.")
    first = fill(template, title="Allocator-001", predecessor=None)
    assert first == ("You are **Allocator-001**, Dan's allocator: your page is " + PAGE_SLOT +
                     ". Your predecessor: " + FIRST + ". Read your job page.")
    predecessor = Tenure("allocator", 1, "Allocator-001", ALLOCATOR_ID, "claude", "[ap:9RVJM0]", 1.0)
    later = fill(template, title="Allocator-002", predecessor=predecessor, carry="Two items wait; 5 runs.")
    assert later.startswith("You are **Allocator-002**, Dan's allocator: your page is {{new session page}}. "
                            "Your predecessor: Allocator-001 (page [ap:9RVJM0]).")
    assert later.endswith("## From your predecessor\n\nTwo items wait; 5 runs.")
    with pytest.raises(ValueError, match="launch template is empty"):
        fill("  ", title="Allocator-003", predecessor=predecessor)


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
    """Seats' tenures for both roles (the store is who holds them), a boot after both started, and fakes."""
    from engine.seats import handover, Seats

    now = time.time()
    s = Seats.open()
    s.hand_over("inbox", to=INBOX_ID, page="[ap:P4IUX5]", now=now - 7200)
    s.hand_over("allocator", to=ALLOCATOR_ID, page="[ap:9RVJM0]", now=now - 7200)
    monkeypatch.setattr(allocator, "STATE_DIR", tmp_path / "allocator")
    monkeypatch.setattr(inbox, "STATE_DIR", tmp_path / "inbox")
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(standing, "boot_time", lambda: now - 3600)   # both conversations predate this boot
    monkeypatch.setattr(standing, "read_session", lambda sid, **_k: standing.SessionReading(
        True, "alive", model="anthropic/claude-opus-5-5" if sid == ALLOCATOR_ID else None))
    calls = []

    def bands():
        return {"claude": "wall", "chatgpt": "cold", "grok": "on line"}, "14:19 UTC", None

    monkeypatch.setattr(posture, "read_bands", bands)
    monkeypatch.setattr(posture, "read_ladders", lambda: ({"allocator_agent": {
        "preferred": ["opus55-max", "fable52-max"], "last_resort": ["sol62-high"]}}, posture.LADDERS_PAGE))

    class Starter:
        """A prepared handover's world: the template, its page and the seat start, recorded (never a live seat)."""

        def pick(self, role):
            return "quick-sol62-high", "fable52-max (claude wall)"

        def template(self, role):
            return ("You are **{number}**, Dan's allocator: your page is {page}. Your predecessor: {predecessor}. "
                    "Read your job page, then `oc.sh standing holder allocator`.")

        def page(self, role, title, text):
            calls.append(("page", title, text))
            return "[ap:NEW77]"

        def start(self, role, page, title, agent, *, explicit):
            calls.append(("start", role.name, page, title, agent, explicit))
            return "ses_successor0002"

    monkeypatch.setattr(handover, "RealStarter", Starter)
    monkeypatch.setattr(standing, "wake", lambda item: calls.append(("wake", item["session"])))
    return calls


def test_dry_run_is_read_only_and_reports_both_actions_as_json(recovery, capsys):
    assert standing.main(["ensure", "--dry-run", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    woke, successor = output["agents"]
    assert output["dry_run"] and woke["action"] == "wake" and successor["action"] == "successor"
    assert successor["family"] == "claude" and successor["next_title"] == "Allocator-002"
    assert successor["next_agent"] == "quick-sol62-high" and "fable52-max (claude wall)" in successor["pick"]
    assert recovery == []                     # nothing woken, written or started


def test_apply_wakes_the_inbox_and_hands_the_allocator_over_through_seats(recovery, capsys):
    from engine.seats import Seats

    assert standing.main(["ensure"]) == 0
    first, second = capsys.readouterr().out.splitlines()
    assert "Inbox-001: woke" in first and "Allocator-001: started Allocator-002 [ap:NEW77]" in second
    assert recovery[0] == ("wake", INBOX_ID)
    page_call = next(entry for entry in recovery if entry[0] == "page")
    assert page_call[1] == "Allocator-002" and "You are **Allocator-002**" in page_call[2]
    assert ("start", "allocator", "[ap:NEW77]", "Allocator-002", "quick-sol62-high", True) in recovery
    holder = Seats.open().holder("allocator")
    assert (holder.title, holder.session) == ("Allocator-002", "ses_successor0002")


def test_a_failed_start_leaves_the_old_holder_in_place(recovery, monkeypatch):
    from engine.seats import handover, Seats

    def start(self, role, page, title, agent, *, explicit):
        raise RuntimeError("send failed")
    monkeypatch.setattr(handover.RealStarter, "start", start)
    _, successor = standing.ensure(dry_run=False)
    assert successor["outcome"] == "error" and successor["error"] == "send failed"
    assert Seats.open().holder("allocator").session == ALLOCATOR_ID   # nothing was stood down or replaced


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
