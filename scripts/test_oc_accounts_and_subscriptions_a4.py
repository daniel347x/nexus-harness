"""Real-boundary contract tests for Unit 6 A4 (all L156 A4 red test IDs + R11/R16/R18/H2 + L157 checks)."""
from __future__ import annotations

import hashlib
import json
import multiprocessing
from pathlib import Path
import re
import threading
import urllib.error

import pytest

import chatgpt_accounts as cg
import oc_chatgpt_accounts as oc_cg
import oc_provider_check as prov
import oc_subscriptions as subs
import usage_db_prices as prices
from engine.neon_gate import schema as neon_gate_schema
from engine.proxy import schema as proxy_schema
from engine.proxy.store import ProxyStore
from engine.room import Room
from engine.store import Store

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _write_subs(tmp_path: Path, accounts: list[dict], name: str = "subscriptions.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": accounts}), encoding="utf-8")
    return path


def _write_cg(tmp_path: Path) -> Path:
    path = tmp_path / "chatgpt-accounts.json"
    path.write_text(json.dumps({
        "personal": {"codex_home": str(tmp_path / "codex-p"), "opencode_credential_id": "cred_p"},
        "work": {"codex_home": str(tmp_path / "codex-w"), "opencode_credential_id": "cred_w"},
    }), encoding="utf-8")
    return path


def _public_openai(ids: list[str]) -> list[dict]:
    return [{"id": "openai", "connections": [{"type": "credential", "id": cid, "label": cid, "method": "oauth"} for cid in ids]}]


# ------------------------------------------------------------------ L156 Red Test IDs (17)


def test_subscription_reads_never_write_and_no_declare_neon(tmp_path):
    assert not hasattr(subs, "declare_neon")
    assert not hasattr(subs, "neon_declaration")
    path = _write_subs(tmp_path, [
        {"provider": "neon", "label": "home", "credentials": [{"kind": "local", "id": "a@example.com"}]},
    ])
    before_bytes = path.read_bytes()
    before_files = sorted(p.name for p in tmp_path.iterdir())
    store = Store.memory()
    neon_gate_schema.ensure(store)
    try:
        ctx = subs.Context(room=Room.over(store), neon_login_path=tmp_path / "absent-login.json")
        subs.load(path)
        subs.accounts(path=path)
        subs.status(path=path, ctx=ctx)
        assert path.read_bytes() == before_bytes
        assert sorted(p.name for p in tmp_path.iterdir()) == before_files
        with pytest.raises(subs.RegistryError):
            subs.switch_account("neon:home", mode="record", path=path, ctx=ctx)
    finally:
        store.close()


def test_chatgpt_missing_registry_raises_no_legacy_default(tmp_path):
    missing = tmp_path / "missing-chatgpt-accounts.json"
    with pytest.raises(cg.RegistryError) as exc:
        cg.load_registry(missing)
    assert exc.value.code == "missing_registry"
    with pytest.raises(cg.RegistryError):
        cg.list_accounts(missing, get=lambda *a, **k: _public_openai(["cred_p"]))


def test_chatgpt_login_evidence_no_age_threshold_classification(tmp_path):
    reg = _write_cg(tmp_path)
    store = Store.memory()
    proxy_schema.ensure(store)
    ProxyStore.record_forwarded(
        store,
        exchange_id="ep:1:1",
        session_id="ses_1",
        route="openai",
        requested_model="openai/gpt-6.2-sol",
        wire_account_id="cred_w",
        wire_account_kind="opencode_credential_id",
        forwarded_at=1700000000.0,
    )
    ProxyStore.complete_exchange(
        store,
        exchange_id="ep:1:1",
        http_status=200,
        stream_outcome="normal_end",
        response_model="gpt-6.2-sol",
        ended_at=1700000001.0,
    )
    try:
        # Even 10 days (> 86,400s) later, zero age-threshold classification is applied
        ev = cg.login_evidence(reg, get=lambda *a, **k: _public_openai(["cred_w"]), store=store, now=1700000001.0 + 864000.0)
        by_label = {r["label"]: r for r in ev["accounts"]}
        assert by_label["work"]["status"] == "ok"
        assert by_label["work"]["last_completed"]["http_status"] == 200
        dumped = json.dumps(ev)
        assert "stale" not in dumped
        assert "recent_success" not in dumped
        assert "unverified" not in dumped
        assert "age_seconds" not in dumped
    finally:
        store.close()


