"""Offline off-login Claude census and detached-renewal tests; no network or real credentials."""
import copy
import json
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

import oc_usage as U


NOW = 1_793_000_000.0


@pytest.fixture(autouse=True)
def empty_subscription_registry(monkeypatch, tmp_path):
    import oc_subscriptions as subs
    registry = subs.Registry([], "compat", str(tmp_path / "absent-subscriptions.json"), None, [])
    monkeypatch.setattr(subs, "_current_registry", lambda path=None, ctx=None: registry)
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(U, "CLAUDE_CACHE_DIR", tmp_path / "claude-cache")


SECRET_ACCESS = "NEVER-PRINT-ACCESS"
SECRET_REFRESH = "NEVER-PRINT-REFRESH"


def _login(tmp_path, label="work", remaining=100, refresh=SECRET_REFRESH):
    folder = tmp_path / label
    folder.mkdir()
    path = folder / ".credentials.json"
    oauth = {"accessToken": SECRET_ACCESS, "expiresAt": (NOW + remaining) * 1000,
             "rateLimitTier": "default_claude_max_20x"}
    if refresh is not None:
        oauth["refreshToken"] = refresh
    path.write_text(json.dumps({"claudeAiOauth": oauth}))
    account = {"label": label, "config_dir": str(folder), "epoch": 4, "identity": label[0] * 64}
    return account, path


def _patch_login(monkeypatch, tmp_path, account, path):
    monkeypatch.setattr(U.oc_backend, "credentials_path", lambda selected: path)
    monkeypatch.setattr(U, "CLAUDE_CACHE_DIR", tmp_path / "cache")


def _reading(label="work", **changes):
    base = {"ok": False, "error": "expired", "account": {"label": label, "epoch": 4, "identity": label[0] * 64}}
    return {**base, **changes}


def test_concurrent_callers_start_one_worker_and_dead_marker_expires(tmp_path, monkeypatch):
    account, path = _login(tmp_path)
    _patch_login(monkeypatch, tmp_path, account, path)
    calls = []
    guard = threading.Lock()

    def spawn(argv, **kwargs):
        with guard:
            calls.append((argv, kwargs))
        return SimpleNamespace(pid=4242)

    def claim():
        return U.trigger_claude_renewal(account, _reading(), now=NOW, spawn=spawn)

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: claim(), range(24)))
    assert len(calls) == 1
    assert {r["status"] for r in results} <= {"started", "in_flight"}
    assert sum(r["status"] == "started" for r in results) == 1
    argv, kwargs = calls[0]
    assert argv[:2] == [U.sys.executable, str(U.Path(U.__file__).resolve())]
    assert argv[2:] == ["--account", "work", "--refresh", "--json"]
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == U.subprocess.DEVNULL
    assert kwargs["start_new_session"] is True and kwargs["close_fds"] is True
    assert kwargs["env"]["OC_USAGE_RENEWAL_CACHE_KEY"]
    assert SECRET_ACCESS not in json.dumps(kwargs["env"]) and SECRET_REFRESH not in json.dumps(kwargs["env"])

    markers = list((tmp_path / "cache").glob("*.renewal.json"))
    assert len(markers) == 1 and stat.S_IMODE(markers[0].stat().st_mode) == 0o600
    marker_text = markers[0].read_text()
    assert SECRET_ACCESS not in marker_text and SECRET_REFRESH not in marker_text
    claim = json.loads(marker_text)
    assert claim["expires_at"] == NOW + U.CLAUDE_RENEWAL_TTL
    assert claim["retry_at"] == NOW + U.CLAUDE_RENEWAL_RETRY

    assert claim is not None
    assert U.trigger_claude_renewal(account, _reading(), now=NOW + 1, spawn=spawn)["status"] == "in_flight"
    assert len(calls) == 1
    # No completion cleanup simulates a dead worker. Its old marker must not suppress a later caller forever.
    later = U.trigger_claude_renewal(account, _reading(), now=NOW + U.CLAUDE_RENEWAL_TTL + 1, spawn=spawn)
    assert later["status"] == "started" and len(calls) == 2


