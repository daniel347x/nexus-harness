"""Offline shared Claude usage admission: canned endpoints, fake logins, process races."""
import copy
import io
import json
import multiprocessing
import os
import stat
import time
import urllib.error
from unittest.mock import create_autospec

import pytest

import oc_usage as usage

NOW = 1792909000.0


@pytest.fixture(autouse=True)
def empty_subscription_registry(monkeypatch, tmp_path):
    import oc_subscriptions as subs
    registry = subs.Registry([], "compat", str(tmp_path / "absent-subscriptions.json"), None, [])
    monkeypatch.setattr(subs, "_current_registry", lambda path=None, ctx=None: registry)
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])


PAYLOAD = {"seven_day": {"utilization": 12, "resets_at": NOW + 86400}}
BANKED = {"cedar_ember": {"eligible": False, "ineligible_reason": "no_grant", "grants": []}}


def setup(tmp_path):
    credentials = tmp_path / "credentials.json"
    credentials.write_text(json.dumps({"claudeAiOauth": {"accessToken": "NEVER-PRINT-TOKEN",
                                                        "expiresAt": (NOW + 100000) * 1000}}))
    account = {"label": "personal", "epoch": 1, "identity": "a" * 24}
    return credentials, account, tmp_path / "cache"


def call(credentials, account, cache, fetch, now=NOW, **kw):
    return usage.claude_usage(fetch, credentials, now=now, account=account, cache_dir=cache, **kw)


def success(calls):
    def fetch(url, headers):
        calls.append(url)
        return copy.deepcopy(BANKED if url == usage.CLAUDE_RESETS_URL else PAYLOAD)
    return fetch


def test_selected_and_named_epoch_views_share_one_identity_reading(tmp_path):
    credentials, account, cache = setup(tmp_path)
    calls = []
    a = call(credentials, account, cache, success(calls))
    b = call(credentials, {**account, "epoch": 8}, cache, success(calls), NOW + 5)
    assert a["ok"] and b["ok"] and len(calls) == 2
    assert b["account"]["epoch"] == 8 and b["age_seconds"] == 5
    assert b["observed_at"] == NOW
    files = list(cache.glob("*.json"))
    assert len(files) == 1 and stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert "NEVER-PRINT-TOKEN" not in files[0].read_text()


def test_ordinary_ttl_manual_refresh_and_banked_longer_ttl(tmp_path):
    credentials, account, cache = setup(tmp_path)
    calls = []
    fetch = success(calls)
    call(credentials, account, cache, fetch)
    call(credentials, account, cache, fetch, NOW + 29, force=True)
    assert len(calls) == 2
    call(credentials, account, cache, fetch, NOW + 30, force=True)
    assert calls.count(usage.CLAUDE_USAGE_URL) == 2 and calls.count(usage.CLAUDE_RESETS_URL) == 2
    call(credentials, account, cache, fetch, NOW + 149)
    assert len(calls) == 4
    call(credentials, account, cache, fetch, NOW + 150)
    assert len(calls) == 5
    call(credentials, account, cache, fetch, NOW + 3631)
    assert calls.count(usage.CLAUDE_RESETS_URL) == 3


def test_429_retains_last_good_with_real_age_and_shared_retry_after(tmp_path):
    credentials, account, cache = setup(tmp_path)
    calls = []
    call(credentials, account, cache, success(calls))
    def limited(url, headers):
        calls.append(url)
        raise usage.UsageHTTPError(429, retry_after=600)
    old = call(credentials, account, cache, limited, NOW + 120)
    assert not old["ok"] and old["stale"] and old["windows"][0]["percent"] == 12
    assert old["observed_at"] == NOW and old["age_seconds"] == 120
    assert old["rate_limited"] and old["retry_at"] == NOW + 720 and old["note"]
    for delta in (121, 150, 300, 719):
        again = call(credentials, account, cache, limited, NOW + delta, force=True)
        assert again["retry_at"] == NOW + 720
    assert len(calls) == 3  # no banked read while its one-hour cache is valid
    restored = call(credentials, account, cache, success(calls), NOW + 720)
    assert restored["ok"] and not restored["stale"] and not restored.get("rate_limited")
    assert restored["observed_at"] == NOW + 720