def test_chatgpt_use_preflight_conflict_and_no_auto_retry_or_rollback(tmp_path):
    reg = cg.load_registry(_write_cg(tmp_path))
    posts: list[str] = []

    # Preflight conflict -> ZERO POST
    conflict = oc_cg.use_account(
        reg["work"],
        expected_active_id="cred_other",
        get=lambda *a, **k: _public_openai(["cred_p"]),
        post=lambda route: posts.append(route),
    )
    assert conflict["ok"] is False and conflict["phase"] == "conflict"
    assert conflict["attempted"] is False and conflict["restored"] is False and posts == []

    # Lost reply -> not_known, ZERO auto-retry, ZERO rollback
    def drop(route: str):
        posts.append(route)
        raise ConnectionResetError("reply lost")

    lost = oc_cg.use_account(
        reg["work"],
        expected_active_id="cred_p",
        get=lambda *a, **k: _public_openai(["cred_p"]),
        post=drop,
    )
    assert lost["ok"] is False and lost["phase"] == "not_known"
    assert lost["attempted"] is True and lost["restored"] is False and len(posts) == 1

    # Explicit HTTP refusal -> failed, ZERO auto-retry, ZERO rollback
    posts.clear()

    def refuse(route: str):
        posts.append(route)
        raise urllib.error.HTTPError(route, 409, "Conflict", {}, None)

    failed = oc_cg.use_account(
        reg["work"],
        expected_active_id="cred_p",
        get=lambda *a, **k: _public_openai(["cred_p"]),
        post=refuse,
    )
    assert failed["ok"] is False and failed["phase"] == "failed" and failed["restored"] is False
    assert failed["nativeProblem"] == "HTTP 409" and len(posts) == 1


def test_chatgpt_login_evidence_reads_no_chatgpt_login_observations(tmp_path):
    src = (REPO / "scripts/chatgpt_accounts.py").read_text(encoding="utf-8")
    assert "chatgpt_login_observations" not in src
    assert "usage_db_login" not in src
    reg = _write_cg(tmp_path)
    store = Store.memory()
    proxy_schema.ensure(store)
    try:
        ev = cg.login_evidence(reg, get=lambda *a, **k: _public_openai(["cred_w"]), store=store)
        assert ev["evidence_kind"] == "sent_and_answered"
        assert ev["inference_usability"] == "not_known"
    finally:
        store.close()


def test_oc_subscriptions_current_registry_no_compat_fallback_and_no_swallows(tmp_path):
    bad = tmp_path / "subscriptions.json"
    bad.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(subs.RegistryError):
        subs._current_registry(bad)
    with pytest.raises(subs.RegistryError):
        subs.accounts(path=bad)
    with pytest.raises(subs.RegistryError):
        subs.status(path=bad)

    # Active OpenCode failure propagates instead of being swallowed
    acct = subs.Account("kimi", "main", "kimi:main", True, None,
                        ({"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_1"},), {}, "file")
    ctx = subs.Context()
    ctx._integrations_read = True
    ctx._integrations_error = OSError("opencode down")
    with pytest.raises(OSError):
        subs._read_usage_account(acct, ctx, raw={"ok": True})


def test_provider_check_list_cost_exact_match_only():
    catalog_models = {"deepseek-v4.1-flash": {"cost": {"input": 0.15, "output": 0.6, "cache_read": 0.003}}}
    assert prov._list_cost("opencode-go", "deepseek-v4.1-flash", {}, catalog_models, {}) is not None
    assert prov._list_cost("opencode-go", "deepseek-v4.1-flash-20261215", {}, catalog_models, {}) is None


def test_provider_check_reads_catalog_once_no_snapshot_or_legacy(tmp_path):
    calls: list[str] = []

    def fetcher(url: str):
        calls.append(url)
        return {
            "opencode-go": {
                "npm": "@ai-sdk/openai-compatible",
                "api": "https://opencode.ai/zen/go/v1",
                "models": {"deepseek-v4.1-flash": {"cost": {"input": 0.15, "output": 0.6, "cache_read": 0.003}}},
            }
        }

    cat, err = prov._catalog(fetcher=fetcher)
    assert err is None and calls == [prices.CATALOG_URL] and "opencode-go" in cat
    # No snapshot files created under HOME/XDG_CACHE_HOME/tmp_path
    assert not any(tmp_path.rglob("models*.json"))

    # Direct --catalog FILE read works with zero network call
    file_path = tmp_path / "cat.json"
    file_path.write_text(json.dumps({"x": {"npm": "p", "api": "https://x.invalid", "models": {}}}), encoding="utf-8")
    cat2, err2 = prov._catalog(file_path, fetcher=lambda u: (_ for _ in ()).throw(AssertionError("should not fetch")))
    assert err2 is None and "x" in cat2


