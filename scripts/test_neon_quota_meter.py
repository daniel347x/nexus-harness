"""P2 H2.6 (rev 2.5 + A1/A2): per-account Neon quota meter, typed validation_required, signed-out projection,
switch touch points, and R3-1 negative control on the production path.

Offline: uses test doubles for antigravity.login_account and the host verb antigravity quota_read;
never runs agy, never starts a Neon session, and never reads or mutates a real login.
"""
from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from claude_headless import antigravity, errors as host_errors  # noqa: E402
import oc_agy  # noqa: E402
import oc_posture as posture  # noqa: E402
import oc_seat_posture as seat_posture  # noqa: E402
import oc_subscriptions as subs  # noqa: E402
import oc_usage_neon as neon  # noqa: E402
import usage_db_quota as quota  # noqa: E402
import usage_db_store  # noqa: E402

REAL_NATIVE_COMMAND = neon._native_command  # captured before conftest's per-test offline patch
REAL_LOGIN_ACCOUNT = antigravity.login_account  # captured before isolated_registry's autouse patch
NOW = 1_800_000_000.0
EMAIL_A = "alice@example.invalid"
EMAIL_B = "bob@example.invalid"
ID_A = neon.identity_hash(EMAIL_A)
ID_B = neon.identity_hash(EMAIL_B)
ACCT_A = {"identity": ID_A, "label": "neon:personal"}
ACCT_B = {"identity": ID_B, "label": "neon:second"}
ACCT_UNKNOWN = {"identity": None, "label": "neon:unknown"}
VERIFY_URL = "https://accounts.google.com/v3/signin/verify?token=fixture-only-url"


def quota_payload(fraction: float = 0.7, *, now: float = NOW,
                  reset_5h: float | None = None, reset_weekly: float | None = None,
                  include_gemini: bool = True, include_5h: bool = True, include_weekly: bool = True,
                  extra_secret: bool = True) -> dict:
    buckets = []
    if include_5h:
        buckets.append({
            "window": "5h",
            "remaining_fraction": fraction,
            "reset_time": (now + 3600) if reset_5h is None else reset_5h,
        })
    if include_weekly:
        buckets.append({
            "window": "weekly",
            "remaining_fraction": fraction,
            "reset_time": (now + 6 * 86400) if reset_weekly is None else reset_weekly,
        })
    groups = [{"name": "Claude and GPT models", "buckets": []}]
    if include_gemini:
        groups.insert(0, {"name": "Gemini Models", "buckets": buckets})
    data = {"plan_tier": "Ultra", "groups": groups}
    if extra_secret:
        data["email"] = EMAIL_A
        data["access_token"] = "SECRET-TOKEN-MUST-NOT-LEAK"
    return {"status": "success", "command": {"data": data}}


def error_info_payload(*, url: str | None = VERIFY_URL, reason: str = "VALIDATION_REQUIRED",
                       domain: str = "cloudcode-pa.googleapis.com") -> dict:
    meta = {}
    if url is not None:
        meta["validation_url"] = url
        meta["validation_url_link_text"] = "Verify your account"
    return {
        "error": {
            "code": 403,
            "message": "Verify your account to continue.",
            "status": "PERMISSION_DENIED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": reason,
                    "domain": domain,
                    "metadata": meta,
                }
            ],
        }
    }


def coded_host_error(code: str, message: str = "", extra: dict | None = None) -> oc_agy.SeatError:
    return oc_agy.SeatError(
        message or code,
        error=host_errors.error_object(code, message or code, extra),
    )


@pytest.fixture(autouse=True)
def isolated_registry(tmp_path, monkeypatch):
    from dataclasses import replace
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "subscriptions.json"))
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    for name in ("claude", "chatgpt"):
        monkeypatch.setitem(subs.ADAPTERS, name, replace(subs.ADAPTERS[name], discover=lambda ctx: []))
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(ACCT_UNKNOWN), raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def isolated_allocator_authority(tmp_path, monkeypatch):
    """closed_families reads a Room over an isolated allocator store (its two tables; no policy and no look), never the
    live engine store or a Workflowy closure record. The Neon validation closure itself stays real."""
    from engine.alloc import Allocator
    from engine.room import Room

    store = Allocator.memory().store
    path = store.backup(tmp_path / "allocator.db")
    open_room = Room.open
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: open_room(path)))
    yield
    store.close()


class GateHostDouble:
    """In-process host double implementing H2.4-acct's spawn_lock, durable gate/epoch,
    one-use open token, drain, and antigravity quota_read verb.
    """

    def __init__(self, *, state_cache: Path, login_box: dict, payload_fn=None,
                 enforce_gate_in_spawn_section: bool = True):
        self.health = {"antigravity_interface": True, "antigravity_operations": ["quota_read", "neon_gate", "drain"]}
        self.spawn_lock = threading.Lock()
        self.gate = {"state": "open", "epoch": 1, "account": None}
        self.pending_open: dict | None = None
        self.spawns = 0
        self.state_cache = state_cache
        self.login_box = login_box
        self.payload_fn = payload_fn or (lambda: quota_payload())
        self.enforce_gate_in_spawn_section = enforce_gate_in_spawn_section
        self.before_spawn_lock_hook = None

    def drain(self, *, now: float = NOW) -> dict:
        with self.spawn_lock:
            self.gate["state"] = "closed"
            self.gate["epoch"] += 1
            self.pending_open = None
            gate_snapshot = dict(self.gate)
        saved = neon.save_for_drain(
            now=now,
            cache_dir=self.state_cache,
            login_account=lambda: dict(self.login_box["current"]),
        )
        return {"gate": gate_snapshot, "quota_saved": saved}

    def mint_open_token(self) -> dict:
        with self.spawn_lock:
            assert self.gate["state"] == "closed"
            token = {"open": f"open-{self.gate['epoch']}", "epoch": self.gate["epoch"]}
            self.pending_open = {"token": token, "used": False}
            return dict(token)

    def open_gate(self, expected_account: dict, *, now: float = NOW, quiet: bool = True) -> dict:
        if not quiet:
            raise coded_host_error("not_quiet", "agy process still running")
        token = self.mint_open_token()
        first = neon.first_read_for_open(
            expected_account=expected_account,
            token=token,
            now=now,
            cache_dir=self.state_cache,
            login_account=lambda: dict(self.login_box["current"]),
            host=self,
        )
        if not first["ok"]:
            with self.spawn_lock:
                self.pending_open = None
            raise coded_host_error(
                first["code"] or "quota_unread",
                first.get("reason") or "first read failed",
                {k: v for k, v in first.items() if k in ("validation_url", "error_info")},
            )
        with self.spawn_lock:
            if self.gate["state"] != "closed" or self.gate["epoch"] != token["epoch"]:
                self.pending_open = None
                raise coded_host_error("neon_gate_closed", "gate changed during open")
            if self.login_box["current"].get("identity") != expected_account["identity"]:
                self.pending_open = None
                raise coded_host_error("account_not_expected", "login changed during open")
            self.gate["state"] = "open"
            self.gate["epoch"] += 1
            self.gate["account"] = dict(expected_account)
            self.pending_open = None
            return {"gate": dict(self.gate), "first_read": first}

    def call(self, method: str, **params):
        assert method == "antigravity"
        operation = params.pop("operation")
        if operation != "quota_read":
            raise coded_host_error("unknown_method", f"unexpected operation {operation}")
        token = params.get("token")
        if self.before_spawn_lock_hook is not None:
            self.before_spawn_lock_hook()
        with self.spawn_lock:
            if self.enforce_gate_in_spawn_section and self.gate["state"] != "open":
                admitted = (
                    token is not None
                    and self.pending_open is not None
                    and not self.pending_open["used"]
                    and self.pending_open["token"] == token
                    and token.get("epoch") == self.gate["epoch"]
                )
                if not admitted:
                    raise coded_host_error("neon_gate_closed", "Neon start gate is closed")
                self.pending_open["used"] = True
            self.spawns += 1
        return self.payload_fn()


