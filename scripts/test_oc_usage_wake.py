"""Offline meter-wake fixtures: the generic claim and detached start, Grok's wake call and the ledger's call load.

No test reaches OpenCode, systemd or a provider: spawns are recorded, the OpenCode client is a fake, and the
credential getter is a fixture that answers only the two read routes."""
import copy
import json
import sqlite3
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

import oc_client
import oc_usage
import oc_usage_api as api
import oc_usage_grok as grok
import oc_usage_ledger as ledger
import oc_usage_wake as wake

NOW = 1_794_200_000.0
ACCESS = "fixture-wake-access-secret"
REFRESH = "fixture-wake-refresh-secret"
PRIVATE = "fixture-wake-private-body"


def oauth(expires, credential_id="cred_active"):
    return {"id": credential_id, "integrationID": "xai", "label": "Fixture subscription",
            "value": {"type": "oauth", "access": ACCESS, "refresh": REFRESH, "expires": expires * 1000,
                      "methodID": "device"}}


def connection(credential_id="cred_active", method="oauth"):
    return {"id": credential_id, "type": "credential", "label": "Fixture subscription", "method": method}


class Credentials:
    """The two read routes only; ``renew_at`` moves the saved expiry the way OpenCode's own refresh would."""

    def __init__(self, expires, connections=None):
        self.expires, self.calls = expires, []
        self.connections = [connection()] if connections is None else connections

    def __call__(self, route, timeout):
        self.calls.append(route)
        if route == "/api/integration":
            return [{"id": "xai", "connections": copy.deepcopy(self.connections)}]
        assert route == "/api/credential"  # never a refresh, activation or write route
        return [oauth(self.expires)]


class FakeOpenCode:
    """Session create / prompt / wait / delete, recorded; ``on_wait`` simulates what the call does to the token."""

    parse_model_ref = staticmethod(oc_client.parse_model_ref)
    msg_error = staticmethod(oc_client.msg_error)

    def __init__(self, on_wait=None, create=(200, {"id": "ses_wake"}), wait_error=None, messages=()):
        self.on_wait, self.create, self.wait_error, self.messages = on_wait, create, wait_error, list(messages)
        self.calls = []

    def oc_create_session(self, **kwargs):
        self.calls.append(("create", kwargs))
        return self.create

    def oc_prompt(self, sid, text):
        self.calls.append(("prompt", sid, text))
        return 200, {"id": "msg_x"}

    def oc_wait(self, sid, timeout):
        self.calls.append(("wait", sid, timeout))
        if self.wait_error:
            raise self.wait_error
        if self.on_wait:
            self.on_wait()
        return 204, None

    def oc_recent_messages(self, sid, n):
        return copy.deepcopy(self.messages)

    def oc_interrupt(self, sid):
        self.calls.append(("interrupt", sid))
        return 200, None

    def oc_delete(self, sid):
        self.calls.append(("delete", sid))
        return 200, True

    def names(self):
        return [call[0] for call in self.calls]


class Spawns:
    def __init__(self, error=None):
        self.calls, self.error, self.lock = [], error, threading.Lock()

    def __call__(self, argv, **kwargs):
        with self.lock:
            self.calls.append((argv, kwargs))
        if self.error:
            raise self.error
        return SimpleNamespace(pid=4242)


@pytest.fixture
def spawns(monkeypatch):
    recorder = Spawns()
    monkeypatch.setattr(wake, "_SPAWN", recorder)
    return recorder


@pytest.fixture
def fake_provider(monkeypatch):
    """A registry-only provider whose wake is fully scripted: due when the reading says so, run records its target."""
    runs = []
    state = {"ok": True}

    def due(reading, now):
        return reading.get("due_reason")

    def run(target):
        runs.append(target)
        return {"ok": state["ok"], "detail": "fixture renewed" if state["ok"] else "fixture refused"}

    monkeypatch.setitem(api.PROVIDERS, "fakewake", {
        "id": "fakewake", "registry_only": True, "source": "fixture", "cache": "fakewake",
        "wake": {"what": "a fixture wake", "due": due, "run": run, "ttl": 120, "cooldown": 600},
        "capabilities": {}})
    return SimpleNamespace(runs=runs, state=state)