def test_primary_429_stops_the_banked_request_even_without_last_good(tmp_path):
    credentials, account, cache = setup(tmp_path)
    calls = []
    def limited(url, headers):
        calls.append(url)
        raise usage.UsageHTTPError(429)
    first = call(credentials, account, cache, limited)
    assert first["rate_limited"] and first["retry_at"] >= NOW + 120 and not first.get("windows")
    call(credentials, account, cache, limited, NOW + 31, force=True)
    assert len(calls) == 1
    second = call(credentials, account, cache, limited, first["retry_at"])
    assert second["retry_at"] - first["retry_at"] > first["retry_at"] - NOW


def test_backoff_is_per_identity_not_per_label_or_global(tmp_path):
    credentials, account, cache = setup(tmp_path)
    def limited(*args):
        raise usage.UsageHTTPError(429, retry_after=1000)
    call(credentials, account, cache, limited)
    calls = []
    # Re-enrolling a label cannot show the old account's reading or inherit its backoff.
    other = call(credentials, {**account, "identity": "b" * 24}, cache, success(calls), NOW + 1)
    assert other["ok"] and len(calls) == 2
    duplicate = call(credentials, {**account, "label": "work"}, cache, success(calls), NOW + 2)
    assert duplicate["rate_limited"] and duplicate["account"]["label"] == "work" and len(calls) == 2


def test_non429_failure_is_shared_and_retains_last_good(tmp_path):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    calls = []
    def fail(url, headers):
        calls.append(url)
        raise usage.UsageHTTPError(503)
    result = call(credentials, account, cache, fail, NOW + 120)
    assert result["stale"] and not result["ok"] and result["windows"]
    call(credentials, account, cache, fail, NOW + 121)
    assert len(calls) == 1


@pytest.mark.parametrize("header,expected", [("180", 180), ("nonsense", None), ("-2", None),
    ("Sun, 25 Oct 2026 06:19:40 GMT", 180), ("Sun, 25 Oct 2026 06:19:40", 180)])
def test_http_retry_after_seconds_and_http_date_are_preserved(monkeypatch, header, expected):
    class Opener:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(request.full_url, 429, "limited", {"Retry-After": header},
                                         io.BytesIO(b'{"secret":"NEVER-PRINT"}'))
    monkeypatch.setattr(usage.time, "time", lambda: 1792909000)
    monkeypatch.setattr(usage.urllib.request, "build_opener", lambda *a: Opener())
    with pytest.raises(usage.UsageHTTPError) as caught:
        usage.http_json("https://example.invalid", {})
    assert caught.value.retry_after == expected
    assert "NEVER-PRINT" not in str(caught.value)


@pytest.mark.skipif(os.name != "posix", reason="WSL interprocess flock")
def test_concurrent_process_readers_fetch_once_and_share_429(tmp_path):
    credentials, account, cache = setup(tmp_path)
    ctx = multiprocessing.get_context("fork")
    gate, results = ctx.Event(), ctx.Queue()
    marker = tmp_path / "requests"
    def run():
        def fetch(url, headers):
            with marker.open("a") as f:
                f.write(url + "\n")
            time.sleep(.15)
            raise usage.UsageHTTPError(429, retry_after=500)
        gate.wait(5)
        results.put(call(credentials, account, cache, fetch))
    children = [ctx.Process(target=run) for _ in range(4)]
    try:
        for child in children:
            child.start()
        gate.set()
        readings = [results.get(timeout=10) for _ in children]
        for child in children:
            child.join(5)
            assert child.exitcode == 0
        assert all(r["rate_limited"] and r["retry_at"] == NOW + 500 for r in readings)
        assert len(marker.read_text().splitlines()) == 1
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join(5)


def test_stale_cli_output_is_historical_not_current(tmp_path):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    def limited(*args):
        raise usage.UsageHTTPError(429)
    reading = call(credentials, account, cache, limited, NOW + 120)
    text = "\n".join(usage.render(reading, None))
    assert "12%" in text and "as of" in text and "STALE" in text
    assert "recorded reset" in text and "NEVER-PRINT-TOKEN" not in text