def test_provider_check_no_fast_suffix_strip():
    catalog_models = {"gpt-6.2-sol": {"cost": {"input": 1.0, "output": 2.0, "cache_read": 0.1}}}
    assert prov._list_cost("openai", "gpt-6.2-sol-fast", {}, catalog_models, {}) is None
    assert "removesuffix" not in (REPO / "scripts/oc_provider_check.py").read_text(encoding="utf-8")


def test_subscriptions_no_compat_discovery_or_synthetic_accounts(tmp_path):
    missing = tmp_path / "absent.json"
    reg = subs.load(missing)
    assert reg.source == "no_registry"
    assert reg.accounts == []
    assert subs.accounts(path=missing) == []
    for deleted in ("_discover_claude", "_discover_chatgpt", "_discover_opencode", "_discover_neon", "_merge"):
        assert not hasattr(subs, deleted)


def test_billing_account_exact_credential_only(tmp_path):
    subs_path = _write_subs(tmp_path, [
        {"provider": "kimi", "label": "k1", "credentials": [
            {"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_k1"}]},
        {"provider": "zai", "label": "z-follow", "credentials": [
            {"kind": "opencode", "integration": "zai-coding-plan", "id": None}]},
        {"provider": "ledger", "label": "l-cmd", "credentials": [{"kind": "ledger"}],
         "settings": {"providers": ["commandcode"]}},
    ])
    cg_path = _write_cg(tmp_path)
    assert subs.billing_account("kimi-code-plan-global", "cred_k1", path=subs_path) == "kimi:k1"
    assert subs.billing_account("kimi-code-plan-global", "cred_k2", path=subs_path) is None
    assert subs.billing_account("zai-coding-plan", "cred_z1", path=subs_path) is None
    assert subs.billing_account("commandcode", "cred_c1", path=subs_path) is None
    assert subs.billing_account("openai", "cred_w", chatgpt_path=cg_path) == "chatgpt:work"
    assert subs.billing_account("openai", "cred_other", chatgpt_path=cg_path) is None


def test_no_read_time_renewal_or_refresh_only():
    assert not hasattr(subs, "ReadOptions")
    assert not hasattr(subs, "renew")
    assert not hasattr(subs, "RENEW_VALUES")
    with pytest.raises(SystemExit) as exc:
        subs.main(["snapshot", "--refresh-only"])
    assert exc.value.code == 2


def test_enroll_writes_once_atomically_and_refuses_changed_file(tmp_path):
    reg_path = tmp_path / "cfg" / "subscriptions.json"
    res = subs.enroll(
        {"provider": "kimi", "label": "main", "credentials": [
            {"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_k1"}]},
        path=reg_path,
    )
    assert res["ok"] is True and res["created"] is True
    assert [p.name for p in reg_path.parent.iterdir()] == ["subscriptions.json"]

    def external_change(where: Path) -> None:
        where.write_text(json.dumps({"schemaVersion": 1, "accounts": []}), encoding="utf-8")

    with pytest.raises(subs.RegistryError) as exc:
        subs.enroll(
            {"provider": "zai", "label": "main", "credentials": [
                {"kind": "opencode", "integration": "zai-coding-plan", "id": "cred_z1"}]},
            path=reg_path,
            _before_recheck_hook=external_change,
        )
    assert "registry_changed" in str(exc.value)
    assert [p.name for p in reg_path.parent.iterdir()] == ["subscriptions.json"]


def test_enroll_refuses_registry_changed(tmp_path):
    reg_path = _write_subs(tmp_path, [
        {"provider": "neon", "label": "first", "credentials": [{"kind": "local", "id": "one@example.com"}]},
    ])

    def tamper(where: Path) -> None:
        raw = json.loads(where.read_text(encoding="utf-8"))
        raw["accounts"].append({"provider": "neon", "label": "hand", "credentials": [{"kind": "local", "id": "hand@example.com"}]})
        where.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(subs.RegistryError) as exc:
        subs.enroll(
            {"provider": "neon", "label": "second", "credentials": [{"kind": "local", "id": "two@example.com"}]},
            path=reg_path,
            _before_recheck_hook=tamper,
        )
    assert "registry_changed" in str(exc.value)
    assert [a.id for a in subs.accounts(path=reg_path)] == ["neon:first", "neon:hand"]


