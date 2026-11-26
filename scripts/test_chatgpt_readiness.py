"""Offline switch -> Location catalogs -> exact-model OK -> verified rollback contracts."""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import chatgpt_accounts as accounts
import chatgpt_readiness as ready
import oc_chatgpt_accounts as cli
import oc_client


class Native:
    def __init__(self):
        self.now = 0.0
        self.active = "cred_work"
        self.calls, self.activations, self.prompts = [], [], []
        self.sessions = {}
        self.delays, self.answers = {}, {}
        self.on_activate = None
        self.cleanup_fails = False
        self.extra_running = False

    def sleep(self, seconds):
        self.now += seconds

    def activate(self, credential_id):
        self.activations.append(credential_id)
        self.active = credential_id
        if self.on_activate:
            self.on_activate(credential_id)

    def call(self, method, route, body=None, timeout=10):
        assert timeout > 0
        self.calls.append((method, route, body, timeout))
        path, query = urlsplit(route).path, parse_qs(urlsplit(route).query)
        if method == "GET" and path == "/api/integration":
            rows = [{"id": i, "label": label, "type": "credential", "method": "oauth"}
                    for i, label in (("cred_work", "work"), ("cred_personal", "personal"), ("cred_third", "third"))]
            rows.sort(key=lambda r: r["id"] != self.active)
            return [{"id": "openai", "connections": rows}]
        if method == "GET" and path == "/api/location":
            return {"directory": "/service-default"}
        if method == "GET" and path == "/api/session/active":
            return {"ses_worker": {"type": "running"}, **(
                {"ses_new": {"type": "running"}} if self.extra_running and self.prompts else {})}
        if method == "GET" and path in ("/api/session/ses_worker", "/api/session/ses_new"):
            return {"location": {"directory": "/worker" if path.endswith("worker") else "/new-worker"}}
        if method == "GET" and path == "/api/model":
            directory = query["location[directory]"][0]
            delay = self.delays.get((self.active, directory), self.delays.get(self.active, 0))
            return ([{"providerID": "openai", "id": "gpt-6.1-sol-fast", "enabled": True}]
                    if self.now >= delay else [])
        if method == "POST" and path.endswith("/activate"):
            self.activate(path.split("/")[3])
            return None
        if method == "POST" and path == "/api/session":
            self.sessions[body["id"]] = {**body, "account": self.active}
            return {"id": body["id"]}
        if path.startswith("/api/session/"):
            sid = path.split("/")[3]
            session = self.sessions[sid]
            account = session["account"]
            answer = self.answers.get(account, "OK")
            if method == "POST" and path.endswith("/prompt"):
                self.prompts.append((sid, account, body))
                return {"id": "msg_probe"}
            if method == "GET" and path.endswith("/message"):
                return [{"type": "user", "text": "Reply with exactly: OK"},
                        {"type": "assistant", "model": dict(ready.MODEL), "finish": "stop",
                         "content": [{"type": "text", "text": answer}]}]
            if method == "GET":
                return {"outcome": "failed" if answer == "FAIL" else
                        None if answer == "WAIT" else "succeeded", "time": {"idle": 1}}
            if method == "DELETE":
                if self.cleanup_fails:
                    raise OSError("SECRET native transport body")
                del self.sessions[sid]
                return None
        raise AssertionError(f"unexpected native call {method} {route}")