# ----------------------------------------------------------------------------- d1: attribution by identity

def test_matching_login_before_and_after_is_native_verified_without_leaking_email_or_token(tmp_path):
    calls = []
    def login():
        calls.append(1)
        return dict(ACCT_A)

    state = neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=quota_payload, login_account=login)
    assert len(calls) == 2  # strictly once before and once after
    assert state["last_read_status"] == "ok"
    assert state["last_observed_account"] == ID_A
    assert set(state["accounts"]) == {ID_A}
    saved = state["accounts"][ID_A]
    assert saved["attribution"] == {"kind": "native_verified", "identity": ID_A, "label": "personal"}
    assert saved["observed_at"] == NOW
    raw_text = (tmp_path / neon.NATIVE_STATE.name).read_text()
    assert EMAIL_A not in raw_text
    assert "SECRET-TOKEN-MUST-NOT-LEAK" not in raw_text
    assert "access_token" not in raw_text


def test_changed_login_across_read_discards_reading_and_retains_prior(tmp_path):
    neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=quota_payload, login_account=lambda: dict(ACCT_A))
    seq = iter([dict(ACCT_A), dict(ACCT_B)])
    after = neon.refresh_native_quota(
        now=NOW + 3600,
        cache_dir=tmp_path,
        run=lambda: quota_payload(0.2, now=NOW + 3600),
        login_account=lambda: next(seq),
    )
    assert after["last_read_status"] == "discarded"
    assert set(after["accounts"]) == {ID_A}
    assert after["accounts"][ID_A]["observed_at"] == NOW
    assert after["accounts"][ID_A]["windows"][0]["remaining"] == pytest.approx(70)


@pytest.mark.parametrize("pair", [
    (ACCT_UNKNOWN, ACCT_UNKNOWN),
    (ACCT_A, ACCT_UNKNOWN),
    (ACCT_UNKNOWN, ACCT_A),
])
def test_unknown_login_before_or_after_discards_reading(tmp_path, pair):
    seq = iter([dict(pair[0]), dict(pair[1])])
    state = neon.refresh_native_quota(
        now=NOW,
        cache_dir=tmp_path,
        run=quota_payload,
        login_account=lambda: next(seq),
    )
    assert state["last_read_status"] == "discarded"
    assert state["accounts"] == {}


# ----------------------------------------------------------------------------- d2: typed validation_required + A1

def test_error_info_in_log_fixture_and_host_verb_closes_neon_and_keeps_url_local(tmp_path, monkeypatch):
    # 1. Decode directly from a per-invocation private log fixture.
    private_log = (
        "2026-12-07T08:56:00Z INFO agy usage starting\n"
        + json.dumps(error_info_payload(url=VERIFY_URL))
        + "\n2026-12-07T08:56:01Z ERROR exit 1\n"
    )
    decoded = neon.decode_error_info(private_log, invocation_owned=True)
    assert decoded is not None
    assert decoded["reason"] == "VALIDATION_REQUIRED"
    assert decoded["validation_url"] == VERIFY_URL

    # 2. Wire through production _native_command -> host verb quota_read coded error -> refresh_native_quota.
    subs.enroll_neon("neon:personal", EMAIL_A)
    subs.enroll_neon("neon:second", EMAIL_B)
    login_box = {"current": dict(ACCT_B)}
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(login_box["current"]), raising=False)

    def raise_validation_required():
        raise coded_host_error(
            "validation_required",
            "Google requires verification",
            {"error_info": error_info_payload(url=VERIFY_URL)},
        )

    host = GateHostDouble(state_cache=tmp_path, login_box=login_box, payload_fn=raise_validation_required)
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(neon, "_native_command", REAL_NATIVE_COMMAND)

    state = neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, host=host)
    assert state["last_read_status"] == "validation_required"
    assert host.spawns == 1
    vr = state["accounts"][ID_B]["validation_required"]
    assert vr["state"] == "validation_required"
    assert vr["reason"] == "VALIDATION_REQUIRED"
    assert vr["since"] == NOW
    assert vr["validation_url"] == VERIFY_URL

    # 3. oc_seat_posture.closed_families closes Neon automatically while signed in as account B.
    closure = seat_posture.closed_families("[ap:TEST01]")
    assert "neon" in closure.families
    assert closure.where["neon"] == ["neon_validation"]
    # A1 boundary: validation_url must NOT appear in Closure (which a log line could quote).
    assert VERIFY_URL not in json.dumps(closure.where)

    # 4. oc.sh usage (render_neon) and oc_posture show validation_required + second-verification step + validation_url.
    readings = subs.read_all("neon", renew="never")
    second_reading = next(r for r in readings if r["id"] == "neon:second")
    assert second_reading["status"] == "auth_needed"
    assert second_reading["ok"] is False
    assert second_reading["account"]["active"] is True
    assert second_reading["provider_data"]["validation_required"] is True
    assert second_reading["provider_data"]["validation_url"] == VERIFY_URL

    usage_text = "\n".join(neon.render_neon(second_reading))
    assert "validation_required" in usage_text
    assert VERIFY_URL in usage_text
    assert "second verification" in usage_text

    db = usage_db_store.connect(tmp_path / "posture.sqlite3")
    quota.ensure_schema(db)
    monkeypatch.setattr(posture, "subscription_readings", lambda *a, **kw: readings)
    report = posture.build_posture(db, now=NOW + 10, replay=False, queue=None, queue_source="fixture",
                                   queue_error=None, view={}, view_error=None, cards={})
    neon_fam = next(f for f in report["families"] if f["family"] == "neon")
    assert neon_fam["validation_required"] is True
    assert neon_fam["validation_url"] == VERIFY_URL
    assert neon_fam["band"] is None
    posture_text = posture.render(report)
    assert "validation_required" in posture_text
    assert VERIFY_URL in posture_text

    # 5. A1 boundary: validation_url never enters subscriptions.json or usage_db_quota SQLite rows.
    assert VERIFY_URL not in (tmp_path / "subscriptions.json").read_text()
    quota.import_reading(db, second_reading, source="test", sampled_at=NOW + 10)
    assert VERIFY_URL not in "\n".join(db.iterdump())
    db.close()

    # 6. Switching to account A lifts Neon closure immediately (even while account B still has validation_required).
    login_box["current"] = dict(ACCT_A)
    lifted = seat_posture.closed_families("[ap:TEST01]")
    assert "neon" not in lifted.families

    # 7. Switching back to account B re-closes Neon; next successful attributed read clears validation_required.
    login_box["current"] = dict(ACCT_B)
    assert "neon" in seat_posture.closed_families("[ap:TEST01]").families
    host.payload_fn = lambda: quota_payload(0.85, now=NOW + 3600)
    cleared = neon.refresh_native_quota(now=NOW + 3600, cache_dir=tmp_path, host=host)
    assert cleared["last_read_status"] == "ok"
    assert "validation_required" not in cleared["accounts"][ID_B]
    assert "neon" not in seat_posture.closed_families("[ap:TEST01]").families


def test_prose_message_without_error_info_gives_nothing_and_does_not_close_neon(tmp_path, monkeypatch):
    prose_log = (
        "Eligibility check failed: Your current account is not eligible for Antigravity. "
        f"VALIDATION_REQUIRED Verify your account at {VERIFY_URL}"
    )
    assert neon.decode_error_info(prose_log, invocation_owned=True) is None

    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(ACCT_B), raising=False)
    state = neon.refresh_native_quota(
        now=NOW,
        cache_dir=tmp_path,
        run=lambda: (_ for _ in ()).throw(RuntimeError(prose_log)),
        login_account=lambda: dict(ACCT_B),
    )
    assert state["last_read_status"] == "failed"
    assert ID_B not in state["accounts"]
    assert "neon" not in seat_posture.closed_families("[ap:TEST01]").families