def stale_grok(expires=NOW - 60, active=True, **changes):
    reading = {"provider": "grok", "ok": False, "status": "stale", "stale": True,
               "error": f"Grok subscription access token expired; {grok.REFRESH_NOTE}",
               "account": {"label": "main", "identity": "cred_active", "active": active},
               "windows": [{"id": "weekly", "percent_used": 57}], "notes": [],
               "provider_data": {"token_expires_at": expires}}
    reading.update(changes)
    return reading


# ------------------------------------------------------------------------------------------------ generic engine

def test_no_declared_wake_leaves_the_reading_untouched(spawns):
    reading = {"provider": "kimi", "ok": False, "status": "stale", "notes": []}
    assert wake.hook("kimi") is None and wake.hook("zai") is None and wake.hook("openrouter") is None
    assert wake.after_read("kimi", copy.deepcopy(reading)) == reading
    assert spawns.calls == []


def test_due_reading_claims_once_and_starts_one_detached_worker(spawns):
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: wake.after_read("grok", stale_grok(), now=NOW), range(24)))
    assert len(spawns.calls) == 1
    argv, kwargs = spawns.calls[0]
    assert argv[:2] == [wake.sys.executable, str(wake.Path(wake.__file__).resolve())]
    assert argv[2:4] == ["--worker", "grok:main"] and argv[-2:] == ["--credential-id", "cred_active"]
    assert kwargs["start_new_session"] is True and kwargs["stdin"] == wake.subprocess.DEVNULL
    statuses = [reading["wake"]["status"] for reading in results]
    assert statuses.count("started") == 1 and set(statuses) <= {"started", "in_flight"}
    for reading in results:  # the last-good reading stays what it is: STALE, with when to retry
        assert reading["status"] == "stale" and reading["windows"][0]["percent_used"] == 57
        assert any(note.startswith("meter wake in flight (Grok OAuth token expired); retry about")
                   for note in reading["notes"])
    marker = next(wake.WAKE_DIR.glob("grok-*.wake.json"))
    claim = json.loads(marker.read_text())
    assert claim["status"] == "running" and claim["target"] == "grok:main" and claim["started_at"] == NOW
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    assert ACCESS not in marker.read_text() and REFRESH not in marker.read_text()


def test_dead_worker_claim_expires_and_a_later_reader_wakes_again(spawns):
    wake.after_read("grok", stale_grok(), now=NOW)
    ttl = grok.WAKE_TIMEOUT + 90
    assert wake.after_read("grok", stale_grok(), now=NOW + ttl - 1)["wake"]["status"] == "in_flight"
    assert wake.after_read("grok", stale_grok(), now=NOW + ttl + 1)["wake"]["status"] == "started"
    assert len(spawns.calls) == 2


def test_failed_start_holds_the_cooldown_and_the_reading_stays_stale(monkeypatch):
    failing = Spawns(error=OSError("no fork"))
    monkeypatch.setattr(wake, "_SPAWN", failing)
    first = wake.after_read("grok", stale_grok(), now=NOW)
    assert first["wake"]["status"] == "failed" and first["status"] == "stale"
    assert any("meter wake failed: could not start the background wake (OSError)" in n for n in first["notes"])
    cooled = wake.after_read("grok", stale_grok(), now=NOW + 60)
    assert cooled["wake"]["status"] == "cooldown" and len(failing.calls) == 1
    assert any(n.startswith("meter wake failed:") and "next try after" in n for n in cooled["notes"])
    later = wake.after_read("grok", stale_grok(), now=NOW + 901)
    assert later["wake"]["status"] == "failed" and len(failing.calls) == 2


