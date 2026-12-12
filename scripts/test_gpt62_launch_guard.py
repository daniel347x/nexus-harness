"""Offline coverage of Dan's launch-only ruling and both explicit replay overrides."""
import contextlib
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import gpt62_launch_guard as guard
import oc_quick
import oc_seat


@pytest.fixture
def refusing(monkeypatch):
    monkeypatch.setattr(guard, "WARNING_ONLY", False)
    monkeypatch.delenv("OC_ALLOW_GPT62", raising=False)


@pytest.mark.parametrize("model,twin", [
    ("openai/gpt-6.2-sol#max", "openai/gpt-6.1-sol#max"),
    ("openai/gpt-6.2-sol-fast#low", "openai/gpt-6.1-sol-fast#low"),
    ("openai/gpt-6.2-astra#high", "openai/gpt-6-astra#high"),
    ("openrouter/openai/gpt-6.2-sol#xhigh", "openrouter/openai/gpt-6.1-sol#xhigh"),
    ("openrouter/openai/gpt-6.2-astra#max", "openrouter/openai/gpt-6-astra#max"),
])
def test_exact_older_model_twin_retains_route_tier_and_effort(model, twin):
    assert guard.gpt61_twin(model) == twin


@pytest.mark.parametrize("model", [
    None, "openai/gpt-6.1-sol-fast#max", "openai/gpt-6-astra#max",
    "openrouter/openai/gpt-6.1-sol#high", "anthropic/claude-opus-5-5#max",
    "other/gpt-6.2-sol#high", "openrouter/another/gpt-6.2-sol#high",
])
def test_unaffected_models_do_not_warn_or_refuse(model, refusing, capsys):
    guard.check_launch(model)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("agent,twin", [
    ("sol62-xhigh-or", "sol61-xhigh-or"),
    ("quick-sol62-fast-max", "quick-sol61-fast-max"),
    ("astra62-max-or", "astra-max-or"),
    ("quick-astra62-low", "quick-astra-low"),
])
def test_refusal_is_one_line_with_dans_ruling_and_the_exact_agent_twin(agent, twin, refusing):
    with pytest.raises(SystemExit) as error:
        guard.check_launch("openai/gpt-6.2-sol#high", agent=agent)
    text = str(error.value)
    assert len(text.splitlines()) == 1
    assert 'Dan, Manager-Session-330 [ap:TP7NN2]' in text
    assert "We're not going to be using GPT-6.2 under any circumstances, for any role, period." in text
    assert f"agent {twin}" in text
    assert "openai/gpt-6.1-sol#high" in text


@pytest.mark.parametrize("override", ["flag", "environment"])
def test_only_explicit_replay_overrides_admit_the_model(override, refusing, capsys):
    guard.check_launch("openai/gpt-6.2-sol-fast#max", allow_gpt62=override == "flag",
                       environ={"OC_ALLOW_GPT62": "1"} if override == "environment" else {})
    assert capsys.readouterr().out == ""
    for value in ("0", "true", "", "yes"):
        with pytest.raises(SystemExit):
            guard.check_launch("openai/gpt-6.2-sol", environ={"OC_ALLOW_GPT62": value})


def test_running_cast_exception_warns_without_changing_the_model(monkeypatch, capsys):
    monkeypatch.setattr(guard, "WARNING_ONLY", True)
    model = {"providerID": "openai", "id": "gpt-6.2-astra", "variant": "max"}
    guard.check_launch(model, agent="quick-astra62-max", environ={})
    text = capsys.readouterr().out
    assert len(text.splitlines()) == 1
    assert "Warning only" in text and "[ap:58NKE4]" in text
    assert "openai/gpt-6-astra#max" in text and "agent quick-astra-max" in text
    assert model == {"providerID": "openai", "id": "gpt-6.2-astra", "variant": "max"}


@pytest.mark.parametrize("kind,agent", [("quick", "quick-sol62-xhigh"), ("dispatch", "sol62-xhigh")])
def test_fresh_starters_check_the_resolved_model_before_native_creation(kind, agent, refusing, monkeypatch, tmp_path):
    quick_home = tmp_path / "managed-quick-worker"
    quick_home.mkdir()
    (quick_home / "AGENTS.md").write_text("Offline quick-worker doctrine.\n", encoding="utf-8")
    monkeypatch.setattr(oc_seat, "QUICK_DIR", quick_home)
    created = Mock()
    monkeypatch.setattr(oc_seat, "SocketRunNumber", lambda *a: None)
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *a: None)
    monkeypatch.setattr(oc_seat, "oc_create_session", created)
    with pytest.raises(SystemExit, match="openai/gpt-6.1-sol#max"):
        starter = oc_seat.start_quick if kind == "quick" else oc_seat.start_dispatch
        starter(agent=agent, socket="[ap:SOCKET]", program="[ap:PROG01]", variant="max")
    created.assert_not_called()


def test_new_base_is_checked_but_reusing_an_existing_base_starts_nothing(refusing, monkeypatch):
    monkeypatch.setattr(oc_seat, "render_snapshot", lambda *a, **kw: "Shared reading")
    monkeypatch.setattr(oc_seat, "map_lock", contextlib.nullcontext)
    monkeypatch.setattr(oc_seat, "read_map", lambda: {})
    monkeypatch.setattr(oc_seat, "session_of", lambda sid: None)
    warm = Mock()
    monkeypatch.setattr(oc_seat, "warm", warm)
    kwargs = dict(program="[ap:PROG01]", agent="sol62-xhigh", model="openai/gpt-6.2-sol", role="lead",
                  maps=[], skyview=None, skyview_note="", lines=[], label=None, conductor=None, variant="xhigh")
    with pytest.raises(SystemExit, match="openai/gpt-6.1-sol#xhigh"):
        oc_seat.create_base(**kwargs)
    warm.assert_not_called()
    monkeypatch.setattr(oc_seat, "read_map", lambda: {oc_seat.base_id("Shared reading", "sol62-xhigh",
                                                                  "openai/gpt-6.2-sol", "xhigh"): "ses_existing"})
    monkeypatch.setattr(oc_seat, "session_of", lambda sid: {"id": sid})
    assert oc_seat.create_base(**kwargs)[1:] == ("ses_existing", False)
    warm.assert_not_called()