def test_worker_completion_clears_only_its_own_claim(tmp_path, monkeypatch):
    account, path = _login(tmp_path)
    _patch_login(monkeypatch, tmp_path, account, path)
    result = U.trigger_claude_renewal(account, _reading(), now=NOW, spawn=lambda *a, **k: SimpleNamespace(pid=1))
    assert result["status"] == "started"
    marker = next((tmp_path / "cache").glob("*.renewal.json"))
    key = marker.name.split(".renewal.json")[0]
    owner = json.loads(marker.read_text())["owner"]
    U._clear_claude_renewal(key, "not-the-owner")
    assert marker.exists()
    U._clear_claude_renewal(key, owner)
    assert not marker.exists()


def test_backoff_not_due_and_missing_refresh_token_never_spawn(tmp_path, monkeypatch):
    account, path = _login(tmp_path, remaining=301)
    _patch_login(monkeypatch, tmp_path, account, path)
    spawn = lambda *a, **k: pytest.fail("must not spawn")
    assert U.trigger_claude_renewal(account, _reading(retry_at=NOW + 500), now=NOW, spawn=spawn) is None
    assert U.trigger_claude_renewal(account, _reading(), now=NOW, spawn=spawn) is None
    document = json.loads(path.read_text())
    del document["claudeAiOauth"]["refreshToken"]
    path.write_text(json.dumps(document))
    assert U.trigger_claude_renewal(account, _reading(), now=NOW, spawn=spawn) is None


def test_spawn_failure_is_honest_and_secret_free(tmp_path, monkeypatch):
    account, path = _login(tmp_path)
    _patch_login(monkeypatch, tmp_path, account, path)

    def failed(*args, **kwargs):
        raise ValueError(SECRET_REFRESH)

    result = U.trigger_claude_renewal(account, _reading(), now=NOW, spawn=failed)
    assert result["status"] == "failed" and result["error"].endswith("(ValueError)")
    assert result["retry_at"] == NOW + U.CLAUDE_RENEWAL_RETRY
    assert SECRET_REFRESH not in json.dumps(result)
    markers = list((tmp_path / "cache").glob("*.renewal.json"))
    assert len(markers) == 1 and json.loads(markers[0].read_text())["status"] == "failed"
    cooled = U.trigger_claude_renewal(account, _reading(), now=NOW + 1,
                                      spawn=lambda *a, **k: pytest.fail("cooldown must not respawn"))
    assert cooled["status"] == "cooldown" and cooled["retry_at"] == result["retry_at"]


def _census_fixture(tmp_path, monkeypatch):
    from claude_headless import accounts as native
    accounts = {}
    for label in ("personal", "work", "third"):
        account, _ = _login(tmp_path, label)
        accounts[label] = account
    monkeypatch.setattr(native, "account_labels", lambda: ["personal", "work", "third"])
    monkeypatch.setattr(U.oc_backend, "selected_account", lambda: accounts["third"])
    primary = _reading("third", ok=True, error=None, plan="max", stale=False,
                       windows=[{"label": "weekly", "percent": 33, "resets_at": NOW + 1000}],
                       observed_at=NOW, age_seconds=0)
    before = copy.deepcopy(primary)
    calls = []

    def named(label, return_account=False, **options):
        calls.append((label, return_account, options))
        if label == "personal":
            reading = _reading(label)
        elif label == "work":
            reading = _reading(label, stale=True, observed_at=NOW - 120, age_seconds=120,
                               windows=[{"label": "weekly", "percent": 22, "resets_at": NOW + 1000}])
        else:
            raise AssertionError("the primary reading must be reused")
        return reading, None, accounts[label]

    monkeypatch.setattr(U, "account_usage", named)
    renewals = []

    def trigger(account, reading, now=None):
        renewals.append(account["label"])
        if account["label"] == "third":
            return None
        return {"status": "started", "retry_at": NOW + 60}

    monkeypatch.setattr(U, "trigger_claude_renewal", trigger)
    return primary, before, calls, renewals