def test_error_info_from_another_invocation_or_shared_log_gives_failed(tmp_path, monkeypatch):
    valid_obj = error_info_payload(url=VERIFY_URL)
    # Shared log or invocation_owned=False -> rejected
    assert neon.decode_error_info(json.dumps(valid_obj), invocation_owned=False) is None
    assert neon.decode_error_info({**valid_obj, "shared_log": True}, invocation_owned=True) is None
    # Mismatched pid or invocation_id -> rejected
    stamped = json.dumps({"pid": 1111, "invocation_id": "old-inv", **valid_obj})
    assert neon.decode_error_info(stamped, invocation_owned=True, expected_pid=2222) is None
    assert neon.decode_error_info(stamped, invocation_owned=True, expected_invocation_id="new-inv") is None
    # Matching pid and invocation_id -> accepted
    assert neon.decode_error_info(stamped, invocation_owned=True, expected_pid=1111,
                                  expected_invocation_id="old-inv") is not None

    # Through refresh_native_quota when host flags invocation_owned=False -> failed, not validation_required.
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(ACCT_B), raising=False)
    def run_unowned():
        raise coded_host_error(
            "validation_required",
            "from shared log",
            {"error_info": valid_obj, "invocation_owned": False},
        )
    state = neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=run_unowned,
                                      login_account=lambda: dict(ACCT_B))
    assert state["last_read_status"] == "failed"
    assert ID_B not in state["accounts"]
    assert "neon" not in seat_posture.closed_families("[ap:TEST01]").families


# ----------------------------------------------------------------------------- d3: signed-out projection

def test_signed_out_account_projects_full_after_reset_only_after_reset_and_never_shows_reading(tmp_path, monkeypatch):
    subs.enroll_neon("neon:personal", EMAIL_A)
    subs.enroll_neon("neon:second", EMAIL_B)
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)

    # Record verified reading for account A: 5h resets at NOW+1800, weekly resets at NOW+86400.
    neon.refresh_native_quota(
        now=NOW,
        cache_dir=tmp_path,
        run=lambda: quota_payload(0.6, now=NOW, reset_5h=NOW + 1800, reset_weekly=NOW + 86400),
        login_account=lambda: dict(ACCT_A),
    )

    # Switch signed-in login to account B.
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(ACCT_B), raising=False)

    # Before both resets (NOW + 600): signed out, NO live reading, NOT projected full after reset yet.
    before_reset = neon.neon_usage(account="personal", identity=EMAIL_A, now=NOW + 600, cache_dir=tmp_path)
    assert before_reset["ok"] is False
    assert before_reset["stale"] is True
    assert before_reset["provider_data"]["signed_in"] is False
    assert before_reset["provider_data"]["projected"] is False
    assert before_reset["provider_data"]["projected_windows"] == []
    assert all(w["used"] is None and w["remaining"] is None and w["percent_used"] is None
               for w in before_reset["windows"])
    assert before_reset["windows"][0]["resets_at"] == NOW + 1800
    assert before_reset["windows"][1]["resets_at"] == NOW + 86400
    before_text = "\n".join(neon.render_neon(before_reset))
    assert "full after reset" not in before_text
    assert "signed out" in before_text
    assert "60%" not in before_text and "40%" not in before_text

    # After 5h reset (NOW + 2000), before weekly reset: 5h projects full after reset, weekly does not; still no reading.
    after_5h = neon.neon_usage(account="personal", identity=EMAIL_A, now=NOW + 2000, cache_dir=tmp_path)
    assert after_5h["ok"] is False
    assert after_5h["stale"] is True
    assert after_5h["provider_data"]["signed_in"] is False
    assert after_5h["provider_data"]["projected"] is True
    assert after_5h["provider_data"]["projected_windows"] == ["5h"]
    assert all(w["used"] is None and w["remaining"] is None and w["percent_used"] is None
               for w in after_5h["windows"])
    after_text = "\n".join(neon.render_neon(after_5h))
    assert "5h: projected full after reset (not a reading)" in after_text
    assert "weekly: signed out · no live reading" in after_text

    # Posture excludes signed-out account from live capacity and renders the projection clearly.
    db = usage_db_store.connect(tmp_path / "signed_out.sqlite3")
    quota.ensure_schema(db)
    monkeypatch.setattr(posture, "subscription_readings", lambda *a, **kw: [after_5h])
    report = posture.build_posture(db, now=NOW + 2000, replay=False, queue=None, queue_source="fixture",
                                   queue_error=None, view={}, view_error=None, cards={})
    neon_fam = next(f for f in report["families"] if f["family"] == "neon")
    assert all(w["stale"] and w["line"] is None for w in neon_fam["windows"])
    rendered = posture.render(report)
    assert "projected full after reset (5h; not a reading)" in rendered
    # usage_db_quota never inserts a signed-out projection as a quota reading.
    assert quota._rows_from_reading(after_5h, "test", sampled_at=NOW + 2000) == []
    db.close()


# ----------------------------------------------------------------------------- d4: drain save, open first read, A2

def test_drain_saves_outgoing_and_open_requires_fresh_complete_read_never_cached(tmp_path, monkeypatch):
    subs.enroll_neon("neon:personal", EMAIL_A)
    subs.enroll_neon("neon:second", EMAIL_B)
    login_box = {"current": dict(ACCT_A)}
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(login_box["current"]), raising=False)

    host = GateHostDouble(state_cache=tmp_path, login_box=login_box,
                          payload_fn=lambda: quota_payload(0.75, now=NOW))
    # Restore real _native_command for production call path.
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(neon, "_native_command", REAL_NATIVE_COMMAND)

    # 1. Account A gets a verified reading; drain closes gate and saves Account A's last reading.
    neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, host=host)
    drain_res = host.drain(now=NOW + 30)
    assert drain_res["gate"]["state"] == "closed"
    assert drain_res["quota_saved"]["saved"] is True
    assert drain_res["quota_saved"]["identity"] == ID_A
    assert drain_res["quota_saved"]["resets_at"] == {"5h": NOW + 3600, "weekly": NOW + 6 * 86400}
    saved_state = neon.native_state(tmp_path)
    assert saved_state["accounts"][ID_A]["saved_at_drain"] == NOW + 30

    # 2. Switch to Account B: 403 VALIDATION_REQUIRED refuses open and carries validation_url.
    login_box["current"] = dict(ACCT_B)
    host.payload_fn = lambda: (_ for _ in ()).throw(
        coded_host_error("validation_required", "verify", {"error_info": error_info_payload(url=VERIFY_URL)})
    )
    with pytest.raises(oc_agy.SeatError) as exc_info:
        host.open_gate(ACCT_B, now=NOW + 60)
    assert exc_info.value.code == "validation_required"
    assert exc_info.value.extra.get("validation_url") == VERIFY_URL
    assert host.gate["state"] == "closed"
    assert neon.native_state(tmp_path)["accounts"][ID_B]["validation_required"]["validation_url"] == VERIFY_URL

    # 3. Account B succeeds on fresh open read -> opens gate and clears validation_required.
    host.payload_fn = lambda: quota_payload(0.9, now=NOW + 120)
    opened = host.open_gate(ACCT_B, now=NOW + 120)
    assert opened["gate"]["state"] == "open"
    assert opened["first_read"]["ok"] is True
    assert "validation_required" not in neon.native_state(tmp_path)["accounts"][ID_B]

    # 4. Cached success NEVER opens the gate: drain again within the same hour, fail the fresh read -> refused quota_unread!
    host.drain(now=NOW + 150)
    assert neon.native_state(tmp_path)["next_read_at"] > NOW + 180  # still inside hourly cache window
    host.payload_fn = lambda: (_ for _ in ()).throw(RuntimeError("upstream timeout"))
    with pytest.raises(oc_agy.SeatError) as cached_exc:
        host.open_gate(ACCT_B, now=NOW + 180)
    assert cached_exc.value.code == "quota_unread"
    assert host.gate["state"] == "closed"


