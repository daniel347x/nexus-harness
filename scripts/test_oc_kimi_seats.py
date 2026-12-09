"""Kimi admission on exact fixture identities; no live sessions, credentials or model calls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
import threading
from types import SimpleNamespace

import pytest

import oc_client
import oc_common
import oc_kimi_seats as K
import oc_quick as Q
import oc_seat as S
import oc_seal_status
import oc_view_now
from program_cards import ProgramCards

MODEL = "kimi-code-plan-global/k3.1-pro"
PROG = "[ap:PROG01]"


def session(sid, *, kind="seat", provider=K.PROVIDER, program=PROG, **md):
    return {"id": sid, "agent": "conductor" if kind == "conductor" else "quick-kimi31-max",
            "model": {"providerID": provider, "id": "k3.1-pro", "variant": "max"},
            "metadata": {"kind": kind, "program": program, **md}}


def registry(sid, state="running", number=1):
    return {"number": number, "state": state,
            "execution": {"backend": "opencode", "id": sid, "model": MODEL, "variant": "max"}}


def report(n=4):
    return K.count_open([session(f"ses_{i}") for i in range(n)],
                        {f"ses_{i}": "busy" for i in range(n)}, {})


@pytest.fixture(autouse=True)
def private_admission(tmp_path, monkeypatch):
    monkeypatch.setattr(K, "LOCK_PATH", tmp_path / "admission" / "kimi.lock")
    monkeypatch.setattr(K, "read_count", lambda: pytest.fail("test must supply its count fixture"))


def test_active_and_idle_conductor_union_is_deduplicated_and_provider_exact():
    seats = [session("ses_c", kind="conductor", conductor_n=7), session("ses_busy"),
             session("ses_wait", kind="helper"), session("ses_retry", kind="warm"),
             session("ses_idle"), session("ses_lead", seat_role="lead"), session("ses_helper", kind="helper"),
             session("ses_warm", kind="warm"), session("ses_old", kind="conductor"),
             session("ses_direct", provider="moonshotai"), session("ses_or", provider="openrouter")]
    facts = {PROG: {"running": True, "rows": [registry("ses_c")], "name": "Fixture program"}}
    states = {"ses_busy": "busy", "ses_wait": "bg-wait", "ses_retry": "retry",
              "ses_direct": "busy", "ses_or": "busy"}
    result = K.count_open([*seats, seats[0]], states, facts)
    assert result["known"] and result["count"] == 4
    assert {s["id"] for s in result["seats"]} == {"ses_c", "ses_busy", "ses_wait", "ses_retry"}
    assert next(s for s in result["seats"] if s["id"] == "ses_c")["role"] == "Conductor -007"
    assert K.count_open(seats, {**states, "ses_c": "busy"}, facts)["count"] == 4


@pytest.mark.parametrize("state", ["stopped", "halted", "done"])
def test_stopped_live_rows_never_reserve_an_idle_conductor(state):
    c = session("ses_c", kind="conductor")
    assert K.count_open([c], {}, {PROG: {"running": True, "rows": [registry("ses_c", state)]}})["count"] == 0


def test_terminal_or_sealed_program_releases_idle_conductor_but_not_active_work():
    c = session("ses_c", kind="conductor")
    facts = {PROG: {"running": False, "rows": [registry("ses_c")]}}
    assert K.count_open([c], {}, facts)["count"] == 0
    assert K.count_open([c], {"ses_c": "bg-wait"}, facts)["count"] == 1


@pytest.mark.parametrize("kind", ["seat", "worker", "helper", "warm", "fork"])
def test_inherited_conductor_agent_does_not_turn_an_idle_worker_into_a_conductor(kind):
    worker = session("ses_worker", kind=kind)
    worker["agent"] = "conductor"
    assert K.count_open([worker], {}, {})["count"] == 0
    assert K.count_open([worker], {"ses_worker": "busy"}, {})["count"] == 1


def test_native_model_wins_over_stale_agent_metadata_and_registry():
    c = session("ses_c", kind="conductor", provider="openai", model=MODEL)
    facts = {PROG: {"running": True, "rows": [registry("ses_c")]}}
    assert K.count_open([c], {"ses_c": "busy"}, facts)["count"] == 0
    c["model"] = None
    assert K.count_open([c], {}, facts)["count"] == 1
    c["metadata"]["program"] = None
    assert not K.count_open([c], {"ses_c": "busy"}, {})["known"]


def test_unknown_program_or_model_never_becomes_a_known_zero():
    c = session("ses_c", kind="conductor")
    assert not K.count_open([c], {}, {})["known"]
    assert not K.count_open([c], {}, {PROG: {"running": None}})["known"]
    c["model"] = None
    assert not K.count_open([c], {"ses_c": "busy"}, {})["known"]
    assert K.count_open([c], {}, {}, exclude=["ses_c"])["count"] == 0


def test_limit_is_the_subscription_capability_with_four_as_fallback(monkeypatch):
    import oc_usage_kimi  # noqa: F401
    import oc_usage_api
    caps = oc_usage_api.PROVIDERS["kimi"]["capabilities"]
    assert caps["concurrency_limit"] == K.concurrency_limit() == 4
    monkeypatch.setitem(caps, "concurrency_limit", 6)
    assert K.concurrency_limit() == 6
    for value in (None, True, 0, "4"):
        monkeypatch.setitem(caps, "concurrency_limit", value)
        assert K.concurrency_limit() == 4


@pytest.mark.parametrize("agent,variant,fallback", [
    ("kimi31-max", "max", "sol61-max"), ("kimi31-high", "high", "sol61-high"),
    ("quick-kimi31-max", None, "quick-sol61-max"), ("quick-kimi31-high", None, "quick-sol61-high"),
    (None, "max", "sol61-max")])
def test_full_gate_names_every_counted_identity_limit_and_fallback(agent, variant, fallback, monkeypatch, capsys):
    monkeypatch.setattr(K, "read_count", report)
    with pytest.raises(K.SeatLimit) as error:
        with K.launch_gate(MODEL, agent=agent, variant=variant):
            pytest.fail("a fifth seat started")
    assert error.value.code == 10
    text = capsys.readouterr().out
    assert len(text.splitlines()) == 1
    assert "4 open seats, limit 4" in text and fallback in text
    for i in range(4):
        assert f"{PROG} · worker · ses_{i}" in text


def test_three_admits_and_handoff_excludes_only_its_exact_predecessor(monkeypatch):
    counts = []
    monkeypatch.setattr(K, "read_count", lambda: counts.append(1) or report())
    with K.launch_gate(MODEL, exclude=["ses_0"]):
        pass
    assert counts == [1]
    with pytest.raises(K.SeatLimit):
        with K.launch_gate(MODEL, exclude=["ses_elsewhere"]):
            pytest.fail("an unrelated predecessor was excluded")
    K.require_room(MODEL, snapshot=report(3))


def test_unknown_warns_once_and_non_kimi_has_no_count_or_lock_io(monkeypatch, capsys):
    monkeypatch.setattr(K, "read_count", lambda: {"known": False})
    with K.launch_gate(MODEL):
        pass
    assert capsys.readouterr().out == "⚠️ Kimi Code open count unknown; launch proceeds.\n"
    monkeypatch.setattr(K, "read_count", lambda: pytest.fail("non-Kimi count"))
    K.LOCK_PATH.unlink()
    for model in ("moonshotai/kimi-k3", "openrouter/moonshotai/kimi-k3", "openai/gpt-6.1-sol"):
        with K.launch_gate(model):
            pass
    assert not K.LOCK_PATH.exists()


def test_unknown_lock_also_admits_without_a_second_warning(monkeypatch, capsys):
    K.LOCK_PATH.parent.mkdir()
    K.LOCK_PATH.mkdir()
    with K.launch_gate(MODEL):
        pass
    assert capsys.readouterr().out.count("count unknown") == 1


def test_parallel_starts_recheck_after_the_first_accepted_start(monkeypatch):
    seats, outcomes = report(3)["seats"], []
    barrier = threading.Barrier(2)
    monkeypatch.setattr(K, "read_count", lambda: {"known": True, "seats": deepcopy(seats)})
    def start(i):
        barrier.wait(timeout=5)
        try:
            with K.launch_gate(MODEL):
                seats.append({"id": f"ses_new{i}", "program": PROG, "role": "worker"})
            outcomes.append("started")
        except K.SeatLimit:
            outcomes.append("refused")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(start, range(2)))
    assert sorted(outcomes) == ["refused", "started"] and len(seats) == 4


def test_collection_reuses_boom_inventory_status_and_shells_and_ignores_synthetic_inbox(monkeypatch):
    seats = [session("ses_c", kind="conductor"), session("ses_wait"), session("ses_pending"),
             session("ses_old"), session("ses_busy")]
    monkeypatch.setattr(oc_view_now, "db_sessions", lambda where, params: seats)
    monkeypatch.setattr(oc_client, "oc_status", lambda: (True, {"ses_busy": "busy"}))
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda: {"ses_wait": []})
    def get(path, **kwargs):
        assert path.endswith("/inbox")
        return [{"type": "user"}] if "/ses_pending/" in path else (
            [{"type": "synthetic"}] if "/ses_old/" in path else [])
    monkeypatch.setattr(oc_client, "oc_get", get)
    async def programs(handles):
        assert handles == {PROG}
        return {PROG: {"running": True, "rows": [registry("ses_c")]}}
    monkeypatch.setattr(K, "_programs", programs)
    result = asyncio.run(K._read_count())
    assert result["count"] == 4
    assert {s["id"]: s["reason"] for s in result["seats"]} == {
        "ses_c": "idle Conductor on a live registry row", "ses_wait": "bg-wait",
        "ses_pending": "pending input", "ses_busy": "busy"}


def test_program_reader_uses_live_rows_and_current_card_quick_and_seal_state(monkeypatch, tmp_path):
    class WF:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def read_note(self, _): pytest.fail("no seal pointer to read")
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", WF)
    text = ('```yaml\nprogram_interface:\n  schema_version: 1\n  sessions: []\n'
            '  sessions_archive: "[ap:ARCV01]"\n  seal: null\n```\n')
    root = {"error": None, "archived": False, "note": text}
    async def read_root(wf, handle): return dict(root)
    monkeypatch.setattr(oc_seal_status, "read_root", read_root)
    card = {"result": {"state": "halted", "at": 10}, "resumed_at": 20}
    monkeypatch.setattr(ProgramCards, "load", lambda self, core: card)
    facts = asyncio.run(K._programs({PROG}))[PROG]
    assert facts["running"] is True and facts["rows"] == []
    card["resumed_at"] = 5
    assert asyncio.run(K._programs({PROG}))[PROG]["running"] is False
    card.clear()
    root["note"] += '```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: done\n```\n'
    assert asyncio.run(K._programs({PROG}))[PROG]["running"] is False
    root["note"], root["archived"] = text, True
    assert asyncio.run(K._programs({PROG}))[PROG]["running"] is False
    root["archived"] = False
    async def sealed(*_): return "sealed", "fixture seal"
    monkeypatch.setattr(oc_seal_status, "sealed_now", sealed)
    assert asyncio.run(K._programs({PROG}))[PROG]["running"] is False


@pytest.mark.parametrize("failure", ["inventory", "status", "shells", "workflowy"])
def test_read_failures_are_unknown_and_never_refuse(failure, monkeypatch):
    # Use the real bounded reader, but every source is a local fixture.
    monkeypatch.setattr(K, "read_count", read_count_original)
    monkeypatch.setattr(oc_view_now, "db_sessions", lambda *_: [session("ses_c", kind="conductor")])
    monkeypatch.setattr(oc_client, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda: {})
    monkeypatch.setattr(oc_client, "oc_get", lambda *_, **__: [])
    def down(*_, **__): raise ConnectionError("fixture source down")
    if failure == "inventory":
        monkeypatch.setattr(oc_view_now, "db_sessions", lambda *_: None)
        monkeypatch.setattr(oc_client, "oc_list", down)
    elif failure == "status":
        monkeypatch.setattr(oc_client, "oc_status", lambda: (False, {}))
    elif failure == "shells":
        monkeypatch.setattr(oc_client, "oc_running_shells", down)
    else:
        async def programs(_): raise ConnectionError("fixture Workflowy down")
        monkeypatch.setattr(K, "_programs", programs)
    assert K.read_count()["known"] is False
    with K.launch_gate(MODEL):
        pass


read_count_original = K.read_count


@pytest.fixture
def starters(tmp_path, monkeypatch):
    effects, calls = [], []
    quick = tmp_path / "quick"
    quick.mkdir()
    (quick / "AGENTS.md").write_text("Fixture quick worker instructions.\n")
    monkeypatch.setattr(S, "QUICK_DIR", str(quick))
    for name in ("guard_socket", "validate_quick_runtime", "validate_cast_runtime", "wait_quick_mcp", "seal_warning"):
        monkeypatch.setattr(S, name, lambda *_, **__: None)
    monkeypatch.setattr(S, "SocketRunNumber", lambda *_: None)
    monkeypatch.setattr(S, "socket_title", lambda socket, *_, **__: socket)
    monkeypatch.setattr(S, "conductor_of", lambda *_: None)
    monkeypatch.setattr(S, "manager_session", lambda: "001")
    monkeypatch.setattr(S, "stamp_sender", lambda: ("terminal", "unknown"))
    monkeypatch.setattr(S, "oc_create_session", lambda **_: effects.append("create") or (200, {"id": "ses_new"}))
    monkeypatch.setattr(S, "fork_session", lambda *_, **__: effects.append("fork") or "ses_new")
    monkeypatch.setattr(S, "send", lambda *_, **__: effects.append("send"))
    monkeypatch.setattr(S, "set_model", lambda *_, **__: effects.append("switch"))
    monkeypatch.setattr(S, "render_snapshot", lambda *_, **__: "Fixture reading.")
    monkeypatch.setattr(S, "base_id", lambda *_: "sb-fixture")
    monkeypatch.setattr(S, "map_lock", lambda: nullcontext())
    monkeypatch.setattr(S, "read_map", lambda: {})
    monkeypatch.setattr(S, "write_map", lambda *_: effects.append("map"))
    monkeypatch.setattr(S, "warm", lambda *_, **__: effects.append("warm") or ("ses_new", {}))
    monkeypatch.setattr(S, "session_of", lambda _: None)
    monkeypatch.setattr(K, "read_count", lambda: calls.append("count") or report())
    return effects, calls


@pytest.mark.parametrize("path", ["quick", "helper", "dispatch", "lead", "base"])
def test_fresh_starters_gate_once_before_any_session_side_effect(path, starters, monkeypatch):
    effects, calls = starters
    monkeypatch.setattr(S, "quick_parent", lambda handle: (handle, PROG))
    with pytest.raises(K.SeatLimit):
        if path in ("quick", "helper"):
            S.start_quick(agent="quick-kimi31-max", socket="[ap:JOB001]", program=PROG, force=True,
                          parent_seat="ses_parent" if path == "helper" else None)
        elif path in ("dispatch", "lead"):
            S.start_dispatch(agent="kimi31-max", socket="[ap:JOB001]", program=PROG, force=True, lead=path == "lead")
        else:
            S.create_base(program=PROG, agent="kimi31-max", model=MODEL, role="lead", maps=[], skyview=None,
                          skyview_note="", lines=[], label=None, conductor=None)
    assert calls == ["count"] and effects == []


def test_reusing_an_existing_base_is_not_a_start(starters, monkeypatch):
    effects, calls = starters
    monkeypatch.setattr(S, "read_map", lambda: {"sb-fixture": "ses_existing"})
    monkeypatch.setattr(S, "session_of", lambda _: {"id": "ses_existing"})
    assert S.create_base(program=PROG, agent="kimi31-max", model=MODEL, role="lead", maps=[], skyview=None,
                         skyview_note="", lines=[], label=None, conductor=None) == ("sb-fixture", "ses_existing", False)
    assert not effects and not calls


@pytest.mark.parametrize("path", ["sb", "prepass", "quick fork", "resume"])
def test_inherited_and_resumed_native_kimi_are_gated(starters, monkeypatch, path):
    effects, calls = starters
    source = session("ses_source", seat_role="lead", role="lead", socket="[ap:BASE01]", model=MODEL, agent="kimi31-max")
    source["time"] = {"created": 1}
    source["metadata"].update(variant="max")
    monkeypatch.setattr(S, "base_session", lambda _: source)
    monkeypatch.setattr(S, "session_of", lambda _: source)
    monkeypatch.setattr(S, "oc_request", lambda *_, **__: (200, source))
    monkeypatch.setattr(S, "resolve_sid", lambda sid: sid)
    monkeypatch.setattr(S, "oc_messages", lambda _: [{"id": "msg_boundary", "type": "idle"}])
    monkeypatch.setattr(S, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(S, "busy_seats_on_socket", lambda _: (True, []))
    monkeypatch.setattr(S, "wait_phase", lambda _: ("done", None, None))
    monkeypatch.setattr(S, "seat_context", lambda *_, **__: (0, 1000000, .7))
    with pytest.raises(K.SeatLimit):
        if path in ("sb", "prepass"):
            a = SimpleNamespace(base="sb-fixture" if path == "sb" else "ses_source", socket="[ap:JOB001]",
                                model=None, variant=None, target=None, force=True, parent_seat=None, title=None,
                                no_wait=True, timeout=1)
            S.cmd_fork(a)
        elif path == "quick fork":
            S.start_quick_fork(source="ses_source", before="msg_boundary", socket="[ap:JOB001]", program=PROG)
        else:
            a = SimpleNamespace(sid="ses_source", socket="[ap:JOB001]", model=None, variant=None, check_only=False,
                                window=None, land_by=None, force=True, no_wait=True, timeout=1)
            S.cmd_resume(a)
    assert calls == ["count"] and effects == []


def test_quick_fork_final_non_kimi_override_never_checks_the_kimi_plan(starters, monkeypatch):
    effects, calls = starters
    monkeypatch.setattr(S, "resolve_sid", lambda sid: sid)
    monkeypatch.setattr(S, "session_of", lambda _: session("ses_source"))
    monkeypatch.setattr(S, "oc_messages", lambda _: [{"id": "msg_boundary"}])
    def unreadable_socket():
        raise OSError("Fixture socket unavailable")
    monkeypatch.setattr(S, "Workflowy", unreadable_socket)
    S.start_quick_fork(source="ses_source", before="msg_boundary", socket="[ap:JOB001]",
                       model="openai/gpt-6.1-sol#high")
    assert effects == ["fork", "switch", "send"] and not calls


@pytest.fixture
def quick_cli(tmp_path, monkeypatch):
    events, notes, commands = [], [], []
    job = tmp_path / "job.md"
    job.write_text("## Task\nFixture quick job.\n")
    async def check(*_): return {"parent": {"uuid": "fixture-parent"}, "maps": []}
    async def home(*_):
        events.append("home")
        return PROG, "fixture-root", "[ap:JOB001]"
    async def write(root, note, **kwargs):
        events.append("root")
        notes.append(note)
    def worker(**_):
        events.append("worker")
        return "ses_worker"
    def launch(cmd, **_):
        import oc_receipt
        events.append("conductor")
        commands.append(cmd)
        stdout = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session="ses_conductor", allocation="created", ignited=True, bound=True)) + "\n"
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
    monkeypatch.setattr(Q, "check", check)
    monkeypatch.setattr(Q, "create_home", home)
    monkeypatch.setattr(Q, "write_root", write)
    monkeypatch.setattr(Q, "check_runtimes", lambda *_, **__: None)
    monkeypatch.setattr(Q, "load_config", lambda: {"manager_session": "001"})
    monkeypatch.setattr(S, "start_quick", worker)
    monkeypatch.setattr(S, "start_quick_fork", worker)
    monkeypatch.setattr(Q, "resolve_sid", lambda sid: sid)
    monkeypatch.setattr(Q, "oc_messages", lambda _: [{"id": "u", "type": "user"}, {"id": "a", "type": "assistant"}])
    monkeypatch.setattr(Q.subprocess, "run", launch)
    base = ["oc_quick.py", "--parent", "[ap:PARENT]", "--title", "Fixture job", "--job", str(job),
            "--authority", "Dan's fixture authority", "--purpose", "Fixture purpose.", "--row", "IMPL.primary",
            "--no-map"]
    def run(*args):
        monkeypatch.setattr(Q.sys, "argv", [*base, *args])
        return Q.main()
    return SimpleNamespace(run=run, events=events, notes=notes, commands=commands)


@pytest.mark.parametrize("args", [
    ("--route", "fresh", "--worker", "quick-kimi31-max"),
    ("--route", "scouted", "--model", MODEL, "--variant", "max"),
    ("--route", "fork", "--fork-from", "ses_manager", "--model", MODEL, "--variant", "max")])
def test_quick_program_refuses_a_known_full_selected_model_before_writes(quick_cli, monkeypatch, args):
    calls = []
    monkeypatch.setattr(K, "read_count", lambda: calls.append(1) or report())
    with pytest.raises(K.SeatLimit):
        quick_cli.run(*args)
    assert calls == [1] and not quick_cli.events


def test_quick_program_does_not_double_count_existing_seats_for_two_kimi_choices(quick_cli, monkeypatch):
    calls = []
    monkeypatch.setattr(K, "read_count", lambda: calls.append(1) or report(3))
    # Only the count NOW decides this preview. The real starters each recheck;
    # the first seat may finish before the second starts, so do not predict an overlap.
    assert quick_cli.run("--route", "fresh", "--worker", "quick-kimi31-max", "--model", MODEL, "--variant", "max") == 0
    assert calls == [1] and quick_cli.events == ["home", "worker", "root", "conductor"]


def test_quick_program_keeps_opus_default_and_explicit_kimi_override(quick_cli, monkeypatch):
    assert quick_cli.run("--route", "fresh") == 0
    assert quick_cli.commands[-1][quick_cli.commands[-1].index("--model") + 1] == Q.DEFAULT_MODEL
    assert Q.DEFAULT_MODEL == "anthropic/claude-opus-5-5"
    monkeypatch.setattr(K, "read_count", lambda: report(3))
    assert quick_cli.run("--route", "scouted", "--model", MODEL, "--variant", "max") == 0
    assert quick_cli.commands[-1][quick_cli.commands[-1].index("--model") + 1] == MODEL


def test_quick_fork_fallback_agent_is_not_a_started_kimi_seat(quick_cli):
    assert quick_cli.run("--route", "fork", "--fork-from", "ses_manager", "--worker", "quick-kimi31-max") == 0


def test_scouted_future_worker_is_not_a_new_kimi_start_at_program_birth(quick_cli):
    assert quick_cli.run("--route", "scouted", "--worker", "quick-kimi31-max") == 0
    assert quick_cli.events == ["home", "root", "conductor"]


def test_quick_program_preserves_worker_limit_race_exit_and_seeded_record(quick_cli, monkeypatch):
    monkeypatch.setattr(K, "read_count", lambda: report(3))
    def full(**_): raise K.SeatLimit()
    monkeypatch.setattr(S, "start_quick", full)
    assert quick_cli.run("--route", "fresh", "--worker", "quick-kimi31-max") == 10
    assert quick_cli.events == ["home", "root"]
    assert "Kimi Code worker refused" in quick_cli.notes[0]


def test_quick_program_preserves_conductor_limit_race_exit(quick_cli, monkeypatch):
    monkeypatch.setattr(K, "read_count", lambda: report(3))
    monkeypatch.setattr(Q.subprocess, "run", lambda *_, **__: SimpleNamespace(
        returncode=10, stdout="Kimi Code launch refused: fixture limit.\n", stderr=""))
    assert quick_cli.run("--route", "scouted", "--model", MODEL, "--variant", "max") == 10