def test_census_has_pending_stale_true_age_selection_and_no_cross_account_numbers(tmp_path, monkeypatch):
    primary, before, calls, renewals = _census_fixture(tmp_path, monkeypatch)
    rows = U.claude_account_census(primary, read_options={"force": True, "renew": True}, now=NOW)
    assert primary == before, "the legacy selected-account object is never overlaid"
    assert [row["label"] for row in rows] == ["personal", "work", "third"]
    assert [row["selected"] for row in rows] == [False, False, True]
    assert [(label, returns, opts["force"], opts["now"]) for label, returns, opts in calls] == [
        ("personal", True, True, NOW), ("work", True, True, NOW)]
    assert calls[0][2]["meter"] is calls[1][2]["meter"]
    assert all("renew" not in opts for _, _, opts in calls)
    assert renewals == ["personal", "work", "third"]

    personal, work, third = rows
    assert personal["status"] == "refresh_triggered" and personal["retry_at"] == NOW + 60
    assert personal["reading"]["error"] == U.CLAUDE_RENEWAL_MESSAGE
    assert personal["reading"]["refresh_triggered"] is True and not personal["reading"].get("windows")
    assert work["status"] == "refresh_triggered" and work["reading"]["stale"] is True
    assert work["reading"]["observed_at"] == NOW - 120 and work["reading"]["age_seconds"] == 120
    assert work["reading"]["windows"][0]["percent"] == 22
    assert work["reading"]["note"] == "Claude login renewal is in flight."
    assert third["status"] == "ok" and third["reading"]["windows"][0]["percent"] == 33

    text = "\n".join(U.render_claude_account_census(rows))
    assert U.CLAUDE_RENEWAL_MESSAGE in text and "STALE" in text
    assert "Claude login renewal is in flight." in text
    assert text.count("selected for new work") == 1
    assert SECRET_ACCESS not in text and SECRET_REFRESH not in text


def test_census_refresh_only_never_triggers_renewal(tmp_path, monkeypatch):
    primary, _, _, _ = _census_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(U, "trigger_claude_renewal", lambda *a, **k: pytest.fail("refresh-only must not renew"))
    rows = U.claude_account_census(primary, allow_renewal=False, now=NOW)
    assert [row["status"] for row in rows] == ["unavailable", "stale", "ok"]
    assert all(not row["reading"].get("refresh_triggered") for row in rows)


def test_census_failed_spawn_does_not_claim_refresh(tmp_path, monkeypatch):
    primary, _, _, _ = _census_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(U, "trigger_claude_renewal", lambda *a, **k: {
        "status": "failed", "retry_at": None, "error": "could not start background Claude renewal (OSError)"})
    rows = U.claude_account_census(primary, now=NOW)
    assert rows[0]["status"] == "auth_needed" and rows[1]["status"] == "stale"
    assert not rows[0]["reading"].get("refresh_triggered")
    assert rows[0]["reading"]["renewal_error"].endswith("(OSError)")


def test_status_precedence_auth_rate_and_locked_vocabulary(tmp_path, monkeypatch):
    primary, _, _, _ = _census_fixture(tmp_path, monkeypatch)

    def named(label, return_account=False, **options):
        reading = _reading(label,
                           needs_login=label == "personal",
                           rate_limited=label == "work",
                           retry_at=NOW + 500 if label == "work" else None,
                           stale=label == "work",
                           windows=[{"label": "weekly", "percent": 22, "resets_at": NOW + 1000}]
                           if label == "work" else [])
        return reading, None, {"label": label, "identity": label[0] * 64}

    monkeypatch.setattr(U, "account_usage", named)
    monkeypatch.setattr(U, "trigger_claude_renewal", lambda *a, **k: pytest.fail("passive read"))
    rows = U.claude_account_census(primary, allow_renewal=False, now=NOW)
    assert [row["status"] for row in rows] == ["auth_needed", "rate_limited", "ok"]
    assert all(row["status"] in {"ok", "stale", "refresh_triggered", "auth_needed",
                                 "rate_limited", "unavailable", "disabled"} for row in rows)