@pytest.mark.parametrize("bad_kwargs", [
    {"include_gemini": False},
    {"include_5h": False},
    {"include_weekly": False},
    {"fraction": float("nan")},
    {"reset_5h": 0},
    {"reset_weekly": 0},
])
def test_a2_first_read_for_open_requires_complete_gemini_5h_and_weekly_with_resets(tmp_path, bad_kwargs):
    """A2: exit 0 counts only with Gemini Models group + 5h & weekly remaining_fraction and reset_time; else quota_unread."""
    res = neon.first_read_for_open(
        expected_account=ACCT_B,
        now=NOW,
        cache_dir=tmp_path,
        run=lambda: quota_payload(now=NOW, **bad_kwargs),
        login_account=lambda: dict(ACCT_B),
    )
    assert res["ok"] is False
    assert res["code"] == "quota_unread"
    assert ID_B not in neon.native_state(tmp_path)["accounts"]


# ----------------------------------------------------------------------------- R3-1 negative control on production path

def test_negative_control_r3_1_paused_after_reservation_and_before_spawn_section(tmp_path, monkeypatch):
    """R3-1 on the production path:
    1. Hourly read paused after hourly reservation, before host verb -> drain completes -> resume -> 0 agy spawns, skipped.
    2. Hourly read paused inside host before spawn_lock -> drain completes -> resume -> 0 agy spawns, skipped.
    3. Negative control: removing the gate check in the spawn section spawns agy under the same pause-then-drain sequence.
    4. Unreachable host starts nothing.
    5. Open's one-use token works once while closed; replay or a token held past a later drain starts nothing.
    """
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(neon, "_native_command", REAL_NATIVE_COMMAND)

    login_box = {"current": dict(ACCT_A)}
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(login_box["current"]), raising=False)

    # Seed an earlier reading at NOW - 7200 so we verify prior observations survive skipped reads.
    seed_host = GateHostDouble(state_cache=tmp_path, login_box=login_box,
                               payload_fn=lambda: quota_payload(0.8, now=NOW - 7200))
    neon.refresh_native_quota(now=NOW - 7200, cache_dir=tmp_path, host=seed_host)
    assert seed_host.spawns == 1

    # --- Case 1: paused AFTER hourly reservation, BEFORE calling the host verb ---
    host1 = GateHostDouble(state_cache=tmp_path, login_box=login_box)
    entered_verb = threading.Event()
    release_verb = threading.Event()
    real_call = oc_agy.call

    def pausing_call(conn, operation, **params):
        if conn is host1 and operation == "quota_read":
            entered_verb.set()
            assert release_verb.wait(timeout=5)
        return real_call(conn, operation, **params)

    monkeypatch.setattr(oc_agy, "call", pausing_call)
    result_box = {}
    t1 = threading.Thread(target=lambda: result_box.setdefault(
        "state", neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, host=host1)))
    t1.start()
    assert entered_verb.wait(timeout=5)
    # Hourly reservation is already durable on disk while paused, AND drain completes without deadlock!
    reserved_on_disk = neon.native_state(tmp_path)
    assert reserved_on_disk["next_read_at"] == NOW + neon.NATIVE_INTERVAL
    host1.drain(now=NOW + 5)
    release_verb.set()
    t1.join(timeout=5)
    assert not t1.is_alive()
    assert host1.spawns == 0
    assert result_box["state"]["last_read_status"] == "skipped"
    assert result_box["state"]["last_skip_reason"] == "neon_gate_closed"
    assert result_box["state"]["accounts"][ID_A]["observed_at"] == NOW - 7200
    monkeypatch.setattr(oc_agy, "call", real_call)

    # --- Case 2: paused INSIDE the host BEFORE its spawn section ---
    host2 = GateHostDouble(state_cache=tmp_path, login_box=login_box)
    entered_host = threading.Event()
    release_host = threading.Event()
    def pause_before_spawn():
        entered_host.set()
        assert release_host.wait(timeout=5)
    host2.before_spawn_lock_hook = pause_before_spawn
    result_box2 = {}
    t2 = threading.Thread(target=lambda: result_box2.setdefault(
        "state", neon.refresh_native_quota(now=NOW + 3600, cache_dir=tmp_path, host=host2)))
    t2.start()
    assert entered_host.wait(timeout=5)
    host2.drain(now=NOW + 3605)
    release_host.set()
    t2.join(timeout=5)
    assert not t2.is_alive()
    assert host2.spawns == 0
    assert result_box2["state"]["last_read_status"] == "skipped"
    assert result_box2["state"]["last_skip_reason"] == "neon_gate_closed"

    # --- Case 3: Negative control proof (gate check removed -> spawns agy under identical race) ---
    broken_host = GateHostDouble(state_cache=tmp_path, login_box=login_box,
                                 enforce_gate_in_spawn_section=False)
    entered_broken = threading.Event()
    release_broken = threading.Event()
    def pause_broken():
        entered_broken.set()
        assert release_broken.wait(timeout=5)
    broken_host.before_spawn_lock_hook = pause_broken
    t3 = threading.Thread(target=lambda: neon.refresh_native_quota(
        now=NOW + 7200, cache_dir=tmp_path, host=broken_host))
    t3.start()
    assert entered_broken.wait(timeout=5)
    broken_host.drain(now=NOW + 7205)
    release_broken.set()
    t3.join(timeout=5)
    assert broken_host.spawns == 1  # proves Case 2 fails if the spawn-section gate check is removed!

    # --- Case 4: Host not answering starts nothing ---
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **kw: (_ for _ in ()).throw(
        oc_agy.SeatError("no host", oc_agy.EXIT_NO_HOST)))
    unanswered = neon.refresh_native_quota(now=NOW + 10800, cache_dir=tmp_path)
    assert unanswered["last_read_status"] == "failed"
    assert "HostUnavailableError" in (unanswered["error"] or "")

    # --- Case 5: Open's one-use token admitted once while closed; replay refused ---
    host5 = GateHostDouble(state_cache=tmp_path, login_box=login_box)
    host5.drain(now=NOW + 14400)
    token = host5.mint_open_token()
    ok_read = neon.first_read_for_open(
        expected_account=ACCT_A, token=token, now=NOW + 14410, cache_dir=tmp_path,
        login_account=lambda: dict(ACCT_A), host=host5,
    )
    assert ok_read["ok"] is True and host5.spawns == 1
    replay = neon.first_read_for_open(
        expected_account=ACCT_A, token=token, now=NOW + 14420, cache_dir=tmp_path,
        login_account=lambda: dict(ACCT_A), host=host5,
    )
    assert replay["ok"] is False and replay["code"] == "neon_gate_closed"
    assert host5.spawns == 1  # no second agy spawned

    # --- Case 6: Older open's token held back until a later drain starts nothing ---
    host6 = GateHostDouble(state_cache=tmp_path, login_box=login_box)
    host6.drain(now=NOW + 18000)
    stale_token = host6.mint_open_token()
    # A later drain runs before the older open's quota_read reaches the spawn section.
    host6.drain(now=NOW + 18005)
    refused = neon.first_read_for_open(
        expected_account=ACCT_A, token=stale_token, now=NOW + 18010, cache_dir=tmp_path,
        login_account=lambda: dict(ACCT_A), host=host6,
    )
    assert refused["ok"] is False and refused["code"] == "neon_gate_closed"
    assert host6.spawns == 0


