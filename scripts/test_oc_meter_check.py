"""Meter coverage fixtures. No live database, provider, Manager or inbox writes."""
import fcntl
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import oc_meter_check as check
import oc_subscriptions as subs


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "usage.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE calls (id INTEGER PRIMARY KEY, provider TEXT, model TEXT, billing_account TEXT, "
               "timestamp REAL, api_proxy_usd REAL, usage_known INTEGER, finish TEXT, error_code TEXT, "
               "duration_ms REAL)")
    yield db, path
    db.close()


def account(provider="ledger", label="go", *, limits=None, providers=None, enabled=True, credentials=()):
    settings = ({"providers": providers or ["opencode-go"], "limits": limits or {"old": 60},
                 "windows": [{"id": "weekly", "seconds": 604800, "share": .5}]} if provider == "ledger" else {})
    return subs.Account(provider, label, f"{provider}:{label}", enabled, None, credentials, settings, "file")


def call(db, *, provider="opencode-go", model="new", billed="go", at=10, usd=.25, known=1, count=1, open=False):
    # Closed by default: a finished step has its usage, a failed one none for good. open=True is a step still
    # running at its source: no finish, error or completion yet, so no usage until the next build reads it.
    closed = ("tool-calls", None, 1000.0) if known == 1 else ("error", "provider error", 1000.0)
    db.executemany("INSERT INTO calls (provider,model,billing_account,timestamp,api_proxy_usd,usage_known,"
                   "finish,error_code,duration_ms) VALUES (?,?,?,?,?,?,?,?,?)",
                   [(provider, model, billed, at, usd, known, *((None, None, None) if open else closed))] * count)
    db.commit()


def report(db, accounts=None, *, since=0, until=100, **kwargs):
    return check.check_coverage(db, [account()] if accounts is None else accounts,
                                since=since, until=until, **kwargs)


def kinds(result):
    return {g["kind"]: g for g in result["gaps"]}


def test_new_model_aggregates_raw_credentials_and_labels_into_one_ledger_gap(ledger):
    db, _ = ledger
    call(db, count=2)
    call(db, billed="cred_saved", count=3)
    result = report(db)
    assert result["calls"] == 5 and result["covered_calls"] == 0
    gap = kinds(result)["missing_allowance"]
    assert gap["calls"] == 5 and gap["account"] == "ledger:go"
    assert gap["billing_account"] is None
    assert gap["priced_usd"] == 1.25


@pytest.mark.parametrize("limits", [{"new": 60}, {"*": 300}])
def test_exact_or_wildcard_allowance_counts_priced_calls_including_zero(ledger, limits):
    db, _ = ledger
    call(db)
    call(db, usd=0)
    result = report(db, [account(limits=limits)])
    assert result["gaps"] == [] and result["covered_calls"] == 2


def test_unpriced_known_usage_and_unknown_usage_are_not_confused(ledger):
    db, _ = ledger
    call(db, usd=None, known=1, count=2)
    call(db, usd=None, known=0, count=3)
    call(db, usd=None, known=None)
    result = report(db, [account(limits={"new": 60})])
    assert kinds(result)["missing_price"]["calls"] == 2
    assert kinds(result)["unknown_usage"]["calls"] == 4
    assert result["covered_calls"] == 0
    assert "not proof" in kinds(result)["unknown_usage"]["reason"]
    assert set(kinds(report(db))) == {"missing_price", "unknown_usage", "missing_allowance"}


def test_a_step_still_open_at_its_source_is_no_finding_until_it_closes(ledger):
    db, _ = ledger
    metered = [account(limits={"new": 60})]
    call(db, usd=None, known=0, open=True)   # streaming, or running its tools: usage arrives when the step closes
    call(db)
    result = report(db, metered)
    assert result["gaps"] == [] and result["calls"] == 2 and result["covered_calls"] == 2
    call(db, usd=None, known=0)              # a failed step: unknown for good
    assert kinds(report(db, metered))["unknown_usage"]["calls"] == 1
    db.execute("UPDATE calls SET usage_known=1, api_proxy_usd=.25, finish='tool-calls', error_code=NULL, "
               "duration_ms=1000 WHERE finish IS NULL")
    db.commit()
    assert kinds(report(db, metered))["unknown_usage"]["calls"] == 1   # the failed one; the open one never was


def test_a_step_left_open_longer_than_any_step_runs_is_counted_again(ledger):
    db, _ = ledger
    call(db, usd=None, known=0, open=True)   # its process died mid-step: no later build will settle it
    metered = [account(limits={"new": 60})]
    edge = 10 + check.OPEN_STEP_S
    assert "unknown_usage" not in kinds(report(db, metered, until=edge - 1))
    assert kinds(report(db, metered, until=edge))["unknown_usage"]["calls"] == 1