def test_fresh_marker_serves_last_good_without_calling_the_locked_reader(tmp_path, monkeypatch):
    account, path = _login(tmp_path)
    _patch_login(monkeypatch, tmp_path, account, path)
    cache = tmp_path / "cache"
    cache.mkdir()
    key = U.hashlib.sha256(account["identity"].encode()).hexdigest()
    good = {"ok": True, "windows": [{"label": "weekly", "percent": 12, "resets_at": NOW + 1000}],
            "observed_at": NOW - 120, "stale": False}
    (cache / (key + ".json")).write_text(json.dumps({"identity": account["identity"], "last_good": good,
                                                     "latest": {"ok": False, "error": "expired"}}))
    (cache / (key + ".renewal.json")).write_text(json.dumps({"owner": "worker", "expires_at": NOW + 100}))
    monkeypatch.setattr(U.oc_backend, "account_for_label", lambda label: account)
    monkeypatch.setattr(U, "claude_usage", lambda *a, **k: pytest.fail("must not wait on the shared flock"))
    monkeypatch.setattr(U, "claude_frame_line", lambda **kw: None)
    reading, frame, resolved = U.account_usage("work", return_account=True, now=NOW)
    assert reading["stale"] is True and reading["age_seconds"] == 120
    assert reading["windows"][0]["percent"] == 12 and frame is None and resolved == account


def test_main_json_preserves_legacy_claude_and_adds_account_census(monkeypatch, capsys):
    primary = _reading("third", ok=True, error=None, plan="max", stale=False,
                       windows=[{"label": "weekly", "percent": 33, "resets_at": NOW + 1000}])
    original = copy.deepcopy(primary)
    rows = [{"label": "personal", "selected": False, "status": "refresh_triggered", "retry_at": NOW + 60,
             "reading": {"ok": False, "error": U.CLAUDE_RENEWAL_MESSAGE}},
            {"label": "third", "selected": True, "status": "ok", "retry_at": None, "reading": primary}]
    monkeypatch.setattr(U, "claude_usage", lambda **kw: primary)
    monkeypatch.setattr(U, "chatgpt_account_usage", lambda **kw: {"ok": False, "error": "offline"})
    monkeypatch.setattr(U, "claude_account_census", lambda *a, **k: rows)
    monkeypatch.setattr(U.oc_usage_api, "read_all", lambda: {})
    assert U.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"subscriptions"}
    assert "claude" not in data and "claude_accounts" not in data
    assert U.main(["--provider", "claude", "--json"]) == 0
    focused = json.loads(capsys.readouterr().out)
    assert focused["claude"] == original
    assert focused["chatgpt"] is None
    assert focused["claude_frame_line"] is None and focused["claude_accounts"] == rows
    assert focused["claude_accounts"][0]["reading"]["error"] == U.CLAUDE_RENEWAL_MESSAGE


def test_main_refresh_only_keeps_force_and_disables_background_renewal(monkeypatch, capsys):
    primary = _reading("work", ok=True, error=None)
    monkeypatch.setattr(U, "account_usage", lambda label, **kw: (primary, None))
    seen = {}

    def census(*args, **kwargs):
        seen["args"] = args
        seen.update(kwargs)
        return []

    monkeypatch.setattr(U, "claude_account_census", census)
    assert U.main(["--account", "work", "--refresh-only", "--json"]) == 0
    assert seen["allow_renewal"] is False
    assert seen["args"][3] == {}  # B2: only the primary --refresh-only read is forced.
    assert json.loads(capsys.readouterr().out)["claude_accounts"] == []


def test_detached_worker_skips_census_and_registers_own_cleanup(monkeypatch, capsys):
    primary = _reading("work", ok=True, error=None)
    monkeypatch.setenv("OC_USAGE_RENEWAL_WORKER", "worker-owner")
    monkeypatch.setenv("OC_USAGE_RENEWAL_CACHE_KEY", "a" * 64)
    monkeypatch.setattr(U, "account_usage", lambda label, **kw: (primary, None))
    monkeypatch.setattr(U, "claude_account_census", lambda *a, **k: pytest.fail("worker must not recurse"))
    registered = []
    monkeypatch.setattr(U.atexit, "register", lambda fn, *args: registered.append((fn, args)))
    assert U.main(["--account", "work", "--refresh", "--json"]) == 0
    assert registered == [(U._clear_claude_renewal, ("a" * 64, "worker-owner"))]
    assert "claude_accounts" not in json.loads(capsys.readouterr().out)