def test_a_wake_that_worked_holds_briefly_then_the_meter_may_wake_again(fake_provider, spawns):
    outcome = wake.wake_now("fakewake", "main", now=NOW)
    assert outcome["status"] == "done" and fake_provider.runs == [
        {"provider": "fakewake", "label": "main", "credential_id": None}]
    assert wake.trigger("fakewake", {"due_reason": "fixture due"}, now=time.time()) is None  # inside DONE_HOLD
    assert spawns.calls == []
    later = wake.trigger("fakewake", {"due_reason": "fixture due"}, now=time.time() + wake.DONE_HOLD + 1)
    assert later["status"] == "started" and len(spawns.calls) == 1


def test_explicit_wake_ignores_a_failure_cooldown_and_records_its_outcome(fake_provider, monkeypatch):
    monkeypatch.setattr(wake, "_SPAWN", Spawns(error=OSError("no fork")))
    assert wake.trigger("fakewake", {"due_reason": "due"}, now=time.time())["status"] == "failed"
    fake_provider.state["ok"] = False
    refused = wake.wake_now("fakewake", "main")
    assert refused["status"] == "failed" and refused["detail"] == "fixture refused" and len(fake_provider.runs) == 1
    fake_provider.state["ok"] = True
    assert wake.wake_now("fakewake", "main")["status"] == "done" and len(fake_provider.runs) == 2
    marker = json.loads(next(wake.WAKE_DIR.glob("fakewake-*.wake.json")).read_text())
    assert marker["status"] == "done" and marker["detail"] == "fixture renewed" and marker["explicit"] is True


def test_explicit_wake_joins_a_wake_already_in_flight(fake_provider, monkeypatch, spawns):
    started = wake.trigger("fakewake", {"due_reason": "due"}, now=time.time())
    assert started["status"] == "started"
    owner = json.loads(next(wake.WAKE_DIR.glob("fakewake-*.wake.json")).read_text())["owner"]
    timer = threading.Timer(0.3, lambda: wake._finish("fakewake", "main", wake.hook("fakewake"), owner, True,
                                                      "the background wake renewed it", time.time()))
    timer.start()
    joined = wake.wake_now("fakewake", "main")
    timer.join()
    assert joined == {"status": "done", "detail": "the background wake renewed it", "what": "a fixture wake",
                      "joined": True}
    assert fake_provider.runs == []  # never a second wake beside the one in flight


def test_provider_scope_shares_one_claim_across_accounts(spawns):
    stale = {"provider": "ledger", "ok": False, "status": "stale", "notes": [],
             "account": {"label": "go", "identity": "ledger:go"}}
    first = wake.after_read("ledger", copy.deepcopy(stale), label="go", now=NOW)
    second = wake.after_read("ledger", {**copy.deepcopy(stale), "account": {"label": "ds", "identity": "ledger:ds"}},
                             label="ds", now=NOW)
    assert first["wake"]["status"] == "started" and second["wake"]["status"] == "in_flight"
    assert len(spawns.calls) == 1 and "--credential-id" not in spawns.calls[0][0]


def test_a_broken_hook_never_fails_or_changes_the_reading(monkeypatch, spawns):
    def broken(reading, now):
        raise RuntimeError(PRIVATE)
    monkeypatch.setitem(api.PROVIDERS["grok"]["wake"], "due", broken)
    reading = stale_grok()
    assert wake.after_read("grok", copy.deepcopy(reading), now=NOW) == reading
    assert spawns.calls == []