def test_calls_in_flight_at_a_build_never_raise_a_notice_on_a_ledger_pool(ledger, tmp_path):
    db, path = ledger
    state, sent = tmp_path / "state.json", []

    async def deliver(p, s):
        sent.append(s["pending"])
        await accept(p, s)

    pool = [account(label="commandcode", providers=["commandcode"],
                    limits={"deepseek/deepseek-v4.1-flash": 100})]
    for at in (41, 271, 401):   # one long call in flight at each build, settled before the next
        call(db, provider="commandcode", model="deepseek/deepseek-v4.1-flash", billed=None,
             at=at, usd=None, known=0, open=True)
        check.notify(report(db, pool, since=0, until=at + 60), path, path=state, deliver=deliver)
        db.execute("UPDATE calls SET usage_known=1, api_proxy_usd=.03, finish='tool-calls', duration_ms=87000 "
                   "WHERE usage_known=0")
        db.commit()
    assert sent == [] and check.read_state(state)["pending"] is None


def test_growth_counts_closed_calls_only(ledger, tmp_path):
    db, path = ledger
    state, sent = tmp_path / "state.json", []

    async def deliver(p, s):
        sent.append(s["pending"])
        await accept(p, s)

    metered = [account(limits={"new": 60})]
    call(db, at=1, usd=None, known=0)
    check.notify(report(db, metered, until=100), path, path=state, deliver=deliver)
    assert len(sent) == 1
    call(db, at=101, usd=None, known=0, open=True, count=200)
    check.notify(report(db, metered, since=100, until=102), path, path=state, deliver=deliver)
    assert len(sent) == 1 and check.read_state(state)["pending"] is None


def test_any_real_reader_covering_the_account_needs_no_list_price(ledger):
    db, _ = ledger
    reader = account("zai", "main")
    call(db, provider="zai-coding-plan", billed="main", usd=None)
    shadow = account(label="zai", providers=["zai-coding-plan"])
    assert report(db, [reader, shadow])["gaps"] == []


def test_real_go_meter_resolves_all_three_legacy_unknown_usage_findings(ledger):
    db, _ = ledger
    old = account(enabled=False)
    real = account("opencode-go", "go", credentials=(
        {"kind": "opencode", "integration": "opencode-go", "id": None},))
    for model in ("deepseek-v4.1-flash", "qwen3.8-max", "qwen4-max"):
        for billed in ("go", "cred_saved", None):
            call(db, model=model, billed=billed, usd=None, known=0)
    result = report(db, [old, real], aliases={("opencode-go", "cred_saved"): real.id})
    assert result["gaps"] == [] and result["covered_calls"] == 9
    assert subs.ADAPTERS[real.provider].capabilities(real, None)["model_families"] == ["opencode-go/"]


@pytest.mark.parametrize("billed", ["main", "openrouter:main", "cred_pinned", "cred_follow"])
def test_reader_binding_uses_labels_saved_references_and_existing_aliases(ledger, billed):
    db, _ = ledger
    reader = account("openrouter", "main",
                     credentials=({"kind": "opencode", "integration": "openrouter", "id": "cred_pinned"},))
    call(db, provider="openrouter", billed=billed, usd=None)
    assert report(db, [reader], aliases={("openrouter", "cred_follow"): "openrouter:main"})["gaps"] == []


def test_foreign_identity_is_not_assigned_to_the_current_or_single_reader(ledger):
    db, _ = ledger
    call(db, provider="openai", billed="env:OPENAI_API_KEY")
    result = report(db, [account("chatgpt", "personal")])
    assert set(kinds(result)) == {"unregistered_account"}


def test_missing_identity_is_ambiguous_with_two_readers_but_singleton_has_route_coverage(ledger):
    db, _ = ledger
    call(db, provider="openai", billed=None)
    personal, work = account("chatgpt", "personal"), account("chatgpt", "work")
    assert set(kinds(report(db, [personal, work]))) == {"ambiguous_account"}
    assert report(db, [personal])["gaps"] == []


def test_absent_route_disabled_meter_and_declared_no_meter(ledger):
    db, _ = ledger
    call(db)
    assert set(kinds(report(db, []))) == {"unregistered_route"}
    assert set(kinds(report(db, [account(enabled=False)]))) == {"no_meter"}
    reader = account("chatgpt", "personal")
    call(db, provider="openai", billed="personal")
    caps = {reader.id: {"model_families": ["openai/"], "read_usage": False, "quota_kind": "none"}}
    result = report(db, [reader], capabilities=caps)
    assert kinds(result)["no_meter"]["provider"] == "openai"