def test_banked_credits_have_their_own_measurement_age(tmp_path):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    reading = call(credentials, account, cache, success([]), NOW + 120)
    assert reading["observed_at"] == NOW + 120 and reading["age_seconds"] == 0
    assert reading["reset_credits_observed_at"] == NOW and reading["reset_credits_age_seconds"] == 120


@pytest.mark.parametrize("bad", [[], {}, {"limits": [42]},
    {"limits": [{"kind": "weekly_scoped", "scope": {"model": "bad"}}]}])
def test_changed_provider_shape_keeps_good_and_persists_the_failure(tmp_path, bad):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    result = call(credentials, account, cache, lambda *a: bad, NOW + 120)
    assert not result["ok"] and result["stale"] and result["windows"][0]["percent"] == 12
    again = call(credentials, account, cache, lambda *a: pytest.fail("shared failure gap"), NOW + 121)
    assert not again["ok"] and again["stale"] and again["observed_at"] == NOW


def test_manual_cli_forwards_force_and_never_reads_chatgpt_for_a_named_claude(monkeypatch, capsys):
    raw = {"ok": False, "rate_limited": True, "retry_at": NOW + 500}
    read = create_autospec(usage.account_usage, return_value=(raw, None))
    census = create_autospec(usage.claude_account_census, return_value=[])
    monkeypatch.setattr(usage, "account_usage", read)
    monkeypatch.setattr(usage, "claude_account_census", census)
    monkeypatch.setattr(usage, "chatgpt_account_usage", lambda **kw: pytest.fail("Claude-only"))
    assert usage.main(["--account", "work", "--refresh", "--json"]) == 1
    meter = read.call_args.kwargs["meter"]
    assert isinstance(meter, usage.ClaudeMeterRead)
    read.assert_called_once_with("work", force=True, renew=True, meter=meter)
    census.assert_called_once_with(raw, None, "work", {"renew": True}, allow_renewal=True,
                                   skip_renewal_label="work", meter=meter)
    assert json.loads(capsys.readouterr().out)["claude"]["retry_at"] == NOW + 500


def test_retry_after_starts_at_response_not_before_a_slow_request(tmp_path, monkeypatch):
    credentials, account, cache = setup(tmp_path)
    clock = [NOW]
    monkeypatch.setattr(usage.time, "time", lambda: clock[0])
    def fetch(url, headers):
        clock[0] += 10
        if url == usage.CLAUDE_RESETS_URL:
            return BANKED
        raise usage.UsageHTTPError(429, retry_after=600)
    reading = usage.claude_usage(fetch, credentials, account=account, cache_dir=cache)
    assert reading["retry_at"] == NOW + 610


def test_a_short_retry_after_does_not_wait_for_the_ordinary_ttl_after_it_expires(tmp_path):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    def limited(*args):
        raise usage.UsageHTTPError(429, retry_after=45)
    first = call(credentials, account, cache, limited, NOW + 30, force=True)
    assert first["retry_at"] == NOW + 75
    call(credentials, account, cache, lambda *a: pytest.fail("before retry time"), NOW + 74)
    resumed = call(credentials, account, cache, success([]), NOW + 75)
    assert resumed["ok"] and resumed["observed_at"] == NOW + 75 and not resumed["stale"]


def test_banked_only_429_does_not_starve_healthy_quota_and_is_shared(tmp_path):
    credentials, account, cache = setup(tmp_path)
    calls = []
    def fetch(url, headers):
        calls.append(url)
        if url == usage.CLAUDE_RESETS_URL:
            raise usage.UsageHTTPError(429, retry_after=600)
        return PAYLOAD
    first = call(credentials, account, cache, fetch)
    assert first["ok"] and first["windows"][0]["percent"] == 12
    assert first["reset_credits_rate_limited"] and first["reset_credits_retry_at"] == NOW + 600
    assert not first.get("rate_limited") and first.get("reset_credits") is None
    for at in (NOW + 120, NOW + 150, NOW + 240):
        again = call(credentials, account, cache, fetch, at, force=True)
        assert again["ok"] and again["observed_at"] == at
        assert again["reset_credits_retry_at"] == NOW + 600
    assert calls[0] == usage.CLAUDE_USAGE_URL and calls.count(usage.CLAUDE_RESETS_URL) == 1
    resumed = call(credentials, account, cache, fetch, NOW + 600)
    assert resumed["ok"] and calls.count(usage.CLAUDE_RESETS_URL) == 2
    assert resumed["reset_credits_retry_at"] == NOW + 1200