def _proc_enroll(reg_path_str: str, label: str, ident: str) -> None:
    subs.enroll(
        {"provider": "neon", "label": label, "credentials": [{"kind": "local", "id": ident}]},
        path=reg_path_str,
    )


def test_enroll_directory_lock_orders_writers_across_replace(tmp_path):
    """Three real concurrent processes contending on the registry directory inode across os.replace lose zero entries."""
    reg_path = tmp_path / "dirlock" / "subscriptions.json"
    ctx = multiprocessing.get_context("fork")
    procs = [
        ctx.Process(target=_proc_enroll, args=(str(reg_path), f"w{i}", f"w{i}@example.com"))
        for i in range(3)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=30)
        assert p.exitcode == 0

    ids = {a.id for a in subs.accounts(path=reg_path)}
    assert ids == {"neon:w0", "neon:w1", "neon:w2"}
    assert [p.name for p in reg_path.parent.iterdir()] == ["subscriptions.json"]


def test_enroll_creates_absent_registry_once(tmp_path):
    reg_path = tmp_path / "brand-new" / "subscriptions.json"
    assert not reg_path.exists()
    res = subs.enroll(
        {"provider": "neon", "label": "alpha", "credentials": [{"kind": "local", "id": "alpha@example.com"}]},
        path=reg_path,
    )
    assert res["ok"] is True and res["created"] is True
    assert [a.id for a in subs.accounts(path=reg_path)] == ["neon:alpha"]


def test_active_credential_read_live_never_assumed(tmp_path):
    """POST /activate succeeds, but live GET /api/integration readback shows a different credential -> never assumed switched."""
    reg = cg.load_registry(_write_cg(tmp_path))
    get_answers = iter([_public_openai(["cred_p"]), _public_openai(["cred_other"])])
    posts: list[str] = []

    res = oc_cg.use_account(
        reg["work"],
        expected_active_id="cred_p",
        get=lambda *a, **k: next(get_answers),
        post=lambda route: posts.append(route),
    )
    assert posts == ["/api/credential/cred_w/activate"]
    assert res["ok"] is False and res["phase"] == "failed"
    assert res["active_after"]["credential_id"] == "cred_other"
    assert res["restored"] is False


# ------------------------------------------------------------------ R11 / H2 / R18 / Schema / L157 Proofs


def test_r11_proxy_exchanges_round_trip_and_unknown_coverage(tmp_path):
    reg = _write_cg(tmp_path)
    store = Store.memory()
    try:
        # Table absent -> explicit unknown_coverage
        ev_missing = cg.login_evidence(reg, get=lambda *a, **k: _public_openai(["cred_w"]), store=store)
        assert ev_missing["exchange_store"]["status"] == "not_known"
        assert "unknown_coverage" in (ev_missing["exchange_store"]["reason"] or "")

        # Ensure table and record completed + failed attempts
        proxy_schema.ensure(store)
        ProxyStore.record_forwarded(
            store, exchange_id="e:1:1", session_id="s1", route="openai",
            requested_model="openai/gpt-6.2-sol", wire_account_id="cred_w",
            wire_account_kind="opencode_credential_id", forwarded_at=1700000100.0,
        )
        ProxyStore.complete_exchange(
            store, exchange_id="e:1:1", http_status=200, stream_outcome="normal_end",
            response_model="gpt-6.2-sol", ended_at=1700000105.0,
        )
        ProxyStore.record_forwarded(
            store, exchange_id="e:2:1", session_id="s1", route="openai",
            requested_model="openai/gpt-6.2-sol", wire_account_id="cred_w",
            wire_account_kind="opencode_credential_id", forwarded_at=1700000200.0,
        )
        ProxyStore.fail_exchange(
            store, exchange_id="e:2:1", error_type="TimeoutError", ended_at=1700000202.0,
        )

        ev = cg.login_evidence(reg, get=lambda *a, **k: _public_openai(["cred_w"]), store=store)
        work = next(r for r in ev["accounts"] if r["label"] == "work")
        assert work["status"] == "ok"
        assert work["last_completed"]["exchange_id"] == "e:1:1"
        assert work["last_completed"]["http_status"] == 200
        assert work["last_failed"]["exchange_id"] == "e:2:1"
        assert work["last_failed"]["error_type"] == "TimeoutError"
    finally:
        store.close()