def prepare_fork(monkeypatch):
    monkeypatch.setattr(oc_seat, "SocketRunNumber", lambda *a: None)
    monkeypatch.setattr(oc_seat, "conductor_of", lambda *a: None)
    monkeypatch.setattr(oc_seat, "title_prefix", lambda *a: "")
    monkeypatch.setattr(oc_seat, "socket_title", lambda *a, **kw: "Job")
    # An empty stamp; the fork's metadata is then written by engine.meta.vocab, the one vocabulary (spec [ap:VXED27]
    # §25 M2). It is pure, so it runs for real here: there is no second stamp merge to stand in for.
    monkeypatch.setattr(oc_seat, "launch_stamp_for", lambda **kw: {})
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "330")
    native_fork = Mock()
    monkeypatch.setattr(oc_seat, "fork_session", native_fork)
    return native_fork


def test_manifest_fork_checks_inherited_model_before_copying(refusing, monkeypatch):
    native_fork = prepare_fork(monkeypatch)
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket", lambda *a: (True, []))
    monkeypatch.setattr(oc_seat, "base_session", lambda *a: {
        "id": "ses_base", "metadata": {"agent": "sol62-xhigh", "model": "openai/gpt-6.2-sol",
                                      "variant": "xhigh", "program": "[ap:PROG01]", "role": "lead"}})
    args = SimpleNamespace(base="sb_base", socket="[ap:SOCKET]", parent_seat=None, title=None,
                           no_wait=True, timeout=1, variant="max")
    with pytest.raises(SystemExit, match="openai/gpt-6.1-sol#max"):
        oc_seat.cmd_fork(args)
    native_fork.assert_not_called()


def test_quick_fork_checks_final_model_not_the_source_agent_name(refusing, monkeypatch):
    native_fork = prepare_fork(monkeypatch)
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda value: value)
    monkeypatch.setattr(oc_seat, "session_of", lambda *a: {
        "id": "ses_base", "agent": "manager-gpt",
        "model": {"providerID": "openai", "id": "gpt-6.2-sol", "variant": "high"}})
    monkeypatch.setattr(oc_seat, "oc_messages", lambda *a: [{"id": "msg_boundary"}])
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *a: None)
    with pytest.raises(SystemExit, match="openrouter/openai/gpt-6-astra#max"):
        oc_seat.start_quick_fork(source="ses_base", before="msg_boundary", socket="[ap:SOCKET]",
                                 model="openrouter/openai/gpt-6.2-astra#max")
    native_fork.assert_not_called()


@pytest.mark.parametrize("worker,model", [
    ("quick-sol62-high", "anthropic/claude-opus-5-5"),
    ("quick-sol61-high", "openrouter/openai/gpt-6.2-astra"),
])
def test_quick_program_checks_worker_and_conductor_before_runtime_io(worker, model, refusing, monkeypatch):
    runtime = Mock()
    monkeypatch.setattr(oc_quick.oc_backend, "backend_for", runtime)
    with pytest.raises(SystemExit, match="GPT-6.2 launch"):
        oc_quick.check_runtimes(worker, model, "high")
    runtime.assert_not_called()


def test_relaunch_preserves_an_explicit_replay_override():
    command = oc_quick.relaunch_command("[ap:PROG01]", "openai/gpt-6.2-sol", "max",
                                        "Dan authorized this replay.", "Replay", allow_gpt62=True)
    assert command.endswith("--allow-gpt62")


def test_quick_program_override_reaches_both_runtime_choices(refusing, monkeypatch):
    monkeypatch.setattr(oc_quick.oc_backend, "backend_for", lambda *a, **kw: "opencode")
    checked = []
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda model, **kw: checked.append(model))
    assert oc_quick.check_runtimes("quick-sol62-high", "openai/gpt-6.2-astra", "max",
                                   allow_gpt62=True) == "opencode"
    assert [model["id"] for model in checked] == ["gpt-6.2-sol", "gpt-6.2-astra"]


@pytest.mark.parametrize("command,arguments,handler", [
    ("create", ["--program", "[ap:PROG01]", "--agent", "sol62-xhigh", "--role", "lead",
                "--manifest-ap", "[ap:READING]"], "cmd_create"),
    ("fork", ["--base", "sb_base", "--socket", "[ap:SOCKET]", "--no-wait"], "cmd_fork"),
    ("quick", ["--agent", "quick-sol62-high", "--socket", "[ap:SOCKET]", "--no-wait"], "cmd_quick"),
    ("dispatch", ["--agent", "sol62-high", "--socket", "[ap:SOCKET]",
                  "--program", "[ap:PROG01]", "--no-wait"], "cmd_dispatch"),
])
def test_every_seat_launch_cli_accepts_the_explicit_override(command, arguments, handler, monkeypatch):
    called = []
    monkeypatch.setattr(oc_seat, handler, lambda args: called.append(args) or 0)
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", command, *arguments, "--allow-gpt62"])
    assert oc_seat.main() == 0
    assert called[0].allow_gpt62 is True