def test_banked_last_good_survives_banked_only_429(tmp_path):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    def fetch(url, headers):
        if url == usage.CLAUDE_RESETS_URL:
            raise usage.UsageHTTPError(429)
        return PAYLOAD
    reading = call(credentials, account, cache, fetch, NOW + 30, force=True)
    assert reading["ok"] and reading["observed_at"] == NOW + 30
    assert reading["reset_credits"] == [] and reading["reset_credits_stale"]
    assert reading["reset_credits_observed_at"] == NOW and reading["reset_credits_age_seconds"] == 30


def test_lock_timeout_serves_atomic_last_good_without_unlocked_requests(tmp_path, monkeypatch):
    import fcntl
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    def busy(*args):
        raise BlockingIOError()
    clock = iter([0, 46])
    monkeypatch.setattr(fcntl, "flock", busy)
    monkeypatch.setattr(usage.time, "monotonic", lambda: next(clock))
    result = call(credentials, account, cache, lambda *a: pytest.fail("no unlocked request"), NOW + 120)
    assert not result["ok"] and result["stale"] and result["windows"][0]["percent"] == 12
    assert result["observed_at"] == NOW and result["age_seconds"] == 120


@pytest.mark.parametrize("missing", [True, False])
def test_missing_or_expired_login_retains_independent_banked_snapshot(tmp_path, missing):
    credentials, account, cache = setup(tmp_path)
    def quota_fails(url, headers):
        if url == usage.CLAUDE_USAGE_URL:
            raise usage.UsageHTTPError(503)
        return BANKED
    first = call(credentials, account, cache, quota_fails)
    assert not first["ok"] and first["reset_credits"] == []
    if missing:
        credentials.unlink()
    else:
        auth = json.loads(credentials.read_text())
        auth["claudeAiOauth"]["expiresAt"] = NOW * 1000
        credentials.write_text(json.dumps(auth))
    result = call(credentials, account, cache, lambda *a: pytest.fail("no usable login"), NOW + 120)
    assert not result["ok"] and not result.get("windows")
    assert result["reset_credits"] == [] and result["reset_credits_stale"]
    assert result["reset_credits_age_seconds"] == 120


def expire(credentials, at=NOW, refresh='NEVER-PRINT-REFRESH'):
    document = json.loads(credentials.read_text())
    document['claudeAiOauth'].update(expiresAt=at * 1000, refreshToken=refresh)
    credentials.write_text(json.dumps(document))


@pytest.mark.parametrize('force', [False, True])
def test_local_expiry_never_stamps_attempt_and_recovery_never_replays_old_error(tmp_path, force):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    expire(credentials)
    failed = call(credentials, account, cache, lambda *a: pytest.fail('local expiry sent no GET'), NOW + 120)
    state = json.loads(next(cache.glob('*.json')).read_text())
    assert state['attempted_at'] == NOW, 'a local expiry is not a request attempt'
    assert failed['stale'] and failed['windows'][0]['percent'] == 12
    expire(credentials, NOW + 100000)
    calls = []
    recovered = call(credentials, account, cache, success(calls), NOW + 121, force=force)
    assert recovered['ok'] and not recovered['stale']
    assert recovered['observed_at'] == NOW + 121
    assert calls[0] == usage.CLAUDE_USAGE_URL


@pytest.mark.parametrize('force', [False, True])
def test_preupgrade_expiry_attempt_is_not_replayed_after_native_renewal(tmp_path, force):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    path = next(cache.glob('*.json'))
    state = json.loads(path.read_text())
    state.update(attempted_at=NOW + 120, latest={'ok': False,
        'error': "Claude Code's OAuth token expired at Thu 06:12 (Claude Code renews it on its next call)"})
    path.write_text(json.dumps(state))  # old writer stamped a local check; native token is already valid
    calls = []
    result = call(credentials, account, cache, success(calls), NOW + 121, force=force)
    assert result['ok'] and not result['stale'] and result['observed_at'] == NOW + 121
    assert calls[0] == usage.CLAUDE_USAGE_URL