# ----------------------------------------------------------------------------- Re-enrolled label + usage_db_quota.sample + N10

def test_re_enrolled_label_never_crosses_accounts_or_closures(tmp_path, monkeypatch):
    subs.enroll_neon("neon:personal", EMAIL_A)
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(ACCT_A), raising=False)
    neon.refresh_native_quota(
        now=NOW, cache_dir=tmp_path,
        run=lambda: (_ for _ in ()).throw(neon.ValidationRequiredError(validation_url=VERIFY_URL)),
        login_account=lambda: dict(ACCT_A),
    )
    assert "neon" in seat_posture.closed_families("[ap:TEST01]").families

    # Re-enroll the same label 'personal' to account B, and switch login to B.
    subs.enroll_neon("neon:personal", EMAIL_B)
    acct_b_as_personal = {"identity": ID_B, "label": "neon:personal"}
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(acct_b_as_personal), raising=False)
    assert "neon" not in seat_posture.closed_families("[ap:TEST01]").families
    reading = neon.neon_usage(account="personal", identity=EMAIL_B, now=NOW + 10, cache_dir=tmp_path)
    assert reading["provider_data"].get("validation_required") is False


def test_usage_db_quota_sample_persists_native_verified_and_omits_signed_out_and_validation_url(tmp_path):
    signed_in_ok = {
        "id": "neon:personal", "provider": "neon", "ok": True, "stale": False, "status": "ok",
        "observed_at": NOW, "age_seconds": 15, "source": "native agy usage · cached account observation",
        "account": {"label": "personal", "identity": ID_A, "active": True},
        "provider_data": {
            "measurement": "native", "estimated": False, "signed_in": True,
            "attribution": {"kind": "native_verified", "identity": ID_A, "label": "personal"},
            "validation_required": False,
        },
        "windows": [
            {"id": "5h", "unit": "percent", "used": 25.0, "limit": 100.0, "remaining": 75.0,
             "percent_used": 25.0, "resets_at": NOW + 3600},
            {"id": "weekly", "unit": "percent", "used": 10.0, "limit": 100.0, "remaining": 90.0,
             "percent_used": 10.0, "resets_at": NOW + 6 * 86400},
        ],
    }
    signed_out_proj = {
        "id": "neon:second", "provider": "neon", "ok": False, "stale": True, "status": "stale",
        "observed_at": NOW - 7200, "age_seconds": 7200, "source": "native agy usage · cached account observation",
        "account": {"label": "second", "identity": ID_B, "active": False},
        "provider_data": {
            "measurement": "native", "estimated": False, "signed_in": False,
            "projected": True, "projected_windows": ["5h"],
            "attribution": {"kind": "native_verified", "identity": ID_B, "label": "second"},
        },
        "windows": [
            {"id": "5h", "unit": "percent", "used": None, "limit": 100.0, "remaining": None,
             "percent_used": None, "resets_at": NOW - 600},
        ],
    }
    blocked_with_url = {
        "id": "neon:third", "provider": "neon", "ok": False, "stale": True, "status": "auth_needed",
        "observed_at": NOW - 30, "age_seconds": 30, "source": "native agy usage · blocked (validation_required)",
        "account": {"label": "third", "identity": "0123456789abcdef", "active": True},
        "provider_data": {
            "measurement": "native", "estimated": False, "signed_in": True,
            "account_state": "validation_required", "validation_required": True,
            "validation_since": NOW - 30, "validation_url": VERIFY_URL,
        },
        "windows": [
            {"id": "5h", "unit": "percent", "used": None, "limit": 100.0, "remaining": None,
             "percent_used": None, "resets_at": NOW + 1800},
        ],
    }
    launcher = tmp_path / "fake-oc.sh"
    payload = {"subscriptions": {"accounts": [signed_in_ok, signed_out_proj, blocked_with_url]}}
    launcher.write_text("#!/bin/sh\ncat <<'JSON'\n" + json.dumps(payload) + "\nJSON\n")
    launcher.chmod(0o700)

    db_path = tmp_path / "usage.sqlite"
    summary = quota.sample(db_path, launcher=launcher)
    assert summary["ok"] is True
    assert summary["providers"] == {"neon": 3}  # 2 windows for personal + 1 window for third; 0 for signed-out second
    with sqlite3.connect(db_path) as conn:
        accounts = {row[0] for row in conn.execute("SELECT DISTINCT account FROM quota_readings")}
        assert accounts == {"personal", "third"}
        raw_personal = json.loads(conn.execute(
            "SELECT raw FROM quota_readings WHERE account='personal' AND window='5h'").fetchone()[0])
        assert raw_personal["provider_data"]["attribution"]["kind"] == "native_verified"
        dump = "\n".join(conn.iterdump())
        assert VERIFY_URL not in dump


def test_n10_source_scan_oc_usage_neon_never_runs_agy_itself():
    """N10: oc_usage_neon.py calls the host verb antigravity quota_read and never spawns agy or imports subprocess."""
    source = (SCRIPTS / "oc_usage_neon.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != "subprocess" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "subprocess"
        elif isinstance(node, ast.Attribute):
            assert node.attr not in ("Popen", "system", "execv", "execve", "execvp", "execvpe")


def test_n10_source_scan_scripts_tree_never_execs_agy_outside_antigravity_spawn_section():
    """N10: across all non-test scripts in scripts/ (.py and .sh), zero code executes agy outside
    scripts/claude_headless/antigravity.py's spawn sections (Native.setup and Runtime.quota_read).
    """
    exec_attrs = {
        ("subprocess", "run"), ("subprocess", "Popen"), ("subprocess", "call"),
        ("subprocess", "check_call"), ("subprocess", "check_output"),
        ("os", "system"), ("os", "popen"),
        ("os", "execv"), ("os", "execve"), ("os", "execvp"), ("os", "execvpe"),
        ("os", "execl"), ("os", "execle"), ("os", "execlp"), ("os", "execlpe"),
        ("os", "spawnv"), ("os", "spawnve"), ("os", "spawnvp"), ("os", "spawnvpe"),
        ("os", "spawnl"), ("os", "spawnle"), ("os", "spawnlp"), ("os", "spawnlpe"),
        ("asyncio", "create_subprocess_exec"), ("asyncio", "create_subprocess_shell"),
        ("channels", "spawn"), ("channels", "spawn_pipes"),
    }
    agy_bin_re = re.compile(r"""['"](?:[^'"]*/)?agy['"]""")
    violations: list[str] = []
    antigravity_spawns: list[tuple[str, str]] = []

    for path in sorted(SCRIPTS.rglob("*.py")):
        rel = path.relative_to(SCRIPTS).as_posix()
        if path.name.startswith("test_") or "/tests/" in f"/{rel}" or "/fixtures/" in f"/{rel}":
            continue
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=rel)

        agy_consts: set[str] = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                rhs = ast.get_source_segment(text, stmt.value) or ""
                if agy_bin_re.search(rhs):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name):
                            agy_consts.add(target.id)

        class _Visitor(ast.NodeVisitor):
            def __init__(self):
                self.stack: list[str] = []

            def visit_ClassDef(self, node):
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            def visit_FunctionDef(self, node):
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Attribute(self, node):
                if isinstance(node.value, ast.Name) and (node.value.id, node.attr) in exec_attrs:
                    scope = ".".join(self.stack) or "<module>"
                    api_name = f"{node.value.id}.{node.attr}"
                    if rel == "claude_headless/antigravity.py":
                        antigravity_spawns.append((scope, api_name))
                self.generic_visit(node)

            def visit_Call(self, node):
                matched = None
                if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    pair = (node.func.value.id, node.func.attr)
                    if pair in exec_attrs:
                        matched = f"{pair[0]}.{pair[1]}"
                if matched and rel != "claude_headless/antigravity.py":
                    seg = ast.get_source_segment(text, node) or ""
                    uses_agy_const = any(re.search(rf"\b{re.escape(name)}\b", seg) for name in agy_consts)
                    if agy_bin_re.search(seg) or uses_agy_const:
                        scope = ".".join(self.stack) or "<module>"
                        violations.append(f"{rel}:{node.lineno} [{scope}] {matched}")
                self.generic_visit(node)

        _Visitor().visit(tree)

    assert sorted(antigravity_spawns) == [
        ("Native.setup", "channels.spawn"),
        ("Native.setup", "channels.spawn_pipes"),
        ("Runtime.quota_read", "subprocess.Popen"),
    ]
    assert violations == [], f"Unexpected agy exec outside antigravity.py spawn section: {violations}"

    sh_violations: list[str] = []
    sh_agy_re = re.compile(r"""(?:^|[/\s;&|('"`])agy(?:$|[\s;&|)'"`])""")
    for path in sorted(SCRIPTS.rglob("*.sh")):
        rel = path.relative_to(SCRIPTS).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if sh_agy_re.search(code):
                sh_violations.append(f"{rel}:{lineno}: {line.strip()}")
    assert sh_violations == [], f"Unexpected agy exec in shell scripts: {sh_violations}"