def test_provider_and_model_prefix_and_exclusive_time_cut_are_respected(ledger):
    db, _ = ledger
    call(db, provider="openai", model="covered-one", billed="personal", at=0)
    call(db, provider="openai", model="other", billed="personal", at=10)
    call(db, provider="openai", model="covered-one", billed="personal", at=20)
    reader = account("chatgpt", "personal")
    caps = {reader.id: {"model_families": ["openai/covered"], "read_usage": True, "quota_kind": "windows"}}
    result = report(db, [reader], since=0, until=20, capabilities=caps)
    assert result["calls"] == 2 and result["covered_calls"] == 1
    assert kinds(result)["unregistered_route"]["model"] == "other"


def test_inspection_is_read_only_and_reuses_billing_hook_without_active_login(ledger, monkeypatch):
    db, path = ledger
    call(db, provider="openrouter", billed="cred_raw")
    registry = subs.Registry([account("openrouter", "main")], "file", "/private/registry.json", None, [])
    monkeypatch.setattr(subs, "load", lambda: registry)
    seen = []
    monkeypatch.setattr(subs, "billing_account",
                        lambda p, c, r: seen.append((p, c, r)) or "openrouter:main")
    before = path.read_bytes()
    result = check.inspect(path, since=0, until=100)
    assert result["gaps"] == []
    assert seen == [("openrouter", "cred_raw", "/private/registry.json")]
    assert path.read_bytes() == before
    assert [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")] == ["calls"]


def test_broken_registry_and_failed_native_discovery_are_explicit_findings(ledger, monkeypatch):
    _, path = ledger

    def broken():
        raise subs.RegistryError("secret provider response must not be copied")

    monkeypatch.setattr(subs, "load", broken)
    result = check.inspect(path, since=0, until=100)
    assert result["complete"] is False and result["gaps"][0]["kind"] == "registry_unreadable"
    assert "secret" not in json.dumps(result)
    registry = subs.Registry([], "compat", "/absent", None, ["chatgpt compatibility discovery unavailable"])
    monkeypatch.setattr(subs, "load", lambda: registry)
    result = check.inspect(path, since=0, until=100)
    assert result["complete"] is False and result["gaps"][0]["kind"] == "registry_discovery"


async def accept(path, state):
    state["pending"]["receipt"] = {"conversation": "cc-manager", "message_id": "exact"}
    check._acknowledge(state)
    check.write_state(path, state)


def test_notify_once_growth_and_resolved_recurrence(ledger, tmp_path):
    db, path = ledger
    state = tmp_path / "state.json"
    sent = []

    async def deliver(p, s):
        sent.append(s["pending"])
        await accept(p, s)

    call(db)
    check.notify(report(db), path, path=state, deliver=deliver)
    check.notify(report(db, until=101), path, path=state, deliver=deliver)
    assert len(sent) == 1
    call(db, at=102, usd=.01, count=99)
    check.notify(report(db, until=103), path, path=state, deliver=deliver)
    assert len(sent) == 1
    call(db, at=104, usd=.01)
    check.notify(report(db, until=105), path, path=state, deliver=deliver)
    assert len(sent) == 2
    check.notify(report(db, [account(limits={"new": 60})], until=106), path, path=state, deliver=deliver)
    check.notify(report(db, until=107), path, path=state, deliver=deliver)
    assert len(sent) == 3
    saved = check.read_state(state)
    assert saved["pending"] is None and saved["last_delivery"]["message_id"] == "exact"
    assert saved["last_notice"]["gaps"]


def test_growth_uses_new_calls_even_when_the_rolling_count_shrinks(ledger, tmp_path):
    db, path = ledger
    state = tmp_path / "state.json"
    call(db, at=1, count=200, usd=.001)
    check.notify(report(db, until=100), path, path=state, deliver=accept)
    call(db, at=101, count=200, usd=.001)
    # The old calls have rolled out, but 200 new calls are still material.
    check.notify(report(db, since=100, until=102), path, path=state, deliver=accept)
    assert check.read_state(state)["reported"][report(db)["gaps"][0]["key"]]["through"] == 102


def test_priced_growth_can_alert_before_100_new_calls(ledger, tmp_path):
    db, path = ledger
    state = tmp_path / "state.json"
    call(db)
    check.notify(report(db), path, path=state, deliver=accept)
    call(db, at=101, usd=6)
    check.notify(report(db, until=102), path, path=state, deliver=accept)
    assert check.read_state(state)["last_notice"]["until"] == 102


def test_unsent_retries_and_incomplete_checks_do_not_forget_reported_gaps(ledger, tmp_path):
    db, path = ledger
    state = tmp_path / "state.json"
    call(db)
    attempts = []

    async def unavailable(p, s):
        attempts.append(1)
        raise OSError("private transport detail")

    result = check.notify(report(db), path, path=state, deliver=unavailable)
    assert result["delivery"] == "waiting" and "private" not in result["error"]
    check.notify(report(db), path, path=state, deliver=accept)
    assert check.read_state(state)["pending"] is None
    incomplete = {"complete": False, "gaps": [], "since": 0, "until": 101}
    check.notify(incomplete, path, path=state, deliver=unavailable)
    assert check.read_state(state)["reported"]
    assert len(attempts) == 1


def test_sending_is_reconciled_without_resending_or_dropping_after_resolution(ledger, tmp_path, monkeypatch):
    db, path = ledger
    state_path = tmp_path / "state.json"
    call(db)

    async def lost_reply(p, s):
        s["pending"].update(phase="sending", dispatch={"conversation": "cc-manager", "message_id": "pinned",
                                                      "backend": "claude"})
        check.write_state(p, s)
        raise OSError("lost reply")

    check.notify(report(db), path, path=state_path, deliver=lost_reply)
    seen = []
    monkeypatch.setattr(check, "_reconcile", lambda d: seen.append(d) or None)
    check.notify(report(db), path, path=state_path)
    assert len(seen) == 1 and check.read_state(state_path)["unconfirmed"][0]["phase"] == "sending"
    monkeypatch.setattr(check, "_reconcile", lambda d: {"message_id": d["message_id"]})
    check.notify(report(db, [account(limits={"new": 60})], until=101), path, path=state_path)
    assert check.read_state(state_path)["last_delivery"]["message_id"] == "pinned"
    assert check.read_state(state_path)["pending"] is None


def test_uncertain_dispatch_does_not_block_a_later_new_model(ledger, tmp_path, monkeypatch):
    db, path = ledger
    state_path = tmp_path / "state.json"
    call(db)

    async def lost_reply(p, s):
        s["pending"].update(phase="sending", dispatch={"conversation": "cc-manager", "message_id": "first",
                                                      "backend": "claude"})
        check.write_state(p, s)

    check.notify(report(db), path, path=state_path, deliver=lost_reply)
    monkeypatch.setattr(check, "_reconcile", lambda d: None)
    call(db, model="another", at=101)
    result = check.notify(report(db, until=102), path, path=state_path, deliver=accept)
    saved = check.read_state(state_path)
    assert saved["last_notice"]["gaps"][0]["model"] == "another"
    assert saved["unconfirmed"][0]["dispatch"]["message_id"] == "first"
    assert result["delivery"] == "confirmation outstanding"


def test_concurrent_notifier_does_not_dispatch_twice(ledger, tmp_path):
    db, path = ledger
    state = tmp_path / "state.json"
    with state.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = check.notify(report(db), path, path=state, deliver=accept)
    assert result["delivery"] == "another check is in progress"
    assert not state.exists()


def test_real_delivery_uses_existing_duty_route_and_durable_callbacks(ledger, tmp_path, monkeypatch):
    import oc_archive_schedule
    import oc_managers
    import oc_steer
    db, path = ledger
    call(db)
    state_path = tmp_path / "state.json"

    async def directory(**kwargs):
        assert kwargs["env"] == {}
        assert kwargs["who"]["label"] == "Subscription meter check"
        return {"test": "covering inbox or primary"}

    async def run(args, text, handle, **kwargs):
        assert args.automated_notice and not args.rules
        assert len(text) <= oc_steer.MANAGER_CAP
        assert kwargs["state"]["test"] == "covering inbox or primary"
        args.on_dispatch({"conversation": "cc-manager", "message_id": "id", "backend": "claude"})
        assert check.read_state(state_path)["pending"]["phase"] == "sending"
        args.on_delivered({"conversation": "cc-manager", "message_id": "id"})
        assert check.read_state(state_path)["pending"] is None
        return 0

    monkeypatch.setattr(oc_managers, "manager_state", directory)
    monkeypatch.setattr(oc_archive_schedule, "local_duty", lambda s: s)
    monkeypatch.setattr(oc_steer, "run_manager", run)
    assert check.notify(report(db), path, path=state_path)["delivery"] == "settled"


@pytest.mark.parametrize("status,confirmed", [("accepted", True), ("acknowledged", True),
                                             ("uncertain", False), ("cancelled", False)])
def test_claude_reconciliation_reads_only_the_pinned_native_receipt(monkeypatch, status, confirmed):
    import oc_backend
    seen = []

    def native(method, **kwargs):
        seen.append((method, kwargs))
        return {"status": status, "durable": True}

    monkeypatch.setattr(oc_backend, "connect", lambda **kwargs: SimpleNamespace(call=native))
    dispatch = {"conversation": "cc-manager", "message_id": "exact-id", "backend": "claude"}
    assert bool(check._reconcile(dispatch)) == confirmed
    assert seen == [("receipt", {"execution_id": "cc-manager", "message_uuid": "exact-id", "wait": False})]


@pytest.mark.parametrize("native_status", ["delivered", "pending", "missing"])
def test_opencode_reconciliation_uses_exact_prompt_evidence(monkeypatch, native_status):
    import oc_client
    seen = []
    monkeypatch.setattr(oc_client, "confirm_prompt",
                        lambda sid, mid: seen.append((sid, mid)) or (native_status, "exact receipt"))
    result = check._reconcile({"conversation": "ses_manager", "message_id": "msg_exact", "backend": "opencode"})
    assert bool(result) == (native_status != "missing")
    assert seen == [("ses_manager", "msg_exact")]


@pytest.mark.parametrize("item_state,arrivals", [("sending", 1), ("new", 0), ("done", 0)])
def test_reconciliation_never_reopens_an_inbox_item_already_handled(monkeypatch, item_state, arrivals):
    import oc_client
    import oc_inbox_agent
    monkeypatch.setattr(oc_client, "confirm_prompt", lambda *args: ("delivered", "exact receipt"))
    monkeypatch.setattr(oc_inbox_agent, "load", lambda: {"items": {"7": {"state": item_state}}})
    seen = []
    monkeypatch.setattr(oc_inbox_agent, "arrived", lambda n, **kwargs: seen.append(n))
    assert check._reconcile({"conversation": "ses_inbox", "message_id": "msg_exact",
                             "backend": "opencode", "inbox_item": 7})
    assert seen == [7] * arrivals


def test_notice_keeps_every_finding_locally_but_fits_normal_manager_cap(ledger, tmp_path):
    db, _ = ledger
    for n in range(30):
        call(db, model=f"model-{n}")
    pending = {"gaps": report(db)["gaps"]}
    text = check.notice_text(pending, tmp_path / "notice.json")
    assert len(text) <= 1500 and "more findings" in text
    assert len(pending["gaps"]) == 30


def test_cli_default_is_read_only_and_json_stdout_stays_one_document(ledger, tmp_path, monkeypatch, capsys):
    db, path = ledger
    call(db)
    monkeypatch.setattr(subs, "load", lambda: subs.Registry([account()], "file", "/registry", None, []))
    monkeypatch.setattr(check.time, "time", lambda: 100)
    state = tmp_path / "not-created.json"
    assert check.main(["--db", str(path), "--state", str(state), "--json"]) == 1
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["gaps"][0]["kind"] == "missing_allowance" and not state.exists()


def test_build_wiring_only_runs_after_commit_and_preserves_json(ledger, monkeypatch, capsys):
    import oc_usage_db
    db, path = ledger
    seen = []
    monkeypatch.setattr(oc_usage_db, "connect", lambda _: db)

    def build(conn, args, since, until):
        call(conn)
        return {"quota": {"ok": True}}

    def after_build(p):
        with sqlite3.connect(p) as other:
            assert other.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 1
        seen.append(p)
        return {"active_gaps": 1}

    monkeypatch.setattr(oc_usage_db, "build", build)
    monkeypatch.setattr(check, "after_build", after_build)
    assert oc_usage_db.main(["build", "--db", str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["meter_check"]["active_gaps"] == 1
    assert seen == [path]


def test_after_build_uses_launcher_sdk_environment_and_bounds_child_runtime(ledger, monkeypatch):
    import subprocess
    _, path = ledger
    seen = []

    def run(argv, **kwargs):
        seen.append((argv, kwargs))
        return SimpleNamespace(returncode=1, stdout=json.dumps(
            {"gaps": [{}], "complete": True, "notification": {"delivery": "settled"}}))

    monkeypatch.setattr(subprocess, "run", run)
    assert check.after_build(path) == {"active_gaps": 1, "complete": True, "delivery": "settled"}
    argv, options = seen[0]
    assert argv[:2] == ["bash", str(Path(check.__file__).with_name("oc.sh"))]
    assert argv[2:] == ["meter_check", "--db", str(path), "--notify", "--json"]
    assert options["timeout"] == 180 and options["stdin"] == subprocess.DEVNULL
