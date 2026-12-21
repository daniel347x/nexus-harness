"""Every caller's host call names parameters the host actually accepts (Manager-Session-438, after the
third App<->host mismatch of 12-17: launch without cwd/system_prompt, model short form, control
``session=`` for ``execution_id=``).

Static half: every ``.call("verb", ...)`` / ``.request("verb", ...)`` in scripts/ and transcription-pane/
whose keyword names are literal is checked against the real target signature with the host's own
``ipc_params_fit`` / ``ipc_session_target``. A call that spreads a runtime dict (``**rpc_params``) must
be listed in SPREAD_SITES with the behaviour test that runs it through the real ``Host.dispatch``
(``host_contract.ContractHost``); a new spread site fails here until it has one.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from claude_headless.antigravity import Runtime as NeonRuntime
from claude_headless.host import CONTROL_VERBS, Host, NativeSession, ipc_params_fit, ipc_session_target

ROOT = Path(__file__).resolve().parents[1]
TRANSPORT = {"connect_wait", "deadline", "on_reconnect", "wait"}
HOST_TARGETS = {
    "launch": Host.launch, "fork": Host.fork, "resume": Host.resume, "close_session": Host.stop_session,
    "use_account": Host.use_account, "account_status": Host.account_status,
    "interrupt_all": Host.interrupt_all, "health": Host.health, "drain": NeonRuntime.drain,
}
NEON_TARGETS = {"launch": NeonRuntime.launch, "fork": NeonRuntime.fork, "close": NeonRuntime.close,
                "drain": NeonRuntime.drain, "neon_gate": NeonRuntime.neon_gate}
SESSION_VERBS = {"send", *CONTROL_VERBS}
VERBS = set(HOST_TARGETS) | SESSION_VERBS | {"antigravity"}

# file:verb -> the behaviour test that runs that call's runtime parameters through the real Host.dispatch.
SPREAD_SITES = {
    "scripts/oc_seat.py:launch": "test_so20_sub_session_birth.py::test_app_style_launch_without_cwd_or_prompt_gets_the_manager_launch_spec",
    "scripts/oc_seat.py:antigravity": "test_so20_sub_session_birth.py::test_app_style_launch_without_cwd_or_prompt_gets_the_manager_launch_spec",
    "scripts/oc_seat.py:resume": "test_host_call_sites_contract.py::test_resume_params_fit_the_host",
    "scripts/oc_seat.py:close_session": "test_host_call_sites_contract.py::test_stop_receipt_spread_params_fit_the_host",
    "scripts/oc_handoff.py:close_session": "test_host_call_sites_contract.py::test_stop_receipt_spread_params_fit_the_host",
    "scripts/oc_handoff.py:antigravity": "test_host_call_sites_contract.py::test_stop_receipt_spread_params_fit_the_host",
    "scripts/claude_manager_headless.py:launch": "test_host_call_sites_contract.py::test_cli_manager_launch_params_fit_the_host",
    "scripts/oc_claude.py:launch": "UNCOVERED: params built by build_launch_params-style dict; listed for the next pass",
    "scripts/oc_claude_accounts.py:use_account": "UNCOVERED: label/expected_version dict; listed for the next pass",
    "scripts/oc_launch.py:launch": "UNCOVERED: **ps_kwargs (prompt_source only)",
    "scripts/oc_launch.py:antigravity": "UNCOVERED: **ps_kwargs (prompt_source only)",
    "scripts/oc_neon_switch.py:drain": "UNCOVERED: drain(sessions=...) dict",
    "scripts/oc_neon_switch.py:antigravity": "UNCOVERED: neon_gate dict",
    "scripts/engine/msg/worker.py:send": "UNCOVERED: message payload dict",
    "scripts/engine/msg/worker.py:antigravity": "UNCOVERED: message payload dict",
    "scripts/claude_host.py:antigravity": "pass-through CLI: forwards the operator's own params",
    "scripts/oc_agy.py:antigravity": "pass-through helper: forwards its caller's params",
    "scripts/claude_headless/agy_hooks.py:antigravity": "internal _hook operation (not an IPC verb)",
}


def _sites():
    out = []
    for path in sorted([*(ROOT / "scripts").rglob("*.py"), *(ROOT / "transcription-pane").rglob("*.py")]):
        rel = path.relative_to(ROOT).as_posix()
        if any(part in rel for part in ("/tests/", "/test_", "lifecycle_probes", "claude_rig", "host_contract")):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("call", "request") and node.args
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value in VERBS):
                out.append((rel, node.lineno, node.args[0].value, node))
    return out


SITES = _sites()


def test_the_scan_finds_the_known_host_callers():
    files = {rel for rel, *_ in SITES}
    assert {"scripts/oc_seat.py", "scripts/oc_unbog.py", "scripts/oc_handoff.py"} <= files


@pytest.mark.parametrize("rel,line,verb,node", SITES, ids=[f"{r}:{n}:{v}" for r, n, v, _ in SITES])
def test_literal_host_call_names_fit_the_host(rel, line, verb, node):
    if any(k.arg is None for k in node.keywords):
        assert f"{rel}:{verb}" in SPREAD_SITES, f"{rel}:{line} spreads a dict into {verb!r}: add a behaviour test"
        return
    params = {k.arg: None for k in node.keywords if k.arg not in TRANSPORT}
    if verb in SESSION_VERBS:
        _exec, _gen, values = ipc_session_target(f"{rel}:{line} {verb}", params)
        if verb == "send":
            ipc_params_fit(NativeSession.send, verb, values, generation=None)
        return
    if verb == "antigravity":
        operation = next((k.value for k in node.keywords if k.arg == "operation"), None)
        params.pop("operation", None)
        if not isinstance(operation, ast.Constant):
            assert f"{rel}:{verb}" in SPREAD_SITES or not params, f"{rel}:{line}: non-literal Neon operation"
            return
        if operation.value == "send":
            ipc_session_target(f"{rel}:{line} antigravity(send)", params)
        elif operation.value in NEON_TARGETS:
            ipc_params_fit(NEON_TARGETS[operation.value], f"antigravity({operation.value})", params)
        return
    extra = {"peer_sock": None} if verb in ("use_account", "interrupt_all") else {}
    ipc_params_fit(HOST_TARGETS[verb], f"{rel}:{line} {verb}", params, **extra)


@pytest.mark.parametrize("adapter", ["shared", "handoff"])
@pytest.mark.parametrize("engine", ["claude", "antigravity"])
def test_stop_receipt_spread_params_fit_the_host(adapter, engine):
    """Exercise each receipt-bearing spread through the real host and Neon dispatchers."""
    import oc_handoff
    import oc_seat
    from host_contract import ContractHost

    target = "cc-contract" if engine == "claude" else "agy-contract"
    method = "stop_session" if engine == "claude" else "antigravity:close"
    result = {"status": "already_absent"}
    host = ContractHost({method: result})
    receipt = {"stop_id": "contract-stop", "generation": 3, "finish_mode": "immediate"}
    if adapter == "shared":
        answer = oc_seat._stop_session_engine(engine, target, 3, host=host, stop_receipt=receipt)
    else:
        answer = oc_handoff._stop_engine_process(
            target, engine, generation=3, host=host, stop_receipt=receipt,
        )
    assert answer == result
    assert host.reached == [(method, {
        "session_id": target, "generation": 3, "stop_id": "contract-stop",
        "entry_point": "host.close_session" if engine == "claude" else "antigravity.close",
        "requester": None,
    })]


def test_resume_params_fit_the_host():
    """oc_seat's resume dict (execution_id, expect_generation, model, effort, live_replacement, follow_up,
    expect_login) through the real Host.dispatch."""
    from host_contract import ContractHost

    host = ContractHost()
    host.call("resume", execution_id="cc-x", expect_generation=3, model="anthropic/claude-opus-5-5",
              effort="xhigh", live_replacement=True, follow_up=True, expect_login="h")
    host.call("antigravity", operation="resume", execution_id="agy-x", expect_generation=3,
              model="gemini-4-neon", effort="high", live_replacement=True)
    assert [name for name, _ in host.reached] == ["resume", "antigravity:resume"]


def test_cli_manager_launch_params_fit_the_host(tmp_path, monkeypatch):
    import claude_manager_headless as cmh
    from claude_headless import manager as manager_mod
    from host_contract import ContractHost

    monkeypatch.setattr(manager_mod, "latest_prompt_path", lambda: tmp_path / "latest.md")
    spec = manager_mod.manager_launch_spec("claude")
    params = cmh.build_launch_params(spec["system_prompt"], native_uuid="00000000-0000-4000-8000-000000000001",
                                     cwd=spec["cwd"], model=spec["model"], effort=spec["effort"])
    host = ContractHost()
    host.call("launch", **params)
    assert host.reached[0][0] == "launch" and host.reached[0][1]["cwd"] == manager_mod.MANAGER_CWD


def test_wrong_names_are_named_refusals_not_hidden_errors():
    from claude_headless.host import SendBusy
    from host_contract import ContractHost

    host = ContractHost()
    with pytest.raises(SendBusy) as missing:
        host.call("interrupt", session="cc-x", generation=1)
    assert missing.value.code == "invalid_argument" and "execution_id" in str(missing.value)
    with pytest.raises(SendBusy) as unknown:
        host.call("close_session", sid="cc-x", generation=1)
    assert unknown.value.code == "invalid_argument" and "'session_id'" in str(unknown.value)