def test_live_host_seam_quota_read_drain_open_and_r3_1_on_real_runtime(tmp_path, monkeypatch):
    """Production seam verification against the real landed claude_headless.antigravity.Runtime over real IPC:
    verifies login_account, quota_read, neon_gate_closed, validation_required (with local validation_url),
    drain -> save_for_drain, neon_gate open -> first_read_for_open, and R3-1 paused-read drain race.
    Never executes real agy (uses fake quota_popen and fake /proc).
    """
    import session_card as sc
    from claude_headless.client import HostError
    from test_neon_account import AccountHarness, fake_quota_popen, write_login

    monkeypatch.setattr(antigravity, "login_account", REAL_LOGIN_ACCOUNT, raising=False)
    monkeypatch.setattr(neon, "_native_command", REAL_NATIVE_COMMAND)
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)

    async def scenario():
        base_now = max(NOW, time.time() + 7200)
        rig = AccountHarness(tmp_path, monkeypatch, accounts={"personal": EMAIL_A, "second": EMAIL_B},
                             initial_email=EMAIL_A)
        rt = rig.host.antigravity
        # Exercise the real production hooks in antigravity.py -> oc_usage_neon.save_for_drain / first_read_for_open.
        rt.quota_save_hook = None
        rt.quota_open_hook = None
        monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(rig.host.socket_path))
        await rig.start()
        try:
            # 1. Gate is closed on startup: real oc_usage_neon.refresh_native_quota -> real IPC quota_read -> skipped.
            closed_state = await asyncio.to_thread(neon.refresh_native_quota, now=base_now)
            assert closed_state["last_read_status"] == "skipped"
            assert closed_state["last_skip_reason"] == "neon_gate_closed"
            assert rig.quota_calls == []

            # 2. neon_gate open on account A -> real Runtime._record_open_quota -> real oc_usage_neon.first_read_for_open.
            rt.quota_popen = fake_quota_popen(payload=quota_payload(0.82, now=base_now + 10), calls=rig.quota_calls)
            await rig.open_gate("neon:personal")
            assert len(rig.quota_calls) == 1
            after_open = neon.native_state(tmp_path)
            assert after_open["accounts"][ID_A]["attribution"] == {
                "kind": "native_verified", "identity": ID_A, "label": "personal",
            }
            assert after_open["accounts"][ID_A]["windows"][0]["remaining"] == pytest.approx(82)

            # 3. Hourly refresh_native_quota over real IPC while gate is open -> native_verified via real login_account.
            rt.quota_popen = fake_quota_popen(payload=quota_payload(0.65, now=base_now + 3700), calls=rig.quota_calls)
            refreshed = await asyncio.to_thread(neon.refresh_native_quota, now=base_now + 3700)
            assert refreshed["last_read_status"] == "ok"
            assert refreshed["accounts"][ID_A]["windows"][0]["remaining"] == pytest.approx(65)
            assert len(rig.quota_calls) == 2

            # 4. R3-1 on real Runtime: pause inside host before spawn_lock, run real drain (which calls save_for_drain),
            # resume quota_read -> zero spawns, recorded as skipped, and save_for_drain stamped account A without deadlock.
            paused = asyncio.Event()
            resume = asyncio.Event()

            async def pause_before_spawn():
                if not paused.is_set():
                    paused.set()
                    await resume.wait()

            rt._before_quota_spawn = pause_before_spawn
            calls_before_r3 = len(rig.quota_calls)
            r3_task = asyncio.create_task(asyncio.to_thread(neon.refresh_native_quota, now=base_now + 7400))
            await asyncio.wait_for(paused.wait(), timeout=5.0)
            drain_ans = await rig.client.acall("drain", runtime="neon", decider=sc.decider("dan", "r3-1-seam"))
            assert drain_ans["gate"]["state"] == "closed"
            resume.set()
            r3_state = await asyncio.wait_for(r3_task, timeout=5.0)
            rt._before_quota_spawn = None
            assert len(rig.quota_calls) == calls_before_r3  # zero agy spawns!
            assert r3_state["last_read_status"] == "skipped"
            assert r3_state["last_skip_reason"] == "neon_gate_closed"
            assert neon.native_state(tmp_path)["accounts"][ID_A].get("saved_at_drain") is not None

            # 5. Switch login to account B, hit 403 VALIDATION_REQUIRED in private --log-file during neon_gate open:
            # real Runtime._record_open_quota -> real first_read_for_open records local validation_url and closes Neon.
            write_login(rig.login_file, EMAIL_B)
            rt.quota_popen = fake_quota_popen(
                returncode=1,
                log_text=json.dumps(error_info_payload(url=VERIFY_URL)),
                calls=rig.quota_calls,
            )
            with pytest.raises(HostError) as exc_vr:
                await rig.open_gate("neon:second")
            assert exc_vr.value.code == host_errors.VALIDATION_REQUIRED
            assert exc_vr.value.extra.get("validation_url") == VERIFY_URL
            vr_saved = neon.native_state(tmp_path)["accounts"][ID_B]["validation_required"]
            assert vr_saved["state"] == "validation_required"
            assert vr_saved["validation_url"] == VERIFY_URL
            assert "neon" in seat_posture.closed_families("[ap:TEST01]").families

            # 6. Verification completes -> neon_gate open succeeds -> clears validation_required & lifts closure.
            rt.quota_popen = fake_quota_popen(payload=quota_payload(0.95, now=base_now + 7500), calls=rig.quota_calls)
            await rig.open_gate("neon:second")
            assert "validation_required" not in neon.native_state(tmp_path)["accounts"][ID_B]
            assert "neon" not in seat_posture.closed_families("[ap:TEST01]").families

            # 7. Open gate + hourly refresh_native_quota hits 403 VALIDATION_REQUIRED via real IPC quota_read.
            rt.quota_popen = fake_quota_popen(
                returncode=1,
                log_text=json.dumps(error_info_payload(url=VERIFY_URL)),
                calls=rig.quota_calls,
            )
            hourly_vr = await asyncio.to_thread(neon.refresh_native_quota, now=base_now + 11200)
            assert hourly_vr["last_read_status"] == "validation_required"
            assert hourly_vr["accounts"][ID_B]["validation_required"]["validation_url"] == VERIFY_URL
            assert "neon" in seat_posture.closed_families("[ap:TEST01]").families
        finally:
            await rig.finish()

    asyncio.run(scenario())