def test_spawn_detached_gets_its_own_systemd_unit_under_a_systemd_caller(monkeypatch):
    runs, popens = [], []
    monkeypatch.setattr(wake.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(wake.subprocess, "run", lambda command, **kw: runs.append((command, kw)))
    monkeypatch.setattr(wake.subprocess, "Popen", lambda argv, **kw: popens.append((argv, kw)))
    monkeypatch.setenv("INVOCATION_ID", "fixture-invocation")
    env = {"HOME": "/home/fixture", "OC_USAGE_RENEWAL_WORKER": "owner", "INVOCATION_ID": "x", "BAD": "a\nb"}
    wake.spawn_detached(["python3", "worker.py", "--worker", "grok:main"], env=env, cwd="/scripts",
                        start_new_session=True)
    command, kwargs = runs[0]
    assert command[:4] == ["systemd-run", "--user", "--collect", "--quiet"]
    assert command[4].startswith("--unit=oc-meter-wake-") and "--working-directory=/scripts" in command
    assert "--setenv=HOME=/home/fixture" in command and "--setenv=OC_USAGE_RENEWAL_WORKER=owner" in command
    assert not any(part.startswith(("--setenv=INVOCATION_ID", "--setenv=BAD")) for part in command)
    assert command[command.index("--"):] == ["--", "python3", "worker.py", "--worker", "grok:main"]
    assert kwargs["check"] is True and popens == []
    monkeypatch.delenv("INVOCATION_ID")
    wake.spawn_detached(["python3", "worker.py"], env=env, cwd="/scripts", start_new_session=True)
    assert popens == [(["python3", "worker.py"], {"env": env, "cwd": "/scripts", "start_new_session": True})]


def test_spawn_detached_exact_unit_name_and_xdg_runtime_dir_fallback(monkeypatch):
    """P3 E3.1: spawn_detached supports an exact unit_name and supplies XDG_RUNTIME_DIR when a system unit lacks it."""
    runs = []
    monkeypatch.setattr(wake.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(wake.subprocess, "run", lambda command, **kw: runs.append((command, kw)))
    monkeypatch.setenv("INVOCATION_ID", "system-unit-invocation")
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    wake.spawn_detached(["python3", "offer_wrapper.py"], env={"HOME": "/home/fixture"},
                        unit_prefix="oc-desk-offer-", unit_name="oc-desk-offer-tok-abc")
    command, kwargs = runs[0]
    assert command[:5] == ["systemd-run", "--user", "--collect", "--quiet", "--unit=oc-desk-offer-tok-abc"]
    assert kwargs["env"]["XDG_RUNTIME_DIR"] == f"/run/user/{wake.os.getuid()}"
    # When XDG_RUNTIME_DIR is already present, subprocess.run keeps inheriting it without an extra env override.
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/custom")
    wake.spawn_detached(["python3", "offer_wrapper.py"], env={"HOME": "/home/fixture"},
                        unit_prefix="oc-desk-offer-", unit_name="oc-desk-offer-tok-def")
    assert runs[1][0][4] == "--unit=oc-desk-offer-tok-def"
    assert "env" not in runs[1][1]


def test_claude_renewal_defaults_to_the_same_systemd_safe_start(tmp_path, monkeypatch, spawns):
    folder = tmp_path / "work"
    folder.mkdir()
    path = folder / ".credentials.json"
    path.write_text(json.dumps({"claudeAiOauth": {"accessToken": ACCESS, "refreshToken": REFRESH,
                                                  "expiresAt": (NOW + 100) * 1000}}))
    monkeypatch.setattr(oc_usage.oc_backend, "credentials_path", lambda selected: path)
    monkeypatch.setattr(oc_usage, "CLAUDE_CACHE_DIR", tmp_path / "cache")
    account = {"label": "work", "config_dir": str(folder), "epoch": 4, "identity": "w" * 64}
    result = oc_usage.trigger_claude_renewal(account, {"ok": False, "account": {"label": "work"}}, now=NOW)
    assert result["status"] == "started" and len(spawns.calls) == 1
    assert spawns.calls[0][0][2:] == ["--account", "work", "--refresh", "--json"]


# ------------------------------------------------------------------------------------------------ Grok's hook

@pytest.mark.parametrize(("reading", "reason"), [
    (stale_grok(), "Grok OAuth token expired"),
    (stale_grok(expires=NOW + 120, ok=True, status="ok", stale=False, error=None), "Grok OAuth token expires within 5 minutes"),
    (stale_grok(expires=NOW + 3600, status="auth_needed", error=f"{grok.REJECTED} (HTTP 401); x"), "Grok OAuth token rejected"),
    (stale_grok(expires=NOW + 3600, ok=True, status="ok", stale=False, error=None), None),
    (stale_grok(active=False), None),        # the metered key is active: a call would renew nothing
    (stale_grok(active=None), None),         # OpenCode unreadable: nothing to call through
    (stale_grok(status="rate_limited"), None),
    (stale_grok(expires=None, error="request failed (URLError)"), None),  # the endpoint is down: STALE, honestly
])
def test_grok_wake_is_due_only_when_a_call_through_opencode_can_renew_it(reading, reason):
    assert grok.wake_due(reading, NOW) == reason


def test_proactive_wake_marks_a_current_reading_without_a_note(spawns):
    reading = stale_grok(expires=NOW + 120, ok=True, status="ok", stale=False, error=None)
    woken = wake.after_read("grok", reading, now=NOW)
    assert woken["wake"]["status"] == "started" and woken["notes"] == [] and woken["status"] == "ok"


def test_grok_wake_run_makes_one_tiny_call_deletes_its_session_and_confirms_renewal():
    credentials = Credentials(expires=time.time() - 60)
    client = FakeOpenCode(on_wait=lambda: setattr(credentials, "expires", time.time() + 3 * 3600))
    result = grok.wake_run({"credential_id": None}, client=client, credential_get=credentials)
    assert result["ok"] is True and result["detail"].startswith("OpenCode renewed the subscription token")
    assert client.names() == ["create", "prompt", "wait", "delete"]
    create = client.calls[0][1]
    assert create["model"] == {"providerID": "xai", "id": "grok-4.7", "variant": "low"}
    assert create["title"] == grok.WAKE_TITLE
    assert client.calls[1][2] == grok.WAKE_PROMPT and client.calls[2][2] == grok.WAKE_TIMEOUT
    assert client.calls[3] == ("delete", "ses_wake")
    assert set(credentials.calls) == {"/api/integration", "/api/credential"}
    assert ACCESS not in json.dumps(result) and REFRESH not in json.dumps(result)


def test_grok_wake_run_on_a_current_token_says_so_rather_than_renewed():
    credentials = Credentials(expires=time.time() + 3 * 3600)
    client = FakeOpenCode()
    result = grok.wake_run({"credential_id": None}, client=client, credential_get=credentials)
    assert result["ok"] is True and result["detail"].startswith("the subscription token was already current")
    assert client.names() == ["create", "prompt", "wait", "delete"]


def test_grok_wake_run_reports_a_call_that_renewed_nothing_and_still_deletes():
    credentials = Credentials(expires=time.time() - 60)
    client = FakeOpenCode(messages=[{"type": "assistant",
                                     "error": {"message": f"xAI request failed (401): {PRIVATE}"}}])
    result = grok.wake_run({"credential_id": None}, client=client, credential_get=credentials)
    assert result == {"ok": False, "detail": "the wake call failed: xAI request failed (401)"}
    assert client.names()[-1] == "delete" and PRIVATE not in json.dumps(result)


def test_grok_wake_run_interrupts_and_deletes_a_call_that_never_finishes():
    credentials = Credentials(expires=time.time() - 60)
    client = FakeOpenCode(wait_error=TimeoutError())
    result = grok.wake_run({"credential_id": None}, client=client, credential_get=credentials)
    assert result == {"ok": False, "detail": "the wake call did not finish (TimeoutError)"}
    assert client.names() == ["create", "prompt", "wait", "interrupt", "delete"]


def test_grok_wake_run_never_calls_when_the_subscription_is_not_the_active_credential():
    credentials = Credentials(expires=time.time() - 60, connections=[connection("cred_api", "key"), connection()])
    client = FakeOpenCode()
    result = grok.wake_run({"credential_id": None}, client=client, credential_get=credentials)
    assert result["ok"] is False and "not the active xAI credential" in result["detail"] and client.calls == []


def test_grok_wake_run_reports_a_session_opencode_would_not_create():
    client = FakeOpenCode(create=(500, {"message": PRIVATE}))
    result = grok.wake_run({"credential_id": None}, client=client, credential_get=Credentials(time.time() - 60))
    assert result == {"ok": False, "detail": "OpenCode did not create the wake session (HTTP 500)"}
    assert client.names() == ["create"]


def test_grok_reader_paths_wake_only_on_ordinary_reads(tmp_path, spawns):
    def stale_read(force):
        return api.read_provider("grok", credential_get=Credentials(NOW - 60), now=NOW, cache_dir=tmp_path,
                                 fetch=lambda *a: pytest.fail("an expired token is never sent"), force=force)

    forced = stale_read(True)
    assert forced["status"] == "auth_needed" and "wake" not in forced and spawns.calls == []
    ordinary = stale_read(False)
    assert ordinary["wake"]["status"] == "started" and len(spawns.calls) == 1
    assert grok.REFRESH_NOTE in ordinary["error"]


def test_registry_read_wakes_on_auto_and_the_normalized_reading_carries_it(monkeypatch, spawns):
    import oc_subscriptions as subs
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(oc_usage.oc_usage_grok, "grok_usage", lambda **kw: stale_grok())
    item = subs.Account("grok", "main", "grok:main", True, None,
                        ({"kind": "opencode", "integration": "xai", "id": "cred_active"},), {}, "file")
    never = subs._read_new_raw("grok", item, subs.ReadOptions(renew="never"), subs.Context())
    assert "wake" not in never and spawns.calls == []
    normalized = subs._read_usage_account(item, subs.ReadOptions(), subs.Context())
    assert normalized["status"] == "stale" and normalized["wake"]["status"] == "started"
    assert set(normalized["wake"]) == {"status", "reason", "what", "retry_at", "error"}
    assert any(note.startswith("meter wake in flight") for note in normalized["notes"])
    assert normalized["capabilities"]["renew"] == "background"
    assert spawns.calls[0][0][2:] == ["--worker", "grok:main", "--owner", spawns.calls[0][0][5],
                                      "--credential-id", "cred_active"]


# ------------------------------------------------------------------------------------------------ the ledger's hook

def _database(path, built):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE builds (completed_at REAL)")
    if built is not None:
        db.execute("INSERT INTO builds VALUES (?)", (built,))
    db.commit()
    db.close()
    return path


def test_ledger_wake_is_due_only_when_stale():
    assert ledger.wake_due({"status": "stale"}, NOW) == "calls not loaded for 45 minutes"
    assert ledger.wake_due({"status": "unavailable"}, NOW) is None and ledger.wake_due({"status": "ok"}, NOW) is None


def test_ledger_wake_runs_the_timers_own_unit_and_confirms_a_fresh_build(tmp_path):
    path = _database(tmp_path / "usage.sqlite", NOW - 30)
    runs = []
    result = ledger.wake_run({}, run=lambda cmd, **kw: runs.append((cmd, kw)) or SimpleNamespace(returncode=0),
                             clock=lambda: NOW, path=path)
    assert result["ok"] is True and result["detail"].startswith("calls loaded (build at")
    assert runs[0][0] == ["systemctl", "--user", "start", ledger.BUILD_UNIT]
    assert runs[0][1]["timeout"] == ledger.WAKE_TIMEOUT


@pytest.mark.parametrize(("returncode", "built", "detail"), [
    (1, NOW - 30, f"{ledger.BUILD_UNIT} failed (exit 1); see oc.sh usage_db timers"),
    (0, NOW - 4000, "the call load ran but recorded no recent build"),
    (0, None, "the call load ran but recorded no recent build"),
])
def test_ledger_wake_failures_stay_honest(tmp_path, returncode, built, detail):
    path = _database(tmp_path / "usage.sqlite", built)
    result = ledger.wake_run({}, run=lambda cmd, **kw: SimpleNamespace(returncode=returncode),
                             clock=lambda: NOW, path=path)
    assert result == {"ok": False, "detail": detail}


def test_ledger_wake_without_systemd_is_a_failure_not_an_exception(tmp_path):
    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    result = ledger.wake_run({}, run=missing, path=tmp_path / "absent.sqlite")
    assert result == {"ok": False, "detail": f"could not run {ledger.BUILD_UNIT} (FileNotFoundError)"}


# ------------------------------------------------------------------------------------------------ the worker and the CLI

def test_worker_runs_its_claimed_wake_and_records_it(fake_provider, spawns):
    started = wake.trigger("fakewake", {"due_reason": "due"}, now=time.time())
    argv = spawns.calls[0][0]
    assert started["status"] == "started"
    assert wake.main(argv[2:]) == 0 and fake_provider.runs == [
        {"provider": "fakewake", "label": "main", "credential_id": None}]
    marker = json.loads(next(wake.WAKE_DIR.glob("fakewake-*.wake.json")).read_text())
    assert marker["status"] == "done" and marker["detail"] == "fixture renewed"


@pytest.fixture
def quiet_registry(monkeypatch, tmp_path):
    import oc_subscriptions as subs
    registry = subs.Registry([], "compat", str(tmp_path / "absent-subscriptions.json"), None, [])
    monkeypatch.setattr(subs, "_current_registry", lambda path=None, ctx=None: registry)
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(api, "STATE_DIR", tmp_path / "api")
    monkeypatch.setattr(oc_usage, "http_json", lambda *a, **kw: pytest.fail("unexpected live provider GET"))


def test_cli_wake_runs_the_declared_wake_then_a_forced_read(monkeypatch, capsys, quiet_registry):
    woken, reads = [], []
    monkeypatch.setattr(wake, "wake_now", lambda provider, label, credential_id=None: woken.append(
        (provider, label, credential_id)) or {"status": "done", "detail": "OpenCode renewed the subscription token"})

    def read(name, **kwargs):
        reads.append((name, kwargs))
        return stale_grok(ok=True, status="ok", stale=False, error=None, expires=NOW + 9000,
                          id="grok:main", source="fixture", observed_at=time.time(), age_seconds=0)

    import oc_subscriptions as subs
    monkeypatch.setattr(api, "read_provider", read)
    monkeypatch.setattr(subs, "_read_selected", lambda *a, **k: [read("grok", registry=True)])
    assert oc_usage.main(["--wake", "grok"]) == 0
    text = capsys.readouterr().out
    assert text.startswith("⏰ meter wake · grok: done — OpenCode renewed the subscription token\n")
    assert "grok:main" in text and "wk 57%" in text
    assert woken == [("grok", "main", None)] and reads[0] == ("grok", {"force": True})  # never a second wake
    assert oc_usage.main(["--wake", "grok", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["wake"] == {"target": "grok", "status": "done", "detail": "OpenCode renewed the subscription token"}
    assert payload["provider"] == "grok" and payload["grok"]["ok"] is True


def test_cli_wake_of_a_meter_without_one_is_a_plain_forced_read(monkeypatch, capsys, quiet_registry):
    monkeypatch.setattr(wake, "wake_now", lambda *a, **k: pytest.fail("kimi declares no wake"))
    monkeypatch.setattr(api, "read_provider", lambda name, **kw: {
        "provider": name, "id": f"{name}:main", "ok": False, "status": "unavailable", "error": "fixture down",
        "windows": [], "balances": [], "notes": [], "account": {"label": "main"}, "source": "fixture"})
    assert oc_usage.main(["--wake", "kimi", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["wake"]["status"] == "none" and "declares no meter wake" in payload["wake"]["detail"]


@pytest.mark.parametrize("argv", [["--wake", "bogus"], ["--wake", "grok:"], ["--wake", "grok", "--provider", "grok"],
                                  ["--wake", "grok", "--refresh-only"]])
def test_cli_wake_refuses_malformed_or_combined_forms(argv, capsys):
    with pytest.raises(SystemExit) as caught:
        oc_usage.main(argv)
    assert caught.value.code == 2


def test_read_provider_wake_false_and_subscriptions_renew_never_never_wake_or_double_call(tmp_path, monkeypatch, spawns):
    """T4: api.read_provider(wake=False) skips after_read; oc_subscriptions.read_all(renew='never') never wakes
    on grok or opendesign; renew='auto' calls after_read once (never twice), and force=True never wakes."""
    import oc_subscriptions as subs
    import oc_usage_opendesign as design

    # 1. api.read_provider(..., wake=False) skips after_read even when force=False.
    no_wake = api.read_provider("grok", credential_get=Credentials(NOW - 60), now=NOW, cache_dir=tmp_path,
                                fetch=lambda *a: pytest.fail("expired token is never sent"),
                                force=False, wake=False)
    assert no_wake["status"] == "auth_needed" and "wake" not in no_wake and spawns.calls == []

    # 2. Spy on oc_usage_wake.after_read across oc_subscriptions.read_all for grok and opendesign.
    after_calls: list[str] = []
    real_after = wake.after_read

    def spy_after(provider, reading, **kw):
        after_calls.append(provider)
        return real_after(provider, reading, **kw)

    monkeypatch.setattr(wake, "after_read", spy_after)
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])

    stale_od = {
        "schemaVersion": 1, "id": "opendesign:main", "provider": "opendesign",
        "account": {"label": "main", "identity": "od_id", "active": True, "binding": "vela", "plan": "Max", "origin": "file"},
        "ok": False, "status": "stale", "source": "fixture", "observed_at": NOW - 600, "age_seconds": 600,
        "stale": True, "error": "temporary 503", "retry_at": None, "windows": [], "balances": [],
        "banked_resets": None, "models": None, "capabilities": {}, "provider_data": {}, "notes": [],
    }
    monkeypatch.setitem(api.PROVIDERS["opendesign"], "read", lambda **kw: copy.deepcopy(stale_od))
    monkeypatch.setattr(oc_usage.oc_usage_grok, "grok_usage", lambda **kw: stale_grok())

    reg_path = tmp_path / "subscriptions.json"
    reg_path.write_text(json.dumps({
        "schemaVersion": 1,
        "accounts": [
            {"provider": "grok", "label": "main", "credentials": [{"kind": "opencode", "integration": "xai", "id": "cred_active"}]},
            {"provider": "opendesign", "label": "main", "credentials": [{"kind": "vela"}]},
        ],
    }))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(reg_path))

    # renew='never' must trigger ZERO after_read calls on both grok and opendesign (even though opendesign goes through api.read_provider).
    subs.read_all(provider="grok", renew="never")
    subs.read_all(provider="opendesign", renew="never")
    assert after_calls == [] and spawns.calls == []

    # force=True must trigger ZERO after_read calls even when renew='auto'.
    subs.read_all(provider="grok", force=True, renew="auto")
    subs.read_all(provider="opendesign", force=True, renew="auto")
    assert after_calls == [] and spawns.calls == []

    # renew='auto', force=False must call after_read ONCE per provider (never duplicated on opendesign!).
    subs.read_all(provider="opendesign", renew="auto")
    assert after_calls == ["opendesign"]
    assert len(spawns.calls) == 1

    after_calls.clear()
    subs.read_all(provider="grok", renew="auto")
    assert after_calls == ["grok"]
    assert len(spawns.calls) == 2

