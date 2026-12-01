"""All native fork entry paths share parent affinity; inert native processes only."""
import asyncio
import uuid

import pytest

import oc_backend
import oc_claude
from claude_headless import accounts
from test_claude_default_account import logins, weekly_meter, start_host, fresh
from test_claude_fork_host import real_builder, turn, ready
from test_claude_headless_host import teardown, until
from test_oc_claude import FakeHost


@pytest.mark.parametrize("role,pre_pass", [("worker", True), ("worker", False), ("helper", False), ("base", False)])
def test_plain_fork_client_admits_on_its_base_but_fresh_work_uses_default(
        tmp_path, monkeypatch, real_builder, logins, weekly_meter, role, pre_pass):
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            base = await fresh(client, host, tmp_path, role=role, labels={"pre_pass": pre_pass})
            await turn(client, host, base, "base reading")
            before = host.state(base["execution_id"])
            weekly_meter(logins[0], 41)
            await client.acall("use_account", label="work")
            connection = oc_backend.HostConnection(host.socket_path)
            connection.health = await client.acall("health")
            checked, lines = [], []
            monkeypatch.setattr(oc_claude, "quota_guard", lambda *a, **kw: checked.append(kw["account"]["label"]))
            result = await asyncio.to_thread(
                oc_claude.start, model="haiku", effort="low", system_prompt=None, prompt="independent fork job",
                role=role, cwd=str(tmp_path), host=connection, fork_from=base["execution_id"],
                labels={"kind": "fork"}, out=lines.append, poll=.01)
            fork = host.state(result["execution_id"])
            assert connection.health["seat_fork_login"] == 1
            assert checked == ["personal"] and fork["account"]["label"] == "personal"
            assert fork["fork_login"]["source"] == "parent"
            assert any("fork login: personal" in line for line in lines)
            assert "CLAUDE_CONFIG_DIR" not in real_builder[-1]["env"]
            assert host.state(base["execution_id"])["last_input_uuid"] == before["last_input_uuid"]
            nested = await fresh(client, host, tmp_path, parent=fork["execution_id"])
            assert nested["account"]["label"] == "work" and "fork_login" not in nested
            assert accounts.selected_account()["label"] == "work"
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["room", "high", "unknown", "stale", "other identity", "other model"])
def test_plain_fork_reuses_the_existing_room_and_model_rule(
        tmp_path, real_builder, logins, weekly_meter, case):
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            base = await fresh(client, host, tmp_path, labels={"pre_pass": True})
            await turn(client, host, base, "base reading")
            if case != "unknown":
                weekly_meter(logins[0], 90 if case == "high" else 40,
                             age=7201 if case == "stale" else 300,
                             identity="another identity" if case == "other identity" else None)
            await client.acall("use_account", label="work")
            admission = await client.acall(
                "admit_account", execution_id=str(uuid.uuid4()), fork_from=base["execution_id"],
                model="sonnet" if case == "other model" else "haiku")
            assert admission["account"]["label"] == ("personal" if case == "room" else "work")
            assert admission["fork_login"]["source"] == ("parent" if case == "room" else "default")
            assert accounts.selected_account()["label"] == "work"
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_a_plain_forks_ended_resume_keeps_its_own_login_not_the_new_default(
        tmp_path, monkeypatch, real_builder, logins, weekly_meter):
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            base = await fresh(client, host, tmp_path)
            await turn(client, host, base, "base reading")
            weekly_meter(logins[0], 40)
            row = await client.acall("launch", native_uuid=str(uuid.uuid4()), cwd=str(tmp_path),
                                    model="haiku", effort="low", role="worker", fork_from=base["execution_id"])
            await until(lambda: ready(host, row["native_uuid"]))
            await turn(client, host, row, "fork job")
            await client.acall("close_input", execution_id=row["execution_id"], generation=1)
            await until(lambda: host.state(row["execution_id"])["owner"] == "gone")
            await client.acall("use_account", label="work")
            connection = oc_backend.HostConnection(host.socket_path)
            connection.health = await client.acall("health")
            monkeypatch.setattr(oc_claude, "quota_guard", lambda *a, **kw: None)
            result = await asyncio.to_thread(oc_claude.follow_up, row["execution_id"], "same job follow-up",
                                            host=connection, check_context=False, poll=.01, out=lambda _: None)
            assert result["resumed"] and result["account"]["label"] == "personal"
            assert host.state(row["execution_id"])["fork_login"]["source"] == "parent"
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_old_host_plain_fork_warns_and_sends_no_unsupported_admission_parameters(tmp_path):
    host = FakeHost(tmp_path)
    host.health["account_admission"] = 1
    host.health["fork_login"] = 1  # Old self-fork capability is not the all-fork capability.
    requests, lines = [], []

    def call(method, **params):
        requests.append((method, params))
        return {"admission_id": "fixture ticket", "account": {"label": "work"}} if method == "admit_account" else None

    host.call = call
    with oc_claude.account_admission(host, "cc-fixture", fork_from="cc-base", model="haiku", out=lines.append):
        pass
    assert requests[0] == ("admit_account", {"execution_id": "cc-fixture"})
    assert len(lines) == 1 and "legacy" in lines[0] and "default for new work" in lines[0]