# ----------------------------------------------------------------------------- T1-T3: gate-skip release, explicit wake, legacy unattributed

def test_gate_closed_skip_restores_next_read_at_and_real_errors_still_consume_hour(tmp_path, monkeypatch):
    """T1: neon_gate_closed restores next_read_at & last_attempt_at (never clobbering concurrent first_read_for_open),
    while real spawns, failures, validation_required, and discarded reads still consume the 1-hour slot."""
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(neon, "_native_command", REAL_NATIVE_COMMAND)
    login_box = {"current": dict(ACCT_A)}
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(login_box["current"]), raising=False)
    subs.enroll_neon("neon:personal", EMAIL_A)

    # 1. Seed a reading at NOW - 7200 so next_read_at is NOW - 3600 (due at NOW).
    host = GateHostDouble(state_cache=tmp_path, login_box=login_box,
                          payload_fn=lambda: quota_payload(0.8, now=NOW - 7200))
    seed = neon.refresh_native_quota(now=NOW - 7200, cache_dir=tmp_path, host=host)
    assert seed["next_read_at"] == NOW - 3600
    assert host.spawns == 1

    # 2. Close gate: refresh_native_quota hits neon_gate_closed -> 0 spawns AND restores prior next_read_at/last_attempt_at.
    host.drain(now=NOW - 60)
    skipped = neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, host=host)
    assert host.spawns == 1
    assert skipped["last_read_status"] == "skipped"
    assert skipped["last_skip_reason"] == "neon_gate_closed"
    assert skipped["next_read_at"] == NOW - 3600
    assert skipped["last_attempt_at"] == NOW - 7200

    # 3. Same-account gate reopen (without first_read_for_open): next ordinary read at NOW + 10 runs IMMEDIATELY!
    host.gate["state"] = "open"
    host.payload_fn = lambda: quota_payload(0.72, now=NOW + 10)
    immediate = neon.refresh_native_quota(now=NOW + 10, cache_dir=tmp_path, host=host)
    assert host.spawns == 2
    assert immediate["last_read_status"] == "ok"
    assert immediate["next_read_at"] == NOW + 10 + neon.NATIVE_INTERVAL

    # 4. Concurrent first_read_for_open() during a paused closed-gate refresh is NEVER overwritten by skip restore.
    host2 = GateHostDouble(state_cache=tmp_path, login_box=login_box,
                           payload_fn=lambda: quota_payload(0.65, now=NOW + 4005))
    host2.drain(now=NOW + 3990)
    entered = threading.Event()
    resume = threading.Event()
    real_call = oc_agy.call

    def racing_call(conn, operation, **params):
        if conn is host2 and operation == "quota_read" and not params.get("token"):
            entered.set()
            assert resume.wait(timeout=5)
        return real_call(conn, operation, **params)

    monkeypatch.setattr(oc_agy, "call", racing_call)
    box = {}
    t = threading.Thread(target=lambda: box.setdefault(
        "state", neon.refresh_native_quota(now=NOW + 4000, cache_dir=tmp_path, host=host2)))
    t.start()
    assert entered.wait(timeout=5)
    # While the hourly read is paused before hitting neon_gate_closed, open_gate succeeds at NOW + 4005.
    host2.open_gate(ACCT_A, now=NOW + 4005)
    assert neon.native_state(tmp_path)["next_read_at"] == NOW + 4005 + neon.NATIVE_INTERVAL
    # Re-close gate so the resumed paused thread gets neon_gate_closed and tries to restore.
    host2.drain(now=NOW + 4006)
    resume.set()
    t.join(timeout=5)
    monkeypatch.setattr(oc_agy, "call", real_call)
    assert neon.native_state(tmp_path)["next_read_at"] == NOW + 4005 + neon.NATIVE_INTERVAL
    assert neon.native_state(tmp_path)["last_attempt_at"] == NOW + 4005

    # 5. Real failures, validation_required, and discarded reads STILL consume the full 1-hour cooldown slot.
    fail_time = NOW + 10000
    failed = neon.refresh_native_quota(
        now=fail_time, cache_dir=tmp_path,
        run=lambda: (_ for _ in ()).throw(RuntimeError("upstream failure")),
        login_account=lambda: dict(ACCT_A),
    )
    assert failed["last_read_status"] == "failed"
    assert failed["next_read_at"] == fail_time + neon.NATIVE_INTERVAL
    # Next call 10s later is blocked by cooldown and does NOT run.
    neon.refresh_native_quota(
        now=fail_time + 10, cache_dir=tmp_path,
        run=lambda: pytest.fail("failed read must hold 1-hour cooldown"),
        login_account=lambda: dict(ACCT_A),
    )

    vr_time = fail_time + neon.NATIVE_INTERVAL
    vr = neon.refresh_native_quota(
        now=vr_time, cache_dir=tmp_path,
        run=lambda: (_ for _ in ()).throw(neon.ValidationRequiredError(validation_url=VERIFY_URL)),
        login_account=lambda: dict(ACCT_A),
    )
    assert vr["last_read_status"] == "validation_required"
    assert vr["next_read_at"] == vr_time + neon.NATIVE_INTERVAL

    disc_time = vr_time + neon.NATIVE_INTERVAL
    disc = neon.refresh_native_quota(
        now=disc_time, cache_dir=tmp_path,
        run=lambda: quota_payload(0.5, now=disc_time),
        login_account=lambda: dict(ACCT_UNKNOWN),
    )
    assert disc["last_read_status"] == "discarded"
    assert disc["next_read_at"] == disc_time + neon.NATIVE_INTERVAL


