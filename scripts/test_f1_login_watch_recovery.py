"""Locked F1 rev 4 proofs, cases 1-23, 25-28, 31-32 and 43.

Only temporary owner records, private stores and inert provider transports are used.
Case numbers refer to the locked specification's proof plan.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_headless import accounts, errors, host as host_mod
from engine.room import Room
from engine.state import StateRefused
import oc_login_watch
import oc_usage


NOW = 1_800_000_000.0
FUTURE = "2030-01-01T00:00:00Z"
PAST = "2020-01-01T00:00:00Z"
EMAIL = "f1@example.invalid"
SCOPE = "account-f1/org-f1"
IDENTITY = accounts.email_identity(EMAIL)
ABSENT = object()


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def auth(grant=FUTURE, email=EMAIL):
    return {
        "loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
        "subscriptionType": "max", "email": email, "loginExpiresAt": grant,
    }


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """The real credential file and memo machinery, with only the HTTP transport replaced."""
    folder = tmp_path / "login"
    folder.mkdir()
    path = folder / ".credentials.json"
    requests, reads, events = [], [], []
    active_locks = []
    original_read = Path.read_text
    original_lock = accounts._bound_read_memo_lock

    def read_text(p, *args, **kwargs):
        if p == path:
            reads.append(len(active_locks))
            events.append(("read", len(active_locks)))
        return original_read(p, *args, **kwargs)

    @contextlib.contextmanager
    def lock(p):
        assert not active_locks
        with original_lock(p):
            active_locks.append(p)
            events.append(("lock", p.name))
            try:
                yield
            finally:
                active_locks.pop()
                events.append(("unlock", p.name))

    def write(token="T1", expiry=(NOW + 3600) * 1000):
        oauth = {"accessToken": token}
        if expiry is not ABSENT:
            oauth["expiresAt"] = expiry
        path.write_text(json.dumps({"claudeAiOauth": oauth}), encoding="utf-8")

    def response(url, token):
        if url == accounts.CLAUDE_PROFILE_URL:
            return 200, {
                "account": {"uuid": "account-f1", "email": EMAIL},
                "organization": {"uuid": "org-f1"}, "witness": f"profile for {token}",
            }
        return 200, {"seven_day": {"utilization": 12}, "witness": f"usage for {token}"}

    state = {"respond": response}

    def fetch(url, headers):
        token = headers["Authorization"].removeprefix("Bearer ")
        requests.append((url, token))
        events.append(("request", token, len(active_locks)))
        return state["respond"](url, token)

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(accounts.time, "time", lambda: NOW)
    monkeypatch.setattr(accounts, "_http_get_json", fetch)
    monkeypatch.setattr(accounts, "_REAL_HTTP_GET_JSON", fetch)
    monkeypatch.setattr(accounts, "_bound_read_memo_lock", lock)
    write()
    return SimpleNamespace(
        folder=str(folder), path=path, write=write, requests=requests, reads=reads,
        events=events, locks=active_locks, fetch=fetch, state=state, response=response,
        memo_dir=tmp_path / ".local/state/opencode-companion/claude-usage-memo",
    )


def read(lab, kind="bound", *, grant=FUTURE, memo=False):
    reader = accounts.read_bound_usage_and_profile if kind == "bound" else accounts.read_provider_profile
    # The red run uses the base reader's signature. The build adds the required grant keyword here.
    return reader(lab.folder, **({} if memo else {"fetch": lab.fetch}))


@pytest.mark.parametrize("grant", [FUTURE, PAST, None])
def test_rev4_c01_current_access_outranks_grant_clock(lab, grant):
    answer = read(lab, grant=grant)
    assert answer["ok"] is True
    assert answer["access"] == "current"
    assert answer["access_expires_at"] == iso(NOW + 3600)
    assert [t for _, t in lab.requests] == ["T1", "T1"]


@pytest.mark.parametrize("grant, expected", [(FUTURE, "lapsed"), (PAST, "grant_expired"), (None, "lapsed")])
@pytest.mark.parametrize("kind", ["bound", "profile"])
def test_rev4_c02_lapsed_access_sends_nothing_and_never_opens_memo(lab, grant, expected, kind):
    lab.write(expiry=NOW * 1_000)
    # expiresAt is milliseconds; equality is already lapsed.
    answer = read(lab, kind, grant=grant, memo=True)
    assert lab.requests == []
    assert not lab.memo_dir.exists()
    assert answer["access"] == expected
    assert answer["auth_refused"] is False and answer["ok"] is False
    error = answer.get("error") or answer["profile_error"]
    assert error.startswith("access_lapsed:" if expected == "lapsed" else "login_grant_expired:")


@pytest.mark.parametrize("expiry", [ABSENT, "1800000000000", True])
@pytest.mark.parametrize("status", [200, 401])
def test_rev4_c03_unknown_expiry_preserves_provider_authority(lab, expiry, status):
    lab.write(expiry=expiry)
    lab.state["respond"] = lambda url, token: (status, None) if status == 401 else lab.response(url, token)
    answer = read(lab, "profile")
    assert len(lab.requests) == 1
    assert answer["auth_refused"] is (status == 401)
    assert answer["access"] == "not_known" and answer["access_expires_at"] is None


@pytest.mark.parametrize("record", [None, "{bad JSON", '{"claudeAiOauth": {}}'])
def test_rev4_c04_unreadable_record_keeps_credential_error(lab, record):
    if record is None:
        lab.path.unlink()
    else:
        lab.path.write_text(record)
    answer = read(lab)
    assert lab.requests == []
    assert answer["profile_error"].startswith("credential_unreadable:")
    assert answer["usage_error"] == answer["profile_error"]
    assert answer["access"] == "not_known"
    assert not lab.memo_dir.exists()


def test_rev4_c05_grant_keyword_is_required(lab):
    for reader in (accounts.read_provider_profile, accounts.read_bound_usage_and_profile):
        with pytest.raises(TypeError, match="login_expires_at"):
            reader(lab.folder)
    with pytest.raises(TypeError, match="login_expires_at"):
        accounts.read_stored_access(lab.folder)
    with pytest.raises(TypeError):
        accounts.read_provider_profile(lab.folder, login_expires_at=FUTURE, token="T1")


def test_rev4_c06_profile_refusal_same_bytes_has_one_reread(lab):
    lab.state["respond"] = lambda *_: (401, None)
    answer = read(lab, "profile")
    assert answer["auth_refused"] is True
    assert len(lab.requests) == 1 and lab.reads == [0, 0]
    assert answer["access"] == "current"


def test_rev4_c07_profile_rotation_retries_once(lab):
    def respond(url, token):
        if token == "T1":
            lab.write("T2", (NOW + 7200) * 1000)
            return 401, None
        return lab.response(url, token)
    lab.state["respond"] = respond
    answer = read(lab, "profile")
    assert answer["ok"] is True
    assert [t for _, t in lab.requests] == ["T1", "T2"]
    assert lab.reads == [0, 0]
    assert answer["access_expires_at"] == iso(NOW + 7200)


def test_rev4_c08_profile_reread_now_lapsed_stops(lab):
    def respond(*_):
        lab.write(expiry=(NOW - 1) * 1000)
        return 401, None
    lab.state["respond"] = respond
    answer = read(lab, "profile")
    assert answer["access"] == "lapsed" and answer["auth_refused"] is False
    assert len(lab.requests) == 1 and len(lab.reads) == 2


@pytest.mark.parametrize("refused_endpoint", ["profile", "usage"])
def test_rev4_c09_c10_bound_rotation_replaces_the_entire_pair(lab, refused_endpoint):
    def respond(url, token):
        if token == "T1" and url.endswith("/" + refused_endpoint):
            lab.write("T2", (NOW + 7200) * 1000)
            return 401, None
        return lab.response(url, token)
    lab.state["respond"] = respond
    answer = read(lab)
    assert answer["ok"] is True
    assert lab.requests == [
        (accounts.CLAUDE_PROFILE_URL, "T1"), (accounts.CLAUDE_USAGE_URL, "T1"),
        (accounts.CLAUDE_PROFILE_URL, "T2"), (accounts.CLAUDE_USAGE_URL, "T2"),
    ]
    assert answer["profile"]["witness"] == "profile for T2"
    assert answer["usage"]["witness"] == "usage for T2"
    assert answer["access_expires_at"] == iso(NOW + 7200)


def test_rev4_c11_rotation_between_endpoints_keeps_honoured_pair(lab):
    def respond(url, token):
        if url == accounts.CLAUDE_PROFILE_URL:
            lab.write("T2", (NOW + 7200) * 1000)
        return lab.response(url, token)
    lab.state["respond"] = respond
    answer = read(lab)
    assert answer["profile"]["witness"] == "profile for T1"
    assert answer["usage"]["witness"] == "usage for T1"
    assert len(lab.requests) == 2 and lab.reads == [0]
    assert answer["access_expires_at"] == iso(NOW + 3600)


def test_rev4_c12_bound_same_bytes_returns_refusal_without_second_pair(lab):
    lab.state["respond"] = lambda *_: (401, None)
    answer = read(lab)
    assert answer["auth_refused"] is True
    assert len(lab.requests) == 2 and lab.reads == [0, 0]


def test_rev4_c13_second_refusal_is_returned_without_third_attempt(lab):
    def respond(url, token):
        lab.write("T2" if token == "T1" else "T3", (NOW + 7200) * 1000)
        return 401, None
    lab.state["respond"] = respond
    answer = read(lab)
    assert answer["auth_refused"] is True
    assert [t for _, t in lab.requests] == ["T1", "T1", "T2", "T2"]
    assert lab.reads == [0, 0]


def test_rev4_c14_memo_lock_is_released_before_owner_reread(lab):
    def respond(url, token):
        if token == "T1":
            lab.write("T2", (NOW + 7200) * 1000)
            return 401, None
        return lab.response(url, token)
    lab.state["respond"] = respond
    answer = read(lab, memo=True)
    assert answer["ok"] is True
    assert lab.reads == [0, 0]
    assert all(e[2] == 1 for e in lab.events if e[0] == "request")
    assert lab.locks == []
    assert len(list(lab.memo_dir.glob("*.json"))) == 2


@pytest.mark.parametrize("rotated", [False, True])
def test_rev4_c15_old_memo_refusal_rereads_once(lab, monkeypatch, rotated):
    path = accounts._bound_read_memo_path("T1")
    with accounts._bound_read_memo_lock(path):
        accounts._bound_read_memo_put(path, {"ok": False, "auth_refused": True}, NOW)
    original = accounts._bound_read_memo_get
    def get(p, now):
        answer = original(p, now)
        if rotated:
            lab.write("T2", (NOW + 7200) * 1000)
        return answer
    monkeypatch.setattr(accounts, "_bound_read_memo_get", get)
    lab.events.clear()
    answer = read(lab, memo=True)
    assert lab.reads == [0, 0]
    assert len(lab.requests) == (2 if rotated else 0)
    assert answer["access"] == "current"
    if rotated:
        assert answer["ok"] is True
        assert accounts._bound_read_memo_path("T2").exists()
    else:
        assert answer["auth_refused"] is True


def test_rev4_c16_memo_key_is_exactly_the_token_sent(lab, monkeypatch):
    original = accounts._bound_read_memo_path
    def memo_path(token):
        lab.write("T2", (NOW + 7200) * 1000)
        return original(token)
    monkeypatch.setattr(accounts, "_bound_read_memo_path", memo_path)
    answer = read(lab, memo=True)
    saved = json.loads(original("T1").read_text())["result"]
    assert lab.requests == [(accounts.CLAUDE_PROFILE_URL, "T1"), (accounts.CLAUDE_USAGE_URL, "T1")]
    assert saved["profile"]["witness"] == "profile for T1"
    assert answer["access_expires_at"] == iso(NOW + 3600)
    assert lab.reads == [0]


def test_rev4_c17_old_memo_never_poisoned_lapse(lab):
    path = accounts._bound_read_memo_path("T1")
    with accounts._bound_read_memo_lock(path):
        accounts._bound_read_memo_put(path, {"ok": False, "auth_refused": True}, NOW)
    before = path.read_bytes()
    lab.write(expiry=(NOW - 1) * 1000)
    lab.events.clear()
    answer = read(lab, memo=True)
    assert answer["access"] == "lapsed" and lab.requests == []
    assert path.read_bytes() == before
    assert not any(e[0] == "lock" for e in lab.events)


def test_rev4_c18_old_memo_hit_is_stamped_at_return(lab):
    path = accounts._bound_read_memo_path("T1")
    with accounts._bound_read_memo_lock(path):
        accounts._bound_read_memo_put(path, {"ok": True, "auth_refused": False}, NOW)
    answer = read(lab, memo=True)
    assert answer["access"] == "current"
    assert answer["access_expires_at"] == iso(NOW + 3600)
    assert lab.requests == [] and lab.reads == [0]


def test_rev4_c43_profile_real_transport_has_no_memo_or_lock(lab):
    def respond(url, token):
        if token == "T1":
            lab.write("T2", (NOW + 7200) * 1000)
            return 401, None
        return lab.response(url, token)
    lab.state["respond"] = respond
    answer = read(lab, "profile", memo=True)
    assert answer["ok"] is True
    assert [t for _, t in lab.requests] == ["T1", "T2"]
    assert lab.reads == [0, 0] and not lab.memo_dir.exists()
    assert not any(e[0] == "lock" for e in lab.events)


def selection_fixture(tmp_path, lab):
    from test_engine_login_f1 import _make_store
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({
        "emails": {"idle": EMAIL}, "scopes": {"idle": SCOPE},
        "folders": {"idle": lab.folder}, "directories": [lab.folder],
    }))
    return _make_store(tmp_path), reg


@pytest.mark.parametrize("grant, why", [(FUTURE, "parent login access lapsed"), (PAST, "parent login access grant_expired")])
def test_rev4_c25_fork_affinity_names_access_state(tmp_path, lab, grant, why):
    from test_engine_login_f1 import _write_cfg
    from test_oc_login_watch import _select
    store, _ = selection_fixture(tmp_path, lab)
    lab.write(expiry=(NOW - 1) * 1000)
    selected = Path(lab.folder).parent / "selected"
    selected.mkdir()
    selected_email = "selected@example.invalid"
    selected_id = accounts.email_identity(selected_email)
    cfg = _write_cfg(tmp_path)
    _select(store, label="selected", config_dir=str(selected), ident=selected_id, scope=SCOPE)
    def read_bound(d, **kwargs):
        if d == lab.folder:
            return accounts.read_bound_usage_and_profile(d, fetch=lab.fetch, **kwargs)
        return {"ok": True, "profile_ok": True, "scope": SCOPE,
                "usage": {"seven_day": {"utilization": 10}}, "access": "current"}
    try:
        pre, account, reason = accounts.prepare_claude_preflight(
            store, mode="fork", role="worker", canonical_model="anthropic/claude-opus-5-5",
            base_session={"login": IDENTITY, "login_dir": lab.folder, "login_scope": SCOPE,
                          "model": "anthropic/claude-opus-5-5"},
            auth_reader=lambda d: auth(grant if d == lab.folder else FUTURE, EMAIL if d == lab.folder else selected_email),
            bound_usage_reader=read_bound, config_path=cfg,
        )
        assert reason == f"parent login not kept: {why}"
        assert account["config_dir"] == str(selected) and pre["login"] == selected_id
        assert lab.requests == []
    finally:
        store.close()


@pytest.mark.parametrize("grant, code", [(FUTURE, "access_lapsed"), (PAST, "login_grant_expired")])
def test_rev4_c31_acceptance_remains_strict_precondition(tmp_path, lab, monkeypatch, capsys, grant, code):
    import claude_account_acceptance as acceptance
    store, reg = selection_fixture(tmp_path, lab)
    lab.write(expiry=(NOW - 1) * 1000)
    original = accounts.resolve_account
    def resolve(label, **kwargs):
        assert not kwargs.get("accept_lapsed")
        return original(label, registry_file=reg, auth_reader=lambda d: auth(grant),
                        profile_reader=lambda d, **kw: accounts.read_provider_profile(d, fetch=lab.fetch, **kw), **kwargs)
    monkeypatch.setattr(accounts, "resolve_account", resolve)
    try:
        receipt, failure = acceptance.run_live("idle")
        assert receipt is None and code in failure
        assert acceptance.main(["--live", "--label", "idle"]) == 2
        assert "PASS" not in capsys.readouterr().out and lab.requests == []
    finally:
        store.close()


def test_rev4_c32_lapsed_selection_still_meets_real_x4(tmp_path, lab):
    from engine import identity
    store, reg = selection_fixture(tmp_path, lab)
    lab.write(expiry=(NOW - 1) * 1000)
    kwargs = dict(
        registry_file=reg, auth_reader=lambda d: auth(),
        profile_reader=lambda d, **kw: accounts.read_provider_profile(d, fetch=lab.fetch, **kw),
        accept_lapsed=True,
    )
    try:
        target = accounts.resolve_account("idle", **kwargs)
        accounts.commit_selection(target, 0, store=store, **kwargs)
        selection = Room(store).login_selection()["data"]
        x4 = dict(identity.load_extension_fillers().hooks_for("X4"))["F1"]
        with pytest.raises(StateRefused) as exc:
            x4(phase="initialize", expected_identity=selection["identity"], expected_scope=selection["scope"],
               reply={"account": {"email": EMAIL}, "stored_login_organization_uuid": "another-org"})
        assert exc.value.code == "initialize_org_mismatch"
    finally:
        store.close()


@pytest.mark.parametrize("opt_in", [False, True])
@pytest.mark.parametrize("state", ["current", "lapsed", "grant_expired"])
def test_rev4_c26_c27_selection_strict_or_enrolled_opt_in(tmp_path, lab, opt_in, state):
    store, reg = selection_fixture(tmp_path, lab)
    grant = PAST if state == "grant_expired" else FUTURE
    lab.write(expiry=(NOW + (3600 if state == "current" else -1)) * 1000)
    reader = lambda d, **kw: accounts.read_provider_profile(d, fetch=lab.fetch, **kw)
    target = {"label": "idle", "config_dir": lab.folder, "identity": IDENTITY, "scope": SCOPE}
    kwargs = {"registry_file": reg, "auth_reader": lambda d: auth(grant), "profile_reader": reader}
    if opt_in:
        kwargs["accept_lapsed"] = True
    code = "login_grant_expired" if state == "grant_expired" else "access_lapsed"
    admitted = state == "current" or (state == "lapsed" and opt_in)
    try:
        if admitted:
            resolved = accounts.resolve_account("idle", **kwargs)
            assert resolved["scope"] == SCOPE and resolved["access"] == state
            committed = accounts.commit_selection(resolved, 0, store=store, **kwargs)
            assert committed["outcome"] == "committed" and committed["access"] == state
            assert Room(store).login_selection()["data"]["scope"] == SCOPE
        else:
            with pytest.raises(ValueError) as exc:
                accounts.resolve_account("idle", **kwargs)
            assert errors.error_code(exc.value) == code
            with pytest.raises(StateRefused) as exc:
                accounts.commit_selection(target, 0, store=store, **kwargs)
            assert exc.value.code == code
        if state != "current":
            assert lab.requests == []
    finally:
        store.close()


def test_rev4_c27_lapsed_selection_requires_enrollment_scope(tmp_path, lab):
    store, reg = selection_fixture(tmp_path, lab)
    raw = json.loads(reg.read_text())
    raw["scopes"] = {}
    reg.write_text(json.dumps(raw))
    lab.write(expiry=(NOW - 1) * 1000)
    try:
        with pytest.raises(ValueError) as exc:
            accounts.resolve_account(
                "idle", accept_lapsed=True, registry_file=reg, auth_reader=lambda d: auth(),
                profile_reader=lambda d, **kw: accounts.read_provider_profile(d, fetch=lab.fetch, **kw),
            )
        assert errors.error_code(exc.value) == "access_lapsed" and lab.requests == []
    finally:
        store.close()


@pytest.mark.parametrize("grant", [FUTURE, PAST])
def test_rev4_c28_host_use_account_carries_access(tmp_path, lab, monkeypatch, grant):
    from engine import identity
    store, reg = selection_fixture(tmp_path, lab)
    lab.write(expiry=(NOW - 1) * 1000)
    monkeypatch.setattr(identity, "attested_peer_unit", lambda *a, **kw: ("job", "oc-login-watch"))
    host = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=store)
    kwargs = {
        "label": "idle", "peer_sock": object(), "registry_file": reg,
        "auth_reader": lambda d: auth(grant),
        "profile_reader": lambda d, **kw: accounts.read_provider_profile(d, fetch=lab.fetch, **kw),
    }
    try:
        if grant == FUTURE:
            answer = host.use_account(**kwargs)
            assert answer["access"] == "lapsed" and answer["selection"]["scope"] == SCOPE
        else:
            with pytest.raises(host_mod.SendBusy) as exc:
                host.use_account(**kwargs)
            assert exc.value.code == "login_grant_expired"
        assert lab.requests == []
    finally:
        host.close_stores()
        store.close()


@pytest.mark.parametrize("grant, state, status", [(FUTURE, "lapsed", "not_known"), (PAST, "grant_expired", "auth_needed")])
def test_rev4_c22_usage_reports_owner_state_without_requests(lab, monkeypatch, grant, state, status):
    lab.write(expiry=(NOW - 1) * 1000)
    monkeypatch.setattr(accounts, "auth_status", lambda *a, **kw: auth(grant))
    reading = oc_usage.claude_usage(
        {"label": "idle", "config_dir": lab.folder, "identity": IDENTITY, "scope": SCOPE},
        fetch=lab.fetch,
    )
    assert reading["status"] == status
    assert reading["access"] == state and reading["needs_login"] is (state == "grant_expired")
    assert reading["ok"] is False and lab.requests == []


@pytest.mark.parametrize("grant, state, status", [(FUTURE, "lapsed", "ready"), (PAST, "grant_expired", "expired")])
def test_rev4_c19_watch_maps_typed_owner_state(lab, grant, state, status):
    lab.write(expiry=(NOW - 1) * 1000)
    row = oc_login_watch._evaluate_entry(
        {"label": "idle", "config_dir": lab.folder, "identity": IDENTITY, "scope": SCOPE},
        seven_day_limit=.97, auth_reader=lambda d: auth(grant),
        bound_reader=lambda d, **kw: accounts.read_bound_usage_and_profile(d, fetch=lab.fetch, **kw),
    )
    assert row["status"] == status and row["access"] == state
    assert row["auth_refused"] is False and lab.requests == []
    assert row["login_expires_at"] == grant
    assert row["metrics"] is None
    if state == "lapsed":
        assert row["exhausted"] is None and row["subscription_room"] is None


def peer(label, access="lapsed", *, room=None):
    return {
        "label": label, "access": access, "status": "ready" if access != "grant_expired" else "expired",
        "subscription_room": room, "seven_day_utilization": .2 if room else None,
        "metrics": {"seven_day_utilization": .2, "max_window_utilization": .2, "extra_usage_room": False}
        if room else None, "detail": "Unrelated prose with no state information.",
    }


def test_rev4_c20_c21_peer_ranking_reads_typed_field_not_prose():
    a, b, c, e = peer("A"), peer("B", "current", room=True), peer("C"), peer("E", "grant_expired")
    pick = lambda rows: oc_login_watch._pick_recovery_peer("failed", rows, seven_day_limit=.97)
    assert pick([a, b])["label"] == "B"
    assert pick([a, c])["label"] == "A"
    assert pick([a, {"label": "D", "status": "expired", "metrics": None}])["label"] == "A"
    assert pick([e]) is None
    a["detail"] = "grant_expired: misleading text"
    assert pick([a])["label"] == "A"
    del a["access"]
    assert pick([a]) is None