def test_default_merge_text_order_and_any_claude_account_ok(monkeypatch, capsys):
    primary = _reading("third", ok=False, error="selected unavailable")
    rows = [
        {"label": "personal", "selected": False, "status": "ok", "retry_at": None,
         "reading": _reading("personal", ok=True, error=None, plan="max", windows=[], opus_separate=True)},
        {"label": "third", "selected": True, "status": "unavailable", "retry_at": None, "reading": primary},
    ]
    monkeypatch.setattr(U, "claude_usage", lambda **kw: primary)
    monkeypatch.setattr(U, "chatgpt_account_usage", lambda **kw: {"ok": False, "error": "offline", "notes": []})
    monkeypatch.setattr(U, "claude_frame_line", lambda **kw: None)
    monkeypatch.setattr(U, "claude_account_census", lambda *a, **k: rows)
    monkeypatch.setattr(U.oc_usage_api, "read_all", lambda: {"kimi": {"ok": False}})
    monkeypatch.setitem(U.oc_usage_api.PROVIDERS["kimi"], "render", lambda reading: ["KIMI-BLOCK"])
    assert U.main([]) == 0  # personal is ok although selected Claude, ChatGPT and Kimi all failed
    text = capsys.readouterr().out
    assert text.index("claude:personal") < text.index("claude:third") < text.index("chatgpt:") < text.index("kimi:")
    assert U.main(["--verbose"]) == 0
    verbose = capsys.readouterr().out
    assert verbose.index("account personal") < verbose.index("account third") < verbose.index("ChatGPT plan")


def test_explicit_refresh_skips_background_only_for_its_primary(monkeypatch, capsys):
    primary = _reading("work", ok=True, error=None)
    monkeypatch.setattr(U, "account_usage", lambda label, **kw: (primary, None))
    seen = {}

    def census(*args, **kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr(U, "claude_account_census", census)
    assert U.main(["--account", "work", "--refresh", "--json"]) == 0
    assert seen["allow_renewal"] is True and seen["skip_renewal_label"] == "work"


def test_failed_worker_records_cooldown_and_cleanup_preserves_it(tmp_path, monkeypatch):
    account, path = _login(tmp_path)
    _patch_login(monkeypatch, tmp_path, account, path)
    key = U.hashlib.sha256(account["identity"].encode()).hexdigest()
    owner = "worker-owner"
    marker = tmp_path / "cache" / (key + ".renewal.json")
    marker.parent.mkdir()
    marker.write_text(json.dumps({"owner": owner, "expires_at": NOW + 100}))
    failed = _reading("work", needs_login=True, local_auth_error=True, error="native renewal did not produce a current token")
    result = U._record_claude_renewal_failure(key, owner, failed, now=NOW)
    assert result["status"] == "failed" and result["retry_at"] == NOW + 60
    U._clear_claude_renewal(key, owner)
    assert marker.exists() and json.loads(marker.read_text())["status"] == "failed"
    cooled = U.trigger_claude_renewal(account, _reading(), now=NOW + 1,
                                      spawn=lambda *a, **k: pytest.fail("cooldown must not respawn"))
    assert cooled["status"] == "cooldown" and "native renewal" in cooled["error"]


def test_refresh_triggered_render_has_clock_line_and_far_reset_has_date():
    reading = _reading("work", refresh_triggered=True, status="refresh_triggered", retry_at=NOW,
                       error=U.CLAUDE_RENEWAL_MESSAGE)
    lines = U.render(reading, None)
    expected = U.time.strftime("%H:%M", U.time.localtime(round(NOW / 60) * 60))
    assert any(f"⏳ not available yet — refresh triggered; retry about {expected}" in line for line in lines)
    near = U.when(NOW + 86400, now=NOW)
    far = U.when(NOW + 10 * 86400, now=NOW)
    assert len(near.split()) == 2 and len(far.split()) == 3  # weekday+time versus weekday+date+time