def test_explicit_neon_wake_through_host_quota_read_floor_sync_and_refusals(tmp_path, monkeypatch, capsys):
    """T2: explicit-only Neon wake routes through host quota_read, enforces MIN_WAKE_INTERVAL, syncs usage.sqlite,
    keeps wake_due() == None on passive reads, and refuses signed-out / host / unattributed / closed-gate cleanly."""
    import oc_usage
    import oc_usage_wake as wake

    subs.enroll_neon("neon:personal", EMAIL_A)
    subs.enroll_neon("neon:second", EMAIL_B)
    login_box = {"current": dict(ACCT_A)}
    db_path = tmp_path / "usage.sqlite"
    monkeypatch.setenv("OC_USAGE_DB", str(db_path))
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    monkeypatch.setattr(neon, "_native_command", REAL_NATIVE_COMMAND)
    monkeypatch.setattr(antigravity, "login_account", lambda: dict(login_box["current"]), raising=False)

    # 1. Hook registration & explicit-only invariant (wake_due always None; capabilities.renew stays "none").
    hook = wake.hook("neon")
    assert hook is not None and hook["scope"] == "provider"
    assert neon.MIN_WAKE_INTERVAL == 240
    assert neon.wake_due({"status": "stale", "ok": False}, NOW) is None
    assert wake.trigger("neon", {"status": "stale", "ok": False}, now=NOW) is None
    assert neon.api.PROVIDERS["neon"]["capabilities"]["renew"] == "none"

    host = GateHostDouble(state_cache=tmp_path, login_box=login_box,
                          payload_fn=lambda: quota_payload(0.8, now=NOW))

    # 2. Seed an earlier hourly reading at NOW, then wake at NOW + 600 (> 240s floor, < 3600s hourly interval).
    neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, host=host)
    assert host.spawns == 1

    # 3. Signed-out account, host, unattributed, and unknown login refuse cleanly with ZERO agy spawns.
    for bad_label, expected_substr in (
        ("second", "signed out"),
        ("host", "pooled token estimate"),
        ("unattributed", "legacy unattributed"),
    ):
        res = neon.wake_run({"provider": "neon", "label": bad_label}, now=NOW + 600,
                            cache_dir=tmp_path, host=host, db=db_path)
        assert res["ok"] is False and expected_substr in res["detail"]
    assert host.spawns == 1

    login_box["current"] = dict(ACCT_UNKNOWN)
    unk = neon.wake_run({"provider": "neon", "label": "personal"}, now=NOW + 600,
                        cache_dir=tmp_path, host=host, db=db_path)
    assert unk["ok"] is False and "unknown" in unk["detail"]
    assert host.spawns == 1
    login_box["current"] = dict(ACCT_A)

    # 4. Closed gate refuses cleanly without spawning agy or burning next_read_at.
    host.drain(now=NOW + 500)
    closed = neon.wake_run({"provider": "neon", "label": "personal"}, now=NOW + 600,
                           cache_dir=tmp_path, host=host, db=db_path)
    assert closed["ok"] is False and "gate is closed" in closed["detail"]
    assert host.spawns == 1
    assert neon.native_state(tmp_path)["next_read_at"] == NOW + neon.NATIVE_INTERVAL

    # 5. Reopen gate and run explicit wake at NOW + 600 -> succeeds via host quota_read, pushes next_read_at, syncs DB!
    host.gate["state"] = "open"
    host.payload_fn = lambda: quota_payload(0.75, now=NOW + 600)
    woken = neon.wake_run({"provider": "neon", "label": "personal"}, now=NOW + 600,
                          cache_dir=tmp_path, host=host, db=db_path)
    assert woken["ok"] is True and "neon:personal" in woken["detail"]
    assert host.spawns == 2
    assert neon.native_state(tmp_path)["next_read_at"] == NOW + 600 + neon.NATIVE_INTERVAL
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT account, window, used_percent, observed_at, source FROM quota_readings "
            "WHERE provider='neon' ORDER BY window"
        ).fetchall()
    assert len(rows) == 2
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("personal", "5h", 25.0, NOW + 600),
        ("personal", "weekly", 25.0, NOW + 600),
    ]
    assert rows[0][4] == "oc.sh usage --wake neon"

    # 6. Anti-storm floor (<240s): second wake at NOW + 700 spawns ZERO agy and reports already fresh.
    throttled = neon.wake_run({"provider": "neon", "label": "main"}, now=NOW + 700,
                              cache_dir=tmp_path, host=host, db=db_path)
    assert throttled["ok"] is True and "already fresh" in throttled["detail"] and "<4m" in throttled["detail"]
    assert host.spawns == 2

    # 7. Past anti-storm floor (>=240s): wake with bare label "main" (from --wake neon) succeeds.
    host.payload_fn = lambda: quota_payload(0.7, now=NOW + 900)
    woken2 = neon.wake_run({"provider": "neon", "label": "main"}, now=NOW + 900,
                           cache_dir=tmp_path, host=host, db=db_path)
    assert woken2["ok"] is True and host.spawns == 3

    # 8. Validation required maps to ok=False without leaking validation_url into wake detail.
    host.payload_fn = lambda: (_ for _ in ()).throw(
        coded_host_error("validation_required", "verify", {"error_info": error_info_payload(url=VERIFY_URL)})
    )
    vr = neon.wake_run({"provider": "neon", "label": "personal"}, now=NOW + 1200,
                       cache_dir=tmp_path, host=host, db=db_path)
    assert vr["ok"] is False and "VALIDATION_REQUIRED" in vr["detail"]
    assert VERIFY_URL not in vr["detail"]
    # Throttled retry after a failed/validation_required attempt inside 4m floor returns ok=False (not "already fresh").
    vr_throttled = neon.wake_run({"provider": "neon", "label": "personal"}, now=NOW + 1260,
                                 cache_dir=tmp_path, host=host, db=db_path)
    assert vr_throttled["ok"] is False and "throttled" in vr_throttled["detail"]

    # 9. CLI end-to-end: oc.sh usage --wake neon:second refuses cleanly WITHOUT spawning agy even past hourly expiry,
    #    and oc.sh usage --wake neon:personal & --wake neon succeed in text and --json without "saved key" wording.
    live_now = time.time()
    host.payload_fn = lambda: quota_payload(0.88, now=live_now)
    monkeypatch.setattr(neon, "_native_command", lambda *, token=None, host=host: REAL_NATIVE_COMMAND(token=token, host=host))
    # Clear validation_required and expire next_read_at so a stray refresh_native_quota() in --wake neon:second would spawn!
    st = neon.native_state(tmp_path)
    st["accounts"][ID_A].pop("validation_required", None)
    st["next_read_at"] = 0
    st["last_attempt_at"] = 0
    neon.api._save(tmp_path / neon.NATIVE_STATE.name, st)
    spawns_before_second = host.spawns

    assert oc_usage.main(["--wake", "neon:second"]) == 1
    out_second = capsys.readouterr().out
    assert "failed" in out_second and "signed out" in out_second
    assert "saved key" not in out_second
    assert host.spawns == spawns_before_second  # ZERO agy spawned on signed-out --wake!

    assert oc_usage.main(["--wake", "neon:personal"]) == 0
    out_personal = capsys.readouterr().out
    assert out_personal.startswith("⏰ meter wake · neon:personal: done — fresh native quota reading recorded for neon:personal")
    assert "saved key" not in out_personal
    assert host.spawns == spawns_before_second + 1

    assert oc_usage.main(["--wake", "neon", "--json"]) == 0
    payload_bare = json.loads(capsys.readouterr().out)
    assert payload_bare["wake"]["target"] == "neon"
    assert payload_bare["wake"]["status"] == "done"
    assert "already fresh" in payload_bare["wake"]["detail"]
    assert host.spawns == spawns_before_second + 1  # throttled cleanly by 4-minute floor!


def test_discover_neon_suppresses_legacy_unattributed_once_enrolled_or_verified_exists(tmp_path, monkeypatch):
    """T3(a): _discover_neon keeps legacy unattributed only when no enrolled or native_verified account exists."""
    monkeypatch.setattr(neon, "NATIVE_STATE", tmp_path / neon.NATIVE_STATE.name)
    legacy_only = {
        "schemaVersion": 1,
        "accounts": {
            "unattributed": {
                "identity": None, "observed_at": NOW - 7200,
                "windows": quota_payload(0.9, now=NOW - 7200)["command"]["data"]["groups"][0]["buckets"],
                "plan": "Ultra",
            },
        },
    }
    neon.api._save(tmp_path / neon.NATIVE_STATE.name, legacy_only)

    # 1. No enrolled account and no native_verified entry -> legacy unattributed is still preserved.
    ids_legacy = [a.id for a in subs.accounts("neon")]
    assert "neon:unattributed" in ids_legacy

    # 2. Once a native_verified account exists in neon-native-quota.json -> legacy unattributed is omitted.
    with_verified = dict(legacy_only)
    with_verified["accounts"] = {
        **legacy_only["accounts"],
        ID_A: {
            "identity": ID_A, "label": "personal", "observed_at": NOW,
            "attribution": {"kind": "native_verified", "identity": ID_A, "label": "personal"},
            "windows": [], "plan": "Ultra",
        },
    }
    neon.api._save(tmp_path / neon.NATIVE_STATE.name, with_verified)
    ids_verified = [a.id for a in subs.accounts("neon")]
    assert "neon:personal" in ids_verified
    assert "neon:unattributed" not in ids_verified

    # 3. Restore legacy-only state, then enroll neon:personal -> enrolled account also suppresses legacy unattributed.
    neon.api._save(tmp_path / neon.NATIVE_STATE.name, legacy_only)
    subs.enroll_neon("neon:personal", EMAIL_A)
    ids_enrolled = [a.id for a in subs.accounts("neon")]
    assert "neon:personal" in ids_enrolled
    assert "neon:unattributed" not in ids_enrolled

