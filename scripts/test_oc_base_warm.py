"""Owned fork-base warmth: deterministic clocks and inert native Send, never live inference."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

import pytest

import oc_backend
import oc_base_warm as warm
import oc_claude
from claude_headless import accounts
from test_claude_default_account import logins
from test_claude_fork_host import real_builder

BASE = "cc-00000000-0000-4000-8000-000000000001"
FORK = "cc-00000000-0000-4000-8000-000000000002"
USAGE = {"input_tokens": 2, "cache_read_input_tokens": 300_000,
         "cache_creation_input_tokens": 20, "output_tokens": 1}


def record(**changes):
    return {
        "execution_id": BASE, "owner": "host", "state": "ready", "generation": 1,
        "primary_turn_open": False, "pending_message_uuids": [], "requested_model": "haiku",
        "role": "worker", "account": {"identity": "fixture identity", "label": "personal"},
        "credential_binding": {"mode": "stored_oauth", "label": "personal"},
        "last_completed_model_call": {"measured_at": 100, "usage": dict(USAGE)},
        **changes,
    }


class Host:
    def __init__(self, base=None, child=None):
        self.socket_path = Path("/fixture/host.sock")
        self.health = {"send_only_if_idle": 1}
        self.base, self.child = base or record(), child
        self.receipt = None
        self.calls = []

    def call(self, method, **kwargs):
        self.calls.append((method, kwargs))
        if method == "state":
            return deepcopy(self.child if kwargs["execution_id"] == FORK else self.base)
        if method == "receipt":
            return self.receipt
        raise AssertionError(method)


@pytest.fixture
def sender(tmp_path, monkeypatch):
    sent, guards = [], []
    monkeypatch.setattr(accounts, "capture_fork_account", lambda source, *a, **kw: (
        source["account"], {"source": "parent", "route": source["credential_binding"]["mode"]}))
    monkeypatch.setattr(oc_claude, "quota_guard", lambda *a, **kw: guards.append(kw))

    def deliver(host, eid, generation, text, **kwargs):
        # The intent must already be durable before the existing sender receives it.
        persisted = warm._read(tmp_path / (warm._key(eid) + ".json"))
        assert persisted["pending"]["message_uuid"] == kwargs["message_uuid"]
        assert text == warm.PROMPT and kwargs["only_if_idle"] is True and kwargs["budget"] == 0
        sent.append((eid, generation, kwargs))
        return {"durable": True}

    monkeypatch.setattr(oc_claude, "deliver", deliver)
    return sent, guards


def retained(tmp_path, host, **kwargs):
    return warm.arm(BASE, root=tmp_path, host=host, now=100, program="[ap:ABC123]", owner="fixture owner", **kwargs)


def check(tmp_path, host, now, **kwargs):
    return warm.tick_one(BASE, root=tmp_path, host=host, now=now, stopped=lambda _: None, out=lambda _: None, **kwargs)


def test_fifty_minute_boundary_persists_one_uuid_and_reconciles_without_resending(tmp_path, sender):
    host = Host()
    retained(tmp_path, host)
    assert check(tmp_path, host, 3099)["reason"] == "cache read is recent"
    assert not sender[0]
    sent = check(tmp_path, host, 3100)
    mid = sent["pending"]["message_uuid"]
    assert len(sender[0]) == 1 and sender[1][0]["account"]["label"] == "personal"
    assert "unknown" in check(tmp_path, host, 3160)["reason"]
    assert len(sender[0]) == 1
    host.receipt = {"completed": True}
    host.base["last_completed_model_call"] = {"measured_at": 3101, "usage": dict(USAGE)}
    settled = check(tmp_path, host, 3161)
    assert "pending" not in settled and settled["last_ping"]["message_uuid"] == mid
    assert settled["last_ping"]["usage"] == USAGE
    assert settled["expires_at"] == 100 + warm.MAX_AGE  # Pings never renew the maximum age.
    check(tmp_path, host, 6100)
    assert len(sender[0]) == 1
    check(tmp_path, host, 6101)
    assert len(sender[0]) == 2


@pytest.mark.parametrize("changes", [
    {"primary_turn_open": True}, {"pending_message_uuids": ["real input"]},
    {"native_wake_pending": True}, {"native_retry_active": True}, {"owner": "unknown"},
    {"setting_control_pending": True}, {"settings_mismatch": True},
])
def test_busy_or_unready_bases_are_not_interrupted(tmp_path, sender, changes):
    host = Host(record(**changes))
    retained(tmp_path, host)
    assert "nothing sent" in check(tmp_path, host, 3100)["reason"]
    assert not sender[0] and not sender[1]


def test_a_racing_real_input_uses_the_hosts_existing_idle_only_refusal(tmp_path, sender, monkeypatch):
    host = Host()
    retained(tmp_path, host)
    def busy(*a, **kw):
        raise oc_backend.SeatBusy("real work won the race", "own_turn")
    monkeypatch.setattr(oc_claude, "deliver", busy)
    row = check(tmp_path, host, 3100)
    assert row["active"] and "pending" not in row and "became busy" in row["reason"]


def test_lost_send_outcome_is_receipt_only_even_in_a_new_timer_process(tmp_path, sender, monkeypatch):
    host = Host()
    retained(tmp_path, host)
    attempts = []
    def lost(*a, **kwargs):
        attempts.append(kwargs["message_uuid"])
        raise oc_backend.SeatError("reply lost", lost=True)
    monkeypatch.setattr(oc_claude, "deliver", lost)
    first = check(tmp_path, host, 3100)
    assert len(attempts) == 1 and first["pending"]["message_uuid"] == attempts[0]
    # No retained Python object is needed to prevent replay.
    second_host = Host()
    again = check(tmp_path, second_host, 3200)
    assert again["pending"]["message_uuid"] == attempts[0] and len(attempts) == 1
    assert second_host.calls[-1][0] == "receipt"


@pytest.mark.parametrize("reason", ["program is done", "program is halted", "program is sealed"])
def test_program_terminal_state_stops_before_any_host_or_model_call(tmp_path, sender, reason):
    host = Host()
    retained(tmp_path, host)
    row = warm.tick_one(BASE, root=tmp_path, host=host, now=3100, stopped=lambda _: reason)
    assert not row["active"] and row["reason"] == reason and not host.calls and not sender[0]


def test_owner_release_is_sticky_and_real_use_alone_renews_the_horizon(tmp_path, sender):
    host = Host()
    retained(tmp_path, host)
    warm.arm(BASE, root=tmp_path, host=host, now=400, automatic=True, fork=FORK)
    assert warm._read(tmp_path / (warm._key(BASE) + ".json"))["expires_at"] == 400 + warm.MAX_AGE
    warm.release(BASE, root=tmp_path, now=500)
    assert not warm.arm(BASE, root=tmp_path, host=host, now=600, automatic=True)["active"]
    assert not check(tmp_path, host, 3100)["active"] and not sender[0]
    assert warm.arm(BASE, root=tmp_path, host=host, now=700, max_age=10)["active"]
    assert check(tmp_path, host, 710)["reason"] == "maximum age reached"
    assert not sender[0]


def test_real_fork_use_preserves_the_owners_explicit_maximum_age(tmp_path):
    host = Host()
    warm.arm(BASE, root=tmp_path, host=host, now=100, max_age=600)
    row = warm.arm(BASE, root=tmp_path, host=host, now=200, automatic=True, fork=FORK)
    assert row["expires_at"] == 800 and row["max_age"] == 600


def test_ping_reuses_the_parent_affinity_owner_instead_of_a_second_room_rule(tmp_path, sender, monkeypatch):
    host = Host()
    retained(tmp_path, host)
    choices = []
    def unavailable(source, model, **kwargs):
        choices.append((source, model, kwargs))
        return {}, {"source": "default", "reason": "fixture parent route is unavailable"}
    monkeypatch.setattr(accounts, "capture_fork_account", unavailable)
    row = check(tmp_path, host, 3100)
    assert not sender[0] and "parent affinity is unavailable" in row["reason"]
    assert choices[0][1:] == ("haiku", {"for_launch": True})


@pytest.mark.parametrize("same_route", [True, False])
def test_sibling_reads_never_postpone_the_bases_own_fifty_minute_call(tmp_path, sender, same_route):
    child = record()
    child["last_completed_model_call"]["measured_at"] = 3000
    child["last_completed_model_call"]["usage"]["cache_read_input_tokens"] = 310_000
    if not same_route:
        child["credential_binding"]["mode"] = "annual_oauth"
    host = Host(child=child)
    retained(tmp_path, host, fork=FORK)
    row = check(tmp_path, host, 3100)
    assert len(sender[0]) == 1 and row["cache_at"] == 100
    assert not any(kwargs.get("execution_id") == FORK for _, kwargs in host.calls)


def test_cold_ping_cost_is_visible_without_an_unrequested_automatic_off_rule(tmp_path, sender):
    host = Host()
    retained(tmp_path, host)
    check(tmp_path, host, 3100)
    host.receipt = {"completed": True}
    host.base["last_completed_model_call"] = {
        "measured_at": 3101, "usage": {"cache_read_input_tokens": 0, "cache_creation_input_tokens": 300_020}}
    row = check(tmp_path, host, 3200)
    assert row["active"] and row["last_ping"]["usage"]["cache_creation_input_tokens"] == 300_020
    check(tmp_path, host, 6200)
    assert len(sender[0]) == 2


def test_install_is_explicit_enrolls_nothing_and_off_keeps_receipts(tmp_path):
    commands = []
    host = Host()
    units = tmp_path / "units"
    warm.install(root=tmp_path / "state", socket_path=host.socket_path, unit_dir=units,
                 run=lambda argv, **kw: commands.append(argv))
    assert warm._read(tmp_path / "state/config.json") == {"enabled": True, "socket": str(host.socket_path)}
    assert list((tmp_path / "state").glob("*.json")) == [tmp_path / "state/config.json"]
    assert "OnUnitActiveSec=60" in (units / "oc-base-warm.timer").read_text()
    assert "base_warm --root" in (units / "oc-base-warm.service").read_text()
    assert commands[-1] == ["systemctl", "--user", "enable", "--now", "oc-base-warm.timer"]
    warm.install(root=tmp_path / "state", enabled=False, unit_dir=units,
                 run=lambda argv, **kw: commands.append(argv))
    assert not warm._read(tmp_path / "state/config.json")["enabled"]


def test_automatic_enrollment_is_only_for_intended_bases_on_the_commissioned_host(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_BASE_WARM_DIR", str(tmp_path))
    host = Host()
    warm.register_start(host, BASE, labels={"pre_pass": True})
    assert not (tmp_path / (warm._key(BASE) + ".json")).exists()
    warm._write(tmp_path / "config.json", {"enabled": True, "socket": str(host.socket_path)})
    warm.register_start(host, BASE, labels={"kind": "seat"})  # A finished ordinary worker is not a base.
    assert not (tmp_path / (warm._key(BASE) + ".json")).exists()
    warm.register_start(host, BASE, labels={"pre_pass": True}, program="[ap:ABC123]", owner="fixture owner")
    warm.register_start(host, FORK, fork_from=BASE, labels={"fork_source": "conductor"})
    row = warm._read(tmp_path / (warm._key(BASE) + ".json"))
    assert row["last_fork"] == FORK and row["owner"] == "fixture owner"
    second = "cc-" + str(uuid.uuid4())
    warm.register_start(host, second, fork_from=FORK, labels={"fork_source": "manager"})
    assert not (tmp_path / (warm._key(FORK) + ".json")).exists()


def test_unreadable_program_projection_never_sends_and_does_not_abort_other_bases(tmp_path, sender):
    host = Host()
    retained(tmp_path, host)
    def unavailable(_):
        raise OSError("fixture card is unavailable")
    row = warm.tick_one(BASE, root=tmp_path, host=host, now=3100, stopped=unavailable)
    assert row["active"] and "unavailable" in row["reason"] and not host.calls and not sender[0]


def test_start_owner_calls_the_enrollment_hook_only_after_accepted_input(tmp_path, monkeypatch):
    from test_oc_claude import FakeHost, S, nosleep
    host = FakeHost(tmp_path)
    observed = []
    monkeypatch.setattr(warm, "register_start", lambda h, eid, **kw: observed.append((h, eid, kw)))
    result = oc_claude.start(model="haiku", effort="low", system_prompt="fixture", prompt="reading",
                             role="worker", cwd=str(tmp_path), host=host, settings=S(), sleep=nosleep,
                             labels={"pre_pass": True}, out=lambda _: None)
    assert len(observed) == 1 and observed[0][1] == result["execution_id"]
    assert observed[0][2]["labels"]["pre_pass"] is True


@pytest.mark.parametrize("state", ["done", "halted", "sealed", "resumed"])
def test_program_off_rule_uses_existing_card_and_seal_owners(monkeypatch, state):
    import oc_seal_ledger
    from program_cards import ProgramCards
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {"ABC123": {}} if state == "sealed" else {})
    monkeypatch.setattr(ProgramCards, "load", lambda *a, **kw: {
        "result": {"state": "done" if state == "resumed" else state, "at": 100},
        "resumed_at": 101 if state == "resumed" else None})
    assert warm.program_stop("[ap:ABC123]") == (None if state == "resumed" else "program is " + state)


def test_real_native_start_and_idle_send_reuse_the_existing_owner(tmp_path, monkeypatch, real_builder, logins):
    from test_claude_default_account import start_host, fresh
    from test_claude_fork_host import turn, ready
    from test_claude_headless_host import teardown, until

    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            base = await fresh(client, host, tmp_path)
            await turn(client, host, base, "base reading")
            eid, sid = base["execution_id"], base["native_uuid"]
            connection = oc_backend.HostConnection(host.socket_path)
            connection.health = await client.acall("health")
            before = host.state(eid)
            old = {**before["last_completed_model_call"], "measured_at": time.time() - 3001}
            host.sessions[sid].update(last_completed_model_call=old)
            root = tmp_path / "retention"
            warm.arm(eid, root=root, host=connection)
            monkeypatch.setattr(accounts, "capture_fork_account", lambda source, *a, **kw: (
                source["account"], {"source": "parent", "route": "stored_oauth"}))
            monkeypatch.setattr(oc_claude, "quota_guard", lambda *a, **kw: None)
            row = await asyncio.to_thread(warm.tick_one, eid, root=root, host=connection, stopped=lambda _: None)
            mid = row["pending"]["message_uuid"]
            await until(lambda: (host.store.get("receipts", sid, mid) or {}).get("completed"))
            after = host.state(eid)
            assert after["generation"] == before["generation"] and after["pid"] == before["pid"]
            assert len(host.store.receipts(sid)) == 2
            receipt = host.store.get("receipts", sid, mid)
            assert receipt["original"] == warm.PROMPT and receipt["only_if_idle"] is True
            assert receipt["stamp"]["sender"] == warm.UNIT
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_status_prints_compact_armed_table_cap_line_all_and_json(tmp_path, capsys):
    root = tmp_path / "state"
    now = 1_800_000_000.0
    warm._write(root / "config.json", {"enabled": True, "socket": "/tmp/host.sock"})
    warm._write(root / (warm._key(BASE) + ".json"), {
        "base": BASE, "program": "[ap:PROG01]", "owner": "conductor:[ap:PROG01]",
        "active": True, "reason": "cache read is recent",
        "cache_at": now - 600, "expires_at": now + 7200,
    })
    warm._write(root / (warm._key(FORK) + ".json"), {
        "base": FORK, "program": "[ap:OLD001]", "active": False,
        "reason": "program is done", "stopped_at": now - 3600,
    })
    old2 = "cc-" + str(uuid.uuid4())
    warm._write(root / (warm._key(old2) + ".json"), {
        "base": old2, "program": "[ap:OLD002]", "active": False,
        "reason": "maximum age reached", "stopped_at": now - 7200,
    })

    assert warm.main(["--root", str(root), "status"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == "Base warm timer: enabled · 1 armed · 2 historical"
    assert BASE in lines[1] and "[ap:PROG01]" in lines[1] and "cache read is recent" in lines[1]
    assert FORK not in out and old2 not in out
    assert lines[-1] == "+2 more historical · --all"

    assert warm.main(["--root", str(root), "status", "--all"]) == 0
    out_all = capsys.readouterr().out
    assert "Historical (2):" in out_all and FORK in out_all and old2 in out_all
    assert "+2 more historical" not in out_all

    assert warm.main(["--root", str(root), "status", "--json"]) == 0
    raw = json.loads(capsys.readouterr().out)
    assert isinstance(raw, list) and len(raw) == 4