@pytest.mark.parametrize('config_dir', [None, 'work-login'])
def test_deliberate_refresh_renews_only_its_native_folder_then_bypasses_recent_failure(tmp_path, monkeypatch, config_dir):
    credentials, account, cache = setup(tmp_path)
    if config_dir:
        account.update(label='work', config_dir=str(tmp_path / config_dir))
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '/some/other/agent-login')
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'NEVER-PRINT-INHERITED-KEY')
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN', 'NEVER-PRINT-INHERITED-TOKEN')
    monkeypatch.setattr(usage, 'CLAUDE_CACHE_DIR', tmp_path / 'private-state')
    call(credentials, account, cache, success([]))
    expire(credentials)
    call(credentials, account, cache, lambda *a: pytest.fail('expired'), NOW + 120)
    spawns = []

    def native(argv, **kw):
        spawns.append((argv, kw))
        expire(credentials, NOW + 100000)
        return type('Result', (), {'returncode': 0})()

    monkeypatch.setattr(usage.subprocess, 'run', native)
    calls = []
    result = call(credentials, account, cache, success(calls), NOW + 121, force=True, renew=True)
    assert result['ok'] and not result['stale'] and result['account']['label'] == account['label']
    assert result['observed_at'] == NOW + 121 and calls[0] == usage.CLAUDE_USAGE_URL
    assert len(spawns) == 1
    argv, kw = spawns[0]
    assert argv[1:3] == ['-p', '/context'] and '--bare' not in argv
    for flag in ('--safe-mode', '--no-session-persistence', '--strict-mcp-config', '--no-chrome'):
        assert flag in argv
    assert argv[argv.index('--tools') + 1] == ''
    assert argv[argv.index('--setting-sources') + 1] == ''
    assert json.loads(argv[argv.index('--settings') + 1])['disableAllHooks'] is True
    assert json.loads(argv[argv.index('--mcp-config') + 1]) == {'mcpServers': {}}
    assert kw['env'].get('CLAUDE_CONFIG_DIR') == account.get('config_dir')
    assert 'ANTHROPIC_API_KEY' not in kw['env'] and 'CLAUDE_CODE_OAUTH_TOKEN' not in kw['env']
    assert kw['stdin'] == kw['stdout'] == kw['stderr'] == usage.subprocess.DEVNULL
    assert kw['timeout'] == 45
    assert 'NEVER-PRINT' not in next(cache.glob('*.json')).read_text()
    # A second deliberate click on a now-healthy token still obeys the existing request gap.
    again = call(credentials, account, cache, success(calls), NOW + 122, force=True, renew=True)
    assert again['observed_at'] == NOW + 121 and len(spawns) == 1 and len(calls) == 2


@pytest.mark.parametrize('remaining,expected', [(-1, 1), (0, 1), (299, 1), (300, 1), (301, 0)])
def test_native_renewal_is_due_only_within_five_minutes(tmp_path, monkeypatch, remaining, expected):
    credentials, account, cache = setup(tmp_path)
    expire(credentials, NOW + remaining)
    monkeypatch.setattr(usage, 'CLAUDE_CACHE_DIR', tmp_path / 'private-state')
    spawns = []

    def native(*args, **kw):
        spawns.append(True)
        expire(credentials, NOW + 100000)

    monkeypatch.setattr(usage.subprocess, 'run', native)
    assert call(credentials, account, cache, success([]), force=True, renew=True)['ok']
    assert len(spawns) == expected


@pytest.mark.parametrize('force', [False, True])
def test_automatic_and_force_only_reads_never_spawn_claude(tmp_path, monkeypatch, force):
    credentials, account, cache = setup(tmp_path)
    expire(credentials, NOW + 100)
    monkeypatch.setattr(usage.subprocess, 'run', lambda *a, **k: pytest.fail('only deliberate renewal may spawn Claude'))
    assert call(credentials, account, cache, success([]), force=force)['ok']
    expire(credentials, NOW + 120)
    result = call(credentials, account, cache, lambda *a: pytest.fail('expired'), NOW + 121, force=force)
    assert not result['ok'] and result['local_auth_error'] and not result['needs_login']
    assert '--refresh' in result['error']