def test_h2_neon_gate_read_only_status_and_switch_proof(tmp_path):
    subs_path = _write_subs(tmp_path, [
        {"provider": "neon", "label": "home", "credentials": [{"kind": "local", "id": "dan@example.com"}]},
    ])
    login_file = tmp_path / "login.json"
    login_file.write_text(json.dumps({"id_token_email": "dan@example.com"}), encoding="utf-8")
    store = Store.memory()
    neon_gate_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'closed', '2026-12-15T12:00:00Z', 'cc-mgr', 2)"
        )
    try:
        ctx = subs.Context(room=Room.over(store), neon_login_path=login_file)
        eng = subs._engine_answers(ctx)
        assert eng["neon"]["gate"]["status"] == "ok"
        assert eng["neon"]["gate"]["data"]["state"] == "closed"
        assert eng["neon"]["gate"]["data"]["version"] == 2
        assert eng["neon"]["login"]["identity"] == hashlib.sha256(b"dan@example.com").hexdigest()[:16]

        sw = subs.switch_account("neon:home", path=subs_path, ctx=ctx)
        assert sw["phase"] == "manager_action" and sw["command"] == "agy acp --login"
        assert sw["proof"]["neon_gate"]["data"]["state"] == "closed"
    finally:
        store.close()


def test_r18_three_step_switch_confirms_no_verification_turn(tmp_path):
    reg = cg.load_registry(_write_cg(tmp_path))
    state = {"active": "cred_p"}
    trace: list[tuple[str, str]] = []

    def get(route: str):
        trace.append(("GET", route))
        return _public_openai([state["active"], "cred_w" if state["active"] == "cred_p" else "cred_p"])

    def post(route: str):
        trace.append(("POST", route))
        state["active"] = "cred_w"

    res = oc_cg.use_account(reg["work"], expected_active_id="cred_p", model="openai/gpt-6.2-sol", get=get, post=post)
    assert res["ok"] is True
    assert res["phase"] == "switched"
    assert res["verification"] == "switched_not_verified"
    assert trace == [
        ("GET", "/api/integration"),
        ("POST", "/api/credential/cred_w/activate"),
        ("GET", "/api/integration"),
    ]
    # Zero session creation or prompt endpoints ever touched
    assert all("/session" not in route and "/prompt" not in route for _, route in trace)


def test_subscriptions_example_validates_against_rebuilt_schema():
    schema = json.loads((REPO / "config/subscriptions.schema.json").read_text(encoding="utf-8"))
    example = json.loads((REPO / "config/subscriptions.example.json").read_text(encoding="utf-8"))
    try:
        import jsonschema
        jsonschema.validate(example, schema)
    except ImportError:
        pass
    loaded = subs.load(REPO / "config/subscriptions.example.json")
    assert loaded.source == "file" and len(loaded.accounts) == len(example["accounts"])


def test_unit6_l157_forbidden_patterns_absent_across_a4_files():
    assert not (REPO / "scripts/chatgpt_readiness.py").exists()
    assert not (REPO / "scripts/test_chatgpt_readiness.py").exists()
    pattern = re.compile(
        r"oc_usage_wake|OC_USAGE_DB|OC_SUBSCRIPTIONS|OC_CHATGPT_ACCOUNTS|declare_neon|"
        r"neon_declaration|cached_quota|attach_pace|OC_USAGE_PACE|_compact_pace|first_use|"
        r"recent_success|chatgpt_login_observations|refresh_native_quota|load_catalog|"
        r"removesuffix|_discover_chatgpt|_discover_opencode|_discover_neon|ReadOptions|"
        r"refresh-only|chatgpt_readiness|switch_lock|selected_at|record_kind|activity-YYYY-MM"
    )
    a4_files = [
        REPO / "scripts/oc_subscriptions.py",
        REPO / "scripts/chatgpt_accounts.py",
        REPO / "scripts/oc_chatgpt_accounts.py",
        REPO / "scripts/oc_provider_check.py",
        REPO / "config/subscriptions.schema.json",
        REPO / "config/subscriptions.example.json",
    ]
    hits = []
    for path in a4_files:
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                hits.append(f"{path.name}:{lineno}: {line.strip()}")
    assert hits == [], f"Forbidden L157 patterns found: {hits}"