@pytest.fixture
def rig(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv(accounts.REGISTRY_ENV, str(tmp_path / "missing-registry"))
    # Any missed injection is a test failure, even when production deliberately catches it.
    leaks = []
    def forbidden(*a, **k):
        leaks.append((a, k))
        raise AssertionError("uninjected native IO")
    monkeypatch.setattr(oc_client, "oc_call", forbidden)
    monkeypatch.setattr(oc_client, "oc_raw", forbidden)
    native = Native()
    checker = ready.ChatGptReadiness(call=native.call, clock=lambda: native.now, sleep=native.sleep,
                                    timeout=2, probe_timeout=3, lock_path=tmp_path / "switch.lock")
    yield native, checker
    assert leaks == []


def test_ready_at_once_uses_native_api_and_one_named_low_effort_probe_then_cleans(rig):
    native, checker = rig
    result = checker.use("cred_personal")
    assert result["ok"] and result["proof"]["answer"] == "OK"
    assert result["proof"]["locations"] == ["/service-default", "/tmp", "/worker"]
    assert native.activations == ["cred_personal"] and len(native.prompts) == 1
    assert native.now == 0 and native.sessions == {}
    create = next(b for m, p, b, _ in native.calls if m == "POST" and p == "/api/session")
    assert create["title"] == "ChatGPT account readiness probe"
    assert create["model"] == {"providerID": "openai", "id": "gpt-6.1-sol-fast", "variant": "low"}
    assert result["proof"]["model"] == "openai/gpt-6.1-sol-fast"
    assert create["location"] == {"directory": "/tmp"}
    assert "atomic fleet switch" in result["detail"]
    assert not any(m == "GET" and p.startswith("/api/credential") for m, p, *_ in native.calls)


def test_one_ready_location_does_not_certify_another_delayed_worker_location(rig):
    native, checker = rig
    native.delays[("cred_personal", "/worker")] = 1.5
    result = checker.use("cred_personal")
    assert result["ok"] and native.now == 1.5
    assert len(native.prompts) == 1 and native.activations == ["cred_personal"]


def test_catalog_never_ready_restores_previous_and_proves_it_without_probing_bad_login(rig):
    native, checker = rig
    native.delays["cred_personal"] = 999
    result = checker.use("cred_personal")
    assert not result["ok"] and result["restored"]
    assert "within 2 s" in result["detail"] and "switched back to work, which answered OK" in result["detail"]
    assert native.activations == ["cred_personal", "cred_work"]
    assert [a for _, a, _ in native.prompts] == ["cred_work"] and not native.sessions


@pytest.mark.parametrize("answer", ["FAIL", "not OK", "OK plus words", "WAIT"])
def test_failed_wrong_or_timed_out_probe_switches_back_and_requires_its_ok(rig, answer):
    native, checker = rig
    native.answers["cred_personal"] = answer
    result = checker.use("cred_personal")
    assert not result["ok"] and result["restored"] and result["rollbackProof"]["answer"] == "OK"
    assert native.activations == ["cred_personal", "cred_work"]
    assert [a for _, a, _ in native.prompts] == ["cred_personal", "cred_work"]
    assert native.sessions == {}
    if answer == "WAIT":
        assert native.now == 3 and "within 3 s" in result["detail"]


@pytest.mark.parametrize("broken_rollback", ["catalog", "probe", "activation"])
def test_switch_back_failure_is_plain_non_success_not_a_restoration_claim(rig, broken_rollback):
    native, checker = rig
    native.answers["cred_personal"] = "FAIL"
    if broken_rollback == "catalog":
        native.delays["cred_work"] = 999
    elif broken_rollback == "probe":
        native.answers["cred_work"] = "FAIL"
    else:
        def activate(key):
            native.activations.append(key)
            if key == "cred_work":
                raise RuntimeError("SECRET rollback response")
            native.active = key
        checker.activate = activate
    result = checker.use("cred_personal")
    assert not result["ok"] and result["restored"] is False
    assert "NOT verified" in result["detail"] and "active login:" in result["detail"]
    assert "SECRET" not in json.dumps(result) and native.sessions == {}


def test_lost_activation_reply_is_read_and_proved_not_replayed(rig):
    native, checker = rig
    native.on_activate = lambda key: (_ for _ in ()).throw(TimeoutError("SECRET headers"))
    result = checker.use("cred_personal")
    assert result["ok"] and result["nativeProblem"] == "TimeoutError"
    assert native.activations == ["cred_personal"] and "SECRET" not in json.dumps(result)


def test_lost_rollback_reply_can_still_be_verified(rig):
    native, checker = rig
    native.answers["cred_personal"] = "FAIL"
    native.on_activate = lambda key: (_ for _ in ()).throw(TimeoutError("SECRET headers"))
    result = checker.use("cred_personal")
    assert not result["ok"] and result["restored"]
    assert native.activations == ["cred_personal", "cred_work"]


def test_observed_external_third_account_is_not_probed_or_overwritten(rig):
    native, checker = rig
    native.on_activate = lambda key: setattr(native, "active", "cred_third")
    result = checker.use("cred_personal")
    assert not result["ok"] and result["phase"] == "changed"
    assert native.active == "cred_third" and native.activations == ["cred_personal"] and not native.prompts


def test_already_selected_still_requires_probe_not_merely_active_readback(rig):
    native, checker = rig
    result = checker.use("cred_work")
    assert result["ok"] and not result["attempted"] and len(native.prompts) == 1 and not native.activations
    native.answers["cred_work"] = "FAIL"
    result = checker.use("cred_work")
    assert not result["ok"] and "already active" in result["detail"] and not native.activations


def test_catalog_status_is_read_only_and_explicitly_not_a_login_probe(rig):
    native, checker = rig
    result = checker.check()
    assert result["proof"]["probed"] is False and result["proof"]["answer"] is None
    assert all(m == "GET" for m, *_ in native.calls)
    assert not native.activations and not native.prompts


def test_post_probe_samples_new_running_locations_before_success(rig):
    native, checker = rig
    native.extra_running = True
    native.delays[("cred_personal", "/new-worker")] = 1
    result = checker.use("cred_personal")
    assert result["ok"] and "/new-worker" in result["proof"]["locations"] and native.now == 1
    assert len(native.prompts) == 1


def test_wrong_model_or_unfinished_answer_cannot_certify_login(rig):
    native, checker = rig
    call = native.call
    def wrong_model(method, route, body=None, timeout=10):
        result = call(method, route, body, timeout)
        if method == "GET" and "/message?" in route and native.active == "cred_personal":
            result[-1]["model"]["id"] = "some-other-model"
        return result
    checker.call = wrong_model
    result = checker.use("cred_personal")
    assert not result["ok"] and result["restored"]


def test_cleanup_failure_is_reported_but_does_not_undo_a_working_login(rig):
    native, checker = rig
    native.cleanup_fails = True
    result = checker.use("cred_personal")
    assert result["ok"] and native.activations == ['cred_personal']
    assert "Probe cleanup" in result["detail"] and "SECRET" not in json.dumps(result)
    assert len(native.sessions) == 1


@pytest.mark.parametrize('failed_call', ['create', 'prompt'])
def test_lost_probe_admission_reply_cleans_only_known_session_and_restores(rig, failed_call):
    native, checker = rig
    call = native.call
    def lost_reply(method, route, body=None, timeout=10):
        result = call(method, route, body, timeout)
        target = '/api/session' if failed_call == 'create' else '/prompt'
        if method == 'POST' and (route == target or route.endswith(target)) and native.active == 'cred_personal':
            raise TimeoutError('SECRET response and headers')
        return result
    checker.call = lost_reply
    result = checker.use('cred_personal')
    assert not result['ok'] and result['restored'] and native.sessions == {}
    assert native.activations == ['cred_personal', 'cred_work']
    assert 'SECRET' not in json.dumps(result)


def test_preflight_and_expected_active_do_not_switch_unresolved_intents(rig):
    native, checker = rig
    assert not checker.use("cred_missing")["ok"]
    result = checker.use("cred_personal", expected_active_id="cred_third")
    assert result["phase"] == "conflict"
    assert native.activations == [] and native.prompts == []


def test_cli_maps_label_exits_nonzero_on_good_rollback_and_emits_one_line(rig, monkeypatch, tmp_path, capsys):
    native, checker = rig
    native.delays["cred_personal"] = 999
    monkeypatch.setattr(cli, "ChatGptReadiness", lambda **kw: checker)
    monkeypatch.setattr(accounts, "account_for_label", lambda label: accounts.Account(label, tmp_path, "cred_personal"))
    assert cli.main(["use", "personal"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and "switched back to work, which answered OK" in lines[0]


def test_cli_read_only_status_json_never_sends_or_switches(rig, monkeypatch, capsys):
    native, checker = rig
    monkeypatch.setattr(cli, "ChatGptReadiness", lambda **kw: checker)
    assert cli.main(["status", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and "login not probed" in result["detail"]
    assert all(m == "GET" for m, *_ in native.calls)


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_invalid_timeouts_stop_before_native_io(rig, value):
    native, checker = rig
    with pytest.raises(SystemExit):
        cli.main(["use", "personal", "--timeout", value])
    assert native.calls == []


def test_quota_tail_is_only_account_bound_historical_cache(rig, tmp_path):
    native, _ = rig
    account = accounts.Account("work", tmp_path, "cred_work")
    account.cache_path.parent.mkdir(parents=True)
    account.cache_path.write_text(json.dumps({"cache_tag": account.cache_tag, "observed_at": 1000,
                                           "windows": [{"label": "weekly", "percent": 85}]}))
    assert "historical" in cli.cached_quota(account) and "85%" in cli.cached_quota(account)
    assert cli.cached_quota(accounts.Account("work", tmp_path, "cred_personal")) == ""
    assert not native.calls