@pytest.mark.parametrize('refresh', ['', None])
def test_missing_refresh_token_is_account_named_needs_login_with_historical_numbers(tmp_path, monkeypatch, refresh):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    expire(credentials, refresh=refresh)
    monkeypatch.setattr(usage.subprocess, 'run', lambda *a, **k: pytest.fail('cannot renew without a refresh token'))
    result = call(credentials, account, cache, lambda *a: pytest.fail('expired'), NOW + 120, force=True, renew=True)
    assert not result['ok'] and result['needs_login'] and result['stale']
    assert 'personal needs login' in result['error'] and 'no refresh token' in result['error']
    assert result['windows'][0]['percent'] == 12 and result['observed_at'] == NOW
    assert json.loads(next(cache.glob('*.json')).read_text())['attempted_at'] == NOW


@pytest.mark.parametrize('clear_login', [False, True])
def test_failed_native_renewal_is_needs_login_without_secret_diagnostics(tmp_path, monkeypatch, clear_login):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))
    expire(credentials)
    monkeypatch.setattr(usage, 'CLAUDE_CACHE_DIR', tmp_path / 'private-state')

    def failed(*a, **k):
        if clear_login:
            credentials.write_text('{}')  # native invalid_grant can clear its unusable stored login
        raise RuntimeError('NEVER-PRINT-REFRESH')

    monkeypatch.setattr(usage.subprocess, 'run', failed)
    result = call(credentials, account, cache, lambda *a: pytest.fail('no token'), NOW + 120, force=True, renew=True)
    assert result['needs_login'] and 'personal needs login' in result['error']
    assert result['stale'] and result['windows'][0]['percent'] == 12
    assert 'NEVER-PRINT' not in json.dumps(result)


def test_a_native_save_is_adopted_even_if_the_local_command_then_times_out(tmp_path, monkeypatch):
    credentials, account, cache = setup(tmp_path)
    expire(credentials)
    monkeypatch.setattr(usage, 'CLAUDE_CACHE_DIR', tmp_path / 'private-state')

    def saved_then_failed(*a, **kw):
        expire(credentials, NOW + 100000)
        raise usage.subprocess.TimeoutExpired('native /context', 45)

    monkeypatch.setattr(usage.subprocess, 'run', saved_then_failed)
    assert call(credentials, account, cache, success([]), force=True, renew=True)['ok']


def test_provider_backoff_prevents_even_a_deliberate_native_renewal(tmp_path, monkeypatch):
    credentials, account, cache = setup(tmp_path)
    call(credentials, account, cache, success([]))

    def limited(*a):
        raise usage.UsageHTTPError(429, retry_after=600)

    call(credentials, account, cache, limited, NOW + 120)
    expire(credentials)
    monkeypatch.setattr(usage.subprocess, 'run', lambda *a, **k: pytest.fail('provider backoff wins'))
    result = call(credentials, account, cache, lambda *a: pytest.fail('provider backoff wins'),
                  NOW + 121, force=True, renew=True)
    assert result['retry_at'] == NOW + 720 and result['windows'][0]['percent'] == 12


def test_refresh_only_cli_is_a_nonrenewing_force_read(monkeypatch, capsys):
    raw = {"ok": True}
    read = create_autospec(usage.account_usage, return_value=(raw, None))
    census = create_autospec(usage.claude_account_census, return_value=[])
    monkeypatch.setattr(usage, "account_usage", read)
    monkeypatch.setattr(usage, "claude_account_census", census)
    assert usage.main(['--account', 'work', '--refresh-only', '--json']) == 0
    meter = read.call_args.kwargs["meter"]
    assert isinstance(meter, usage.ClaudeMeterRead)
    read.assert_called_once_with("work", force=True, meter=meter)
    census.assert_called_once_with(raw, None, "work", {}, allow_renewal=False, skip_renewal_label=None, meter=meter)
    assert json.loads(capsys.readouterr().out)["claude_accounts"] == []
