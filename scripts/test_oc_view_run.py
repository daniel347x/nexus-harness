"""Offline common-owner lifecycle, publication, coalescing and actual pipe/slot regressions."""
import asyncio
import copy
import io
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest

import oc_view_cache as C
import oc_view_run as R
import oc_view_story as T
import oc_view_summary as S
from test_oc_view_story import FakeWF, MetadataWF, NOW, node, program, root, scry, uid

PROGRAM = "12345678-1234-1234-1234-123456789abc"
HANDLE = "[ap:PROGRM]"
OTHER_PROGRAM = "87654321-1234-1234-1234-123456789abc"
SAMPLE_SWARM = "8b4e2f91-a3c7-4d62-9e51-3f7a8c2d6b44"  # W6: durable truth, never a NO_CHINESE_PROGRAMS dict
CONFIG = {"model": "claude-opus-5-5", "effort": "high", "policy": C.POLICY}


def _seed_program_truth(store, *rows):
    """Seed the W6 engine-typed durable ``meta_program_truth`` rows ``company_facing`` reads, never a global list."""
    from engine.meta import records
    records.ensure(store)
    stamp = time.time()
    with store.write("meta") as tx:
        for handle, core, root_id, sensitivity in rows:
            records.put_program_truth(tx, {"handle": handle, "core": core, "root_id": root_id,
                                           "sensitivity_class": sensitivity, "kind": "full", "updated_at": stamp})


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """A real isolated SQLite Boom authority plus the retired-era test accessors over it."""
    monkeypatch.setattr(T, "current_material", lambda *a: {"text": "The current worker has unpublished work."})
    from engine.prog import Boom, ProgRecords, ensure
    from engine.store import FILE_NAME, Store
    engine = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine))
    store = Store.open(engine / FILE_NAME, create=True)
    ensure(store)
    Boom(store).mark_migrated()
    ProgRecords(store).mark_migrated()
    ProgRecords(store).mark_engine_typed_migrated()
    Boom(store).register_program(PROGRAM, HANDLE)
    _seed_program_truth(store, (HANDLE, "PROGRM", PROGRAM, "standard"),
                        ("[ap:OTHER1]", "OTHER1", OTHER_PROGRAM, "standard"))
    store.close()
    return FixtureCache(PROGRAM, root=tmp_path / "v2", scratch=tmp_path / "scratch")


class FixtureCache(C.Cache):
    """Read-only SQLite accessors named like the retired JSON methods, for migration-era test bodies only."""

    def load_entry(self, key):
        return R._entry(self, key)

    def entries(self):
        return R._entries(self)

    def display(self, key):
        return R._display(self, key)

    def load_run(self, run_id):
        return R._run_get(self, run_id)

    def runs(self):
        from engine.prog.boom import Boom
        from engine.store import Store
        with Store.reader() as store:
            rows = Boom.list_recent_runs(store, self.program_uuid, limit=10000)
        return [R._run_view(row) for row in rows]

    def load_program(self):
        meta = R._program_meta(self)
        return {"handle": meta.get("program"), "aliases": meta.get("aliases") or []} if meta else {}

    def save_program(self, value):
        return value

    def save_entry(self, key, entry):
        _seed_entry(self, key, entry)

    def save_run(self, run_id, value):
        _seed_run(self, run_id, value)


def _seed_entry(cache, key, entry):
    """Seed one published account or one failed attempt in SQLite from a migration-era entry dict."""
    from engine.prog.boom import Boom
    from engine.store import Store
    from uuid import uuid4
    account = entry.get("account") if isinstance(entry.get("account"), dict) else None
    config = entry.get("configuration") or CONFIG
    hint, mode = entry.get("hint"), entry.get("mode") or ("tools" if entry.get("hint") else "summary")
    current = R._entry(cache, key) or {}
    attempt = entry.get("attempt") if isinstance(entry.get("attempt"), dict) else None
    same_account = (account and isinstance(current.get("account"), dict)
                    and account.get("text") == current["account"].get("text")
                    and account.get("at") == current["account"].get("at"))
    if not account or (attempt is not None and same_account):
        _seed_attempt(cache, key, entry, attempt or {}, mode=mode, hint=hint)
        return
    with Store.open() as store:
        boom = Boom(store)
        existing = current
        at = (account or {}).get("at") or entry.get("lastFullAt") or time.time()
        started = max(float(at) - 1, float(existing.get("published_at") or 0) + 1)
        run_id = uuid4().hex
        boom.claim_run(program_uuid=cache.program_uuid, program=R._ensure_program(cache, HANDLE),
                       account_key=key, is_standing=(hint is None),
                       mode=("tools" if mode == "tools" else "summary"),
                       kind=entry.get("kind") or "full", config_model=str(config.get("model") or "fixture"),
                       config_effort=str(config.get("effort") or "high"),
                       config_policy=str(config.get("policy") or C.POLICY), hint=hint, run_id=run_id,
                       detail={"mode": mode, "hint": hint, "fixture": True}, now=started)
        detail = {name: entry[name] for name in ("build", "thread", "asker", "cardPurpose", "investigator",
                                                 "standalone", "promptAuthor", "estimatedTokens", "purposeSources",
                                                 "reportVersions", "watermark", "manifest", "dependencies", "delta")
                  if name in entry}
        detail["mode"] = mode
        detail["fixture"] = True
        detail["account_meta"] = {name: value for name, value in account.items() if name != "text"}
        checked = entry.get("checked")
        if isinstance(checked, dict):
            detail["checked_at"], detail["checked_run_id"] = checked.get("at"), checked.get("runId")
        body_path, body_sha = cache.write_body_blob(run_id, account.get("text") or "")
        cut = entry.get("cut")
        cut_path = cut_sha = None
        if isinstance(cut, dict):
            cut_path, cut_sha = cache.write_cut_blob(run_id, cut)
        boom.publish_account(run_id, body_path=body_path, body_sha256=body_sha, cut_path=cut_path,
                             cut_sha256=cut_sha, last_full_at=entry.get("lastFullAt"),
                             delta_count=int(entry.get("deltaCount") or 0), published_model=config.get("model"),
                             published_effort=config.get("effort"), published_policy=config.get("policy"),
                             published_seconds=account.get("seconds"),
                             purpose_fingerprint=entry.get("purposeFingerprint"),
                             coverage_status="complete", coverage_detail=entry.get("coverage"),
                             now=max(float(at), started + 1), account_detail_patch=detail)


def _seed_attempt(cache, key, entry, attempt, *, mode, hint):
    """Seed one account's failed-attempt facts without inventing a run row (the pre-Boom receipt shape)."""
    from engine.store import Store
    program = R._ensure_program(cache, HANDLE)
    at = attempt.get("at") or time.time()
    state = "quota_refused" if attempt.get("quotaRefused") else "failed"
    error = str(attempt.get("error") or "fixture")
    retry = attempt.get("nextAutomaticAt") or float(at) + 3600
    with Store.open() as store:
        with store.write("prog") as tx:
            row = tx.execute("SELECT 1 FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                             (cache.program_uuid, key)).fetchone()
            if row is None:
                tx.execute("INSERT INTO prog_boom_accounts(program_uuid, program, account_key, is_standing, hint, "
                           "last_attempt_started_at, last_attempt_state, last_attempt_at, "
                           "last_attempt_failed_stage, last_attempt_error_code, last_attempt_error, "
                           "retry_eligible_at, detail_json) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'writer', 'fixture', ?, ?, ?)",
                           (cache.program_uuid, program, key, 1 if hint is None else 0, hint, at, state, at,
                            error, retry, json.dumps({"mode": mode})))
            else:
                tx.execute("UPDATE prog_boom_accounts SET last_attempt_started_at=?, last_attempt_state=?, "
                           "last_attempt_at=?, last_attempt_failed_stage='writer', "
                           "last_attempt_error_code='fixture', last_attempt_error=?, retry_eligible_at=?, "
                           "version=version+1 WHERE program_uuid=? AND account_key=?",
                           (at, state, at, error, retry, cache.program_uuid, key))


def _seed_run(cache, run_id, value):
    """Seed or update one run row in SQLite from a migration-era receipt dict."""
    from engine.prog.boom import Boom
    from engine.store import Store
    value = dict(value or {})
    config = value.get("configuration") or CONFIG
    hint = value.get("hint")
    key = value.get("key") or C.account_key(cache.program_uuid, hint)
    skip = {"state", "program", "runId", "key", "hint", "configuration", "kind", "mode", "route", "startedAt",
            "finishedAt", "nextAutomaticAt", "error", "refresh", "regather"}
    detail = {name: item for name, item in value.items() if name not in skip}
    detail["mode"] = value.get("mode") or ("tools" if hint else "summary")
    detail["hint"] = hint
    with Store.open() as store:
        boom = Boom(store)
        program = R._ensure_program(cache, HANDLE)
        if R._run_row(run_id) is None:
            try:
                boom.claim_run(program_uuid=cache.program_uuid, program=program, account_key=key,
                               is_standing=(hint is None), mode=detail["mode"], kind=value.get("kind") or "full",
                               config_model=str(config.get("model") or "fixture"),
                               config_effort=str(config.get("effort") or "high"),
                               config_policy=str(config.get("policy") or C.POLICY), hint=hint, run_id=run_id,
                               detail=detail, now=value.get("startedAt") or time.time())
            except Exception:  # noqa: BLE001 - an active run for the same configuration already exists
                return
        changes = {}
        if value.get("state") and value["state"] != "launching":
            changes["state"] = value["state"]
        if value.get("route"):
            changes["route"] = value["route"]
        if value.get("kind"):
            changes["kind"] = value["kind"]
        if value.get("refresh"):
            changes["refresh"] = True
        for name, column in (("sessionId", "gatherer_session"), ("gathererSocket", "gatherer_socket"),
                             ("manifestPath", "manifest_path")):
            if value.get(name):
                changes[column] = value[name]
        try:
            boom.record_stage(run_id, **changes, detail_patch=detail or None,
                              now=value.get("startedAt") or None)
        except Exception:  # noqa: BLE001 - a seeded terminal run keeps its state
            pass


def _drop_account(cache, key):
    from engine.store import Store
    with Store.open() as store:
        with store.write("prog") as tx:
            tx.execute("DELETE FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                       (cache.program_uuid, key))



def row():
    return SimpleNamespace(handle=HANDLE, title="Meaningful program", card={"purpose": {"text": "A useful result."}},
                           lead=None, number=None, busy=[], group="running", reason="", entry=SimpleNamespace(
                               conductors=[], members=[], leads=[], numbers={}))


def row_data():
    return {"handle": HANDLE, "title": "Meaningful program", "card": row().card, "members": [],
            "state": "running", "conductors": [], "leads": [], "numbers": {}}


def window():
    return SimpleNamespace(source_status={"opencode": "ok", "claude": "ok"}, status={})


def requested(cache, **kw):
    key = C.account_key(PROGRAM, kw.get("hint"))
    return R.request(cache, key=key, configuration=CONFIG, row=row_data(), now=10000,
                     start=lambda *a: (os.getpid(), R.process_start(os.getpid())), **kw)


def account(at=9000, text="FOR: Useful.\n\nTHE STORY SO FAR: Built the first part.\n\nSTATUS: Checking."):
    return {"status": "ready", "text": text, "at": at, "model": CONFIG["model"], "effort": "high", "seconds": 1,
            "usage": {"input_tokens": 10}, "account": "fixture"}


def seed(cache, *, at=9000, mode="summary", hint=None, **kw):
    key = C.account_key(PROGRAM, hint)
    entry = {"program": PROGRAM, "mode": mode, "hint": hint, "account": account(at), "configuration": CONFIG,
             "cut": {"nodes": {"one": {"hash": "old"}}}, "deltaCount": 0, "lastFullAt": at,
             "estimatedTokens": 100000, "purposeFingerprint": "same", "cardPurpose": R._purpose(row().card), **kw}
    cache.save_entry(key, entry)
    return key, entry


def bundle(changed=True):
    return {"program": PROGRAM, "handle": HANDLE, "title": "Meaningful program", "text": "Whole report. Whole Ledger including Curation.",
            "items": [{"id": "one", "text": "Whole report."}], "inventory": [{"id": "one"}],
            "cut": {"nodes": {"one": {"hash": "new", "modifiedAt": 10001}}}, "purposeFingerprint": "same",
            "watermark": {"conductor": 2, "report": "[ap:REPORT]", "modifiedAt": 9999},
            "coverage": {"status": "complete", "characters": 20, "bytes": 20, "estimatedTokens": 5},
            "estimatedTokens": 5000, "fullEstimatedTokens": 100000, "gatheringAction": "supplement", "changed": changed,
            "registry": [{"number": 2, "opencode_session_id": "ses_current"}]}


class WF:
    def __init__(self, fail=None):
        self.calls, self.notes, self.fail = [], {}, fail
        self._invocation_capable = True

    async def call(self, family, verb, params, **kw):
        self.calls.append((family, verb, copy.deepcopy(params), kw))
        if key := kw.get("invocation_id"):
            assert key.startswith("nxi1-") and str(UUID(key[5:], version=4)) == key[5:]
        if self.fail == verb:
            raise RuntimeError("Fixture " + verb + " unavailable")
        if verb == "point.capture":
            return json.dumps({"success": True, "detail": {"ap_id": "[ap:ANSWER]"}})
        if verb == "append_note":
            text = Path(params["text_file"]).read_text(encoding="utf-8") if "text_file" in params else params["text"]
            self.notes[params["node_handle"]] = self.notes.get(params["node_handle"], "") + params.get("separator", "\n") + text
        return '{"success": true}'

    async def read_note_text(self, handle):
        return self.notes.get(handle, "")


async def gather(*a, **kw):
    return bundle()


@pytest.fixture
def sealed_native(tmp_path, monkeypatch):
    """Real capture and Popen with fixture auth and print frames; record only non-secret predicates."""
    import oc_backend
    import oc_usage
    from claude_headless import accounts, annual_enrollment

    native = S._writer()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    work = home / ".claude-work"
    private_input = "fixture-" + "boom-grant"
    accounts._write(accounts.registry_path(), {"emails": {"personal": "a@example.invalid", "work": "b@example.invalid"},
                                               "directories": [str(work)]})
    accounts._write(accounts.selector_path(), {"label": "personal", "config_dir": None, "epoch": 1})
    enrolled = annual_enrollment._store("personal", private_input)
    cli = tmp_path / "claude"
    calls = tmp_path / "observations.jsonl"
    cli.write_text("#!" + sys.executable + "\n" + r'''
import json, os, sys
from pathlib import Path

is_auth = 'auth' in sys.argv and 'status' in sys.argv
token = os.environ.get('CLAUDE_CODE_OAUTH_TOKEN')
expected = 'fixture-' + 'boom-grant'
folder = os.environ.get('CLAUDE_CONFIG_DIR')
contaminated = any(k in os.environ for k in ('ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_USER_EMAIL',
                                             'CLAUDE_CODE_OAUTH_REFRESH_TOKEN'))
if is_auth:
    if os.environ.get('WRITER_MONTHLY') and token is None:
        print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty',
                          'email': 'a@example.invalid', 'subscriptionType': 'max'}))
    else:
        print(json.dumps({'loggedIn': bool(token), 'authMethod': 'oauth_token', 'apiProvider': 'firstParty'}))
else:
    prompt = sys.stdin.read()
    print(json.dumps({'type': 'system', 'subtype': 'init', 'apiKeySource': 'none', 'tools': [], 'mcp_servers': []}))
    failed = bool(os.environ.get('WRITER_REFUSAL'))
    text = ('Raw refusal ' + expected if failed else
            '{"related":[1]}' if '### New question' in prompt else 'FOR: Built.\n\nTHE STORY SO FAR: Stable.\n\nSTATUS: Ready.')
    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': failed, 'result': text}))
with Path(os.environ['FIXTURE_OBSERVATIONS']).open('a') as out:
    out.write(json.dumps({'auth': is_auth, 'exact': token == expected, 'stored': token is None,
                          'canonical': folder is None, 'clean': not contaminated,
                          'argv_clean': all(expected not in arg for arg in sys.argv)}) + '\n')
''')
    cli.chmod(0o700)
    monkeypatch.setattr(native, "CLI", str(cli))
    monkeypatch.setattr(native, "WORKDIR", tmp_path / "writer")
    monkeypatch.setenv("FIXTURE_OBSERVATIONS", str(calls))
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "ambient-not-the-capture")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/not-a-native-folder")
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USER_EMAIL", "CLAUDE_CODE_OAUTH_REFRESH_TOKEN"):
        monkeypatch.setenv(key, "ambient-not-the-capture")
    rows, observations = [], []
    def monthly_unavailable(label):
        raise oc_backend.SeatError("no enrolled native Max login currently holds " + label)
    def no_provider(*a, **kw):
        pytest.fail("the lapsed meter should not use a provider or renewal transport")
    account_usage = oc_usage.account_usage
    def read_meter(label, **kwargs):
        observations.append((label, kwargs.get("credential_binding")))
        return account_usage(label, fetch=no_provider, **kwargs)
    monkeypatch.setattr(oc_usage, "account_usage", read_meter)
    monkeypatch.setattr(oc_usage, "claude_usage", no_provider)
    monkeypatch.setattr(oc_usage, "CLAUDE_CACHE_DIR", tmp_path / "meter")
    monkeypatch.setattr(oc_backend, "account_for_label", monthly_unavailable)
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: SimpleNamespace(call=lambda *a, **kw: list(rows)))
    monkeypatch.setattr(oc_backend, "load_settings", lambda: {"claude_quota_seven_day": .97})
    monkeypatch.setattr(accounts, "login_rows", lambda: [{"label": "personal", "login": {"state": "expired"}}])
    monkeypatch.setattr(oc_backend, "selected_account", lambda: pytest.fail("no selection read at quota"))
    def selected_rows():
        return [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
    return SimpleNamespace(accounts=accounts, annual_enrollment=annual_enrollment, backend=oc_backend, native=native,
                           rows=rows, observations=observations, calls=selected_rows, work=work, canary=private_input,
                           binding={"mode": "annual_oauth", "label": "personal", "revision": enrolled["revision"]})


def test_standing_writer_keeps_admitted_enrollment_across_real_replacement(cache, sealed_native, monkeypatch):
    fixture = sealed_native
    wait = []
    real_slot = R.writer_slot
    @contextmanager
    def replace_in_slot(root, **kwargs):
        # This is after the early quota read and before the actual Popen. The lock is free for a real switch.
        assert fixture.observations == [("personal", fixture.binding)]
        with fixture.accounts.transition_lock(), fixture.accounts.selector_lock():
            fixture.annual_enrollment._store("personal", "replacement-fixture")
            fixture.accounts._write(fixture.accounts.selector_path(),
                                    {"label": "work", "config_dir": str(fixture.work), "epoch": 2})
        wait.append(True)
        with real_slot(root, **kwargs):
            yield
    monkeypatch.setattr(R, "writer_slot", replace_in_slot)
    run = requested(cache, json_mode=True)
    answer = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, clock=lambda: 11000))
    assert answer["state"] == "ready" and wait == [True]
    stored = cache.load_entry(run["key"])
    assert stored["account"]["account"] == "personal"
    assert "weekly unknown" in answer["quota"]
    assert fixture.calls() == [{"auth": auth, "exact": True, "stored": False, "canonical": True, "clean": True,
                                "argv_clean": True} for auth in (True, False)]
    assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "ambient-not-the-capture"
    unrelated = subprocess.run([sys.executable, "-c", "import os; print(os.environ['CLAUDE_CODE_OAUTH_TOKEN'])"],
                               check=True, capture_output=True, text=True)
    assert unrelated.stdout.strip() == "ambient-not-the-capture"
    for public in (answer, stored):
        published = json.dumps(public)
        assert fixture.canary not in published and fixture.binding["revision"] not in published


@pytest.mark.parametrize("shape", ["fresh_week", "fresh_provider_refusal", "paid_allowed", "foreign_revision",
                                   "foreign_generation", "foreign_account", "stale"])
def test_standing_quota_uses_only_current_bound_frames(cache, sealed_native, shape):
    fixture = sealed_native
    now = time.time()
    account = {"label": "personal", "epoch": 1, "identity": "routing-fixture"}
    info = {"status": "rejected" if shape == "fresh_provider_refusal" else "allowed_warning",
            "rateLimitType": "seven_day", "resetsAt": now + 40000,
            "unifiedWindows": {"seven_day": {"utilization": .97, "resetsAt": now + 40000}},
            "overageStatus": "allowed"}  # A paid flag must not erase an explicit current rejection.
    if shape != "paid_allowed" and shape != "fresh_provider_refusal":
        info.pop("overageStatus")
    fixture.rows.append({"execution_id": "cc-fixture", "generation": 2, "account": account,
                         "credential_binding": {**fixture.binding, **({"revision": "f" * 32}
                                                if shape == "foreign_revision" else {})},
                         "last_rate_limit_account": {**account, **({"epoch": 2} if shape == "foreign_account" else {})},
                         "last_rate_limit_generation": 1 if shape == "foreign_generation" else 2,
                         "last_rate_limit_info": info, "last_rate_limit_at": now - (420 if shape == "stale" else 1),
                         "last_rate_limit_cursor": "fixture:1"})
    run = requested(cache, json_mode=True)
    answer = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, clock=lambda: 11000))
    assert fixture.observations == [("personal", fixture.binding)]
    if shape in ("fresh_week", "fresh_provider_refusal"):
        assert answer["state"] == "failed" and answer["quotaRefused"]
        assert cache.load_entry(run["key"])["attempt"]["quotaRefused"]
        assert fixture.calls() == []
    else:
        assert answer["state"] == "ready"
        assert len(fixture.calls()) == 2
        assert ("weekly unknown" in answer["quota"]) is (shape != "paid_allowed")


def test_standing_monthly_fallback_checks_and_spawns_the_verified_stored_route(cache, sealed_native, monkeypatch):
    fixture = sealed_native
    fixture.annual_enrollment._record_path("personal").unlink()
    monkeypatch.setenv("WRITER_MONTHLY", "1")
    metered = []
    def stored_meter(records, *, account, credential_binding, include_extra_usage):
        assert fixture.calls() and fixture.calls()[0]["stored"], "native verification precedes quota"
        metered.append((account["label"], account["config_dir"], credential_binding))
        return {"windows": {}}
    monkeypatch.setattr(fixture.backend, "quota_snapshot", stored_meter)
    run = requested(cache, json_mode=True)
    answer = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, clock=lambda: 11000))
    assert answer["state"] == "ready"
    assert metered == [("personal", None, {"mode": "stored_oauth", "label": "personal", "revision": None})]
    assert all(event["stored"] and event["canonical"] for event in fixture.calls())


def test_foreground_combiner_uses_fresh_capture_only_for_eligible_comparison(cache, sealed_native, monkeypatch):
    fixture = sealed_native
    key, _ = seed(cache, hint="Which test failed?", mode="tools")
    hint = "What fixed it?"
    chosen = R.follow_up(cache, hint)
    assert chosen["related"] == [key]
    assert [r["auth"] for r in fixture.calls()] == [True, False]
    assert all(r["exact"] for r in fixture.calls())
    assert R.follow_up(cache, hint)["related"] == [key]
    assert len(fixture.calls()) == 2
    monkeypatch.setenv("WRITER_REFUSAL", "1")
    other = "And what broke it?"
    failed = R.follow_up(cache, other)
    assert failed["related"] == [] and failed["error"] == "Claude Code did not complete the call"
    assert cache.load_thread(C.account_key(PROGRAM, other) + "|tools") is None
    assert len(fixture.calls()) == 4 and fixture.observations == []


def test_standing_owner_loss_and_retained_generation_do_not_capture_again(cache, sealed_native):
    fixture = sealed_native
    run = requested(cache, json_mode=True)
    R._save_run(cache, run, state="summarizing")
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, clock=lambda: 11000))
    assert result["state"] == "failed" and "not replayed" in result["error"]
    run = requested(cache, refresh=True, json_mode=True)
    path = cache.scratch / run["runId"]
    path.mkdir(parents=True, exist_ok=True)
    R._save_run(cache, run, state="summarizing", scratch=str(path))
    draft_path, draft_sha = R._write_draft(path, account(11001), bundle(), None, None)
    R._save_run(cache, run, state="summarizing", scratch=str(path),
                generation_path=draft_path, generation_sha256=draft_sha)
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, clock=lambda: 11001))
    assert result["state"] == "ready"
    assert fixture.calls() == [] and fixture.observations == []


def test_standing_no_op_probe_does_not_capture_a_route(cache, monkeypatch):
    seed(cache, at=9800)
    def unexpected():
        pytest.fail("a no-op packet must not capture or meter a writer route")
    monkeypatch.setattr(S._writer(), "capture_route", unexpected)
    run = R.request(cache, key=C.account_key(PROGRAM, None), configuration=CONFIG, row=row_data(), now=11000,
                    check_unknown=True, json_mode=True,
                    start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert run["kind"] == "probe"
    async def unchanged(*a, **kw):
        return bundle(changed=False)
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=unchanged, clock=lambda: 11000))
    assert result["state"] == "ready" and result["noGeneration"]


def run_owner(cache, run, *, wf=None, **kw):
    return asyncio.run(R.owner(cache, run["runId"], wf=wf or WF(), gather=gather, writer=lambda *a, **k: account(11000),
                                quota=lambda: (None, "Fixture quota"), clock=lambda: 11000, **kw))


@pytest.mark.parametrize("entry_point", ["owner", "standalone"])
def test_complete_large_sse_inventory_uses_existing_http_transport(cache, monkeypatch, entry_point):
    """Exercise real HTTP framing and production client selection above the SDK's 1 MiB limit."""
    import oc_common
    import oc_view
    from test_workflowy_invocation import Peer, serving

    rows, _ = program(2)
    body = "Whole chronological report, including its continuation.\n" * 24000
    rows[-1]["note"] = body + "\nThe newest report ends here.\n"
    payload = scry(rows)
    assert len(json.dumps(payload).encode("utf-8")) > 1024 * 1024
    peer = Peer(sse=True)
    # The root's live-only scry, then its metadata-only archive-inclusive peek (nothing archived under it).
    peer.reader = lambda request: (payload if request["params"]["arguments"]["verb"] == "scry" else
                                   {"success": True, "rows": [{"uuid": row["id"], "parent_id": row["parent_id"],
                                                               "name": row["name"]} for row in rows[1:]]})
    monkeypatch.setattr(oc_view, "_token", lambda: "synthetic-only-no-credentials")
    original_post = oc_common.WorkflowyHTTP._post
    fresh_posts = []

    def fresh_post(client, body):
        # A long research/writer wait can outlive the daemon's keep-alive.
        # Check production client selection without sleeping through that wait.
        assert client._http.sock is None
        fresh_posts.append(body["method"])
        return original_post(client, body)

    monkeypatch.setattr(oc_common.WorkflowyHTTP, "_post", fresh_post)
    # This is a transport check: keep the large packet on the direct route.
    monkeypatch.setattr(C, "BUDGET_TOKENS", 10 ** 9)
    with serving(peer) as url:
        monkeypatch.setattr(oc_common, "_mcp_url", lambda: url)
        monkeypatch.setattr(oc_view, "_mcp_url", lambda: url)

        async def collect():
            if entry_point == "standalone":
                return await T.gather_program("[ap:PROG01]", current={"text": "", "messages": [], "errors": []})
            run = requested(cache, json_mode=True)
            result = await R.owner(cache, run["runId"], writer=lambda *a, **k: account(11000),
                                   quota=lambda: (None, "Fixture quota"), clock=lambda: 11000)
            assert result["state"] == "ready", result.get("error")
            assert result["localPublished"]
            return cache.load_gathering()

        gathered = asyncio.run(asyncio.wait_for(collect(), timeout=5))

    assert gathered["coverage"]["status"] == "complete"
    assert body in gathered["text"]
    assert "The newest report ends here." in gathered["text"]
    assert len(peer.requests) == 2  # The scry and the peek: no parse-loss recovery loop or per-report rereads.
    assert fresh_posts[:3] == ["initialize", "notifications/initialized", "tools/call"]
    handle = "[ap:PROG01]" if entry_point == "standalone" else HANDLE
    assert peer.effects == [("node", "scry", {"root_handle": handle, "size_limit": 0, "allow_anchor_dock": True,
                                              "include_archives": False}),
                            ("anchor", "dock.peek", {"dock_handle": handle, "recursive": True, "descend_policy": "all",
                                                     "include_completed": True, "include_archives": True,
                                                     "detail": "full"})]
    assert "Archived subtrees" not in gathered["text"]


def test_a_lost_workflowy_reply_is_on_the_receipt_and_under_the_running_build(cache):
    """Dan's headless rule: silence is logged, never acted on. Each lost reply the owner's client re-sends lands on the
    receipt (readRetries, the newest READ_RETRIES_KEPT) and under a running build in oc.sh view; none, no key."""
    run = requested(cache, json_mode=True)
    wf = R._watch_replies(SimpleNamespace(), cache, run)
    event = {"call": "node scry", "handle": HANDLE, "attempt": 1, "sentAt": 10_000.0, "lostAt": 13_600.0,
             "error": "timed out"}
    wf.on_lost_reply(event)
    assert cache.load_run(run["runId"])["readRetries"] == [event]
    for attempt in range(2, R.READ_RETRIES_KEPT + 3):
        wf.on_lost_reply({**event, "attempt": attempt})
    stored = cache.load_run(run["runId"])
    assert [retry["attempt"] for retry in stored["readRetries"]] == list(range(3, R.READ_RETRIES_KEPT + 3))
    gathering = {**stored, "state": "gathering"}
    assert R.update_wire(gathering)["readRetries"][-1]["sentAt"] == 10_000_000
    assert "readRetries" not in R.update_wire({**gathering, "readRetries": []})
    from oc_view_now import clock as wall
    lines = S.summary_lines({"status": "unavailable", "error": "No account is available yet.", "update": gathering})
    head = next(index for index, line in enumerate(lines) if line.startswith("↻ Account update"))
    assert lines[head + 1:head + 5] == [
        f"   ⚠️ {R.READ_RETRIES_KEPT} Workflowy replies lost and re-sent (no answer within the client's socket timeout); "
        "newest last:",
        *(f"      node scry {HANDLE} · attempt {attempt} · sent {wall(10_000_000)} · lost {wall(13_600_000)}"
          for attempt in range(R.READ_RETRIES_KEPT, R.READ_RETRIES_KEPT + 3))]
    finished = S.summary_lines({"status": "unavailable", "error": "x", "update": {**stored, "state": "ready"}})
    assert not any("Workflowy repl" in line for line in finished)


def test_cache_display_precedes_quota_gather_and_writer(cache, monkeypatch):
    key, entry = seed(cache)
    monkeypatch.setattr(S, "quota_check", lambda: (_ for _ in ()).throw(AssertionError("No foreground quota admission")))
    monkeypatch.setattr(T, "gather_program", lambda *a, **k: (_ for _ in ()).throw(AssertionError("No foreground body read")))
    live = {"asOf": 10000, "since": 6400, "text": "Within the last hour: newest native words.", "messages": []}
    result = R.observe(row(), window(), model=CONFIG["model"], effort="high", cache=cache, now=10000,
                       json_mode=True, live_reader=lambda *a, **k: live, probe={"changed": False},
                       start=lambda *a: (_ for _ in ()).throw(AssertionError("A fresh hit starts no owner")))
    assert result["status"] == "ready" and result["at"] == 9000 and result["cached"]
    assert result["text"].count(live["text"]) == 1
    assert cache.load_entry(key)["account"] == entry["account"]
    assert result["update"] is None


def test_cross_focus_fallback_and_cold_response_are_truthful(cache):
    seed(cache)
    live = {"asOf": 10000, "since": 6400, "text": "Live words", "messages": []}
    result = R.observe(row(), window(), model=CONFIG["model"], effort="high", hint="A question",
                       cache=cache, now=10000, json_mode=True, live_reader=lambda *a, **k: live,
                       start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert result["status"] == "ready" and "Showing the standing account; the tool answer to this question is not ready yet." in result["text"]
    assert result["cache"]["displayed"] == {"mode": "summary", "hint": None} and not result["cache"]["focusMatched"]
    assert result["at"] == 9000 and result["update"]["kind"] == "focus" and result["update"]["mode"] == "tools"
    other = C.Cache(OTHER_PROGRAM, root=cache.root, scratch=cache.scratch)
    cold = R.observe(row(), window(), model=CONFIG["model"], effort="high", cache=other, now=10000, json_mode=True,
                     live_reader=lambda *a, **k: live, start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    wire = S.summary_wire(cold)
    assert wire["status"] == "skipped" and wire["text"] is None and wire["at"] is None
    assert wire["live"]["text"] == "Live words" and wire["update"]["result"] is None


def test_coalesce_same_key_configuration_and_full_owed(cache):
    first = requested(cache)
    joined = R.request(cache, key=first["key"], configuration=CONFIG, row=row_data(), now=10001,
                       start=lambda *a: (_ for _ in ()).throw(AssertionError("No duplicate owner")))
    assert joined["runId"] == first["runId"]
    R._save_run(cache, first, state="summarizing", kind="delta")
    joined = R.request(cache, key=first["key"], configuration=CONFIG, row=row_data(), refresh=True, now=10002)
    assert joined["fullOwed"] and joined["kind"] == "delta"
    different = R.request(cache, key=first["key"], configuration={**CONFIG, "effort": "medium"}, row=row_data(), now=10003,
                          start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert different["runId"] != first["runId"]


def test_ordinary_json_owner_never_writes_workflowy_and_packet_survives(cache):
    run = requested(cache, json_mode=True)
    wf = WF()
    result = run_owner(cache, run, wf=wf)
    assert result["state"] == "ready" and result["localPublished"] and not wf.calls
    entry = cache.load_entry(run["key"])
    assert entry["account"]["text"] == account()["text"]
    assert entry["compactText"] is None and not (cache.scratch / run["runId"]).exists()
    assert cache.load_gathering()["text"] == bundle()["text"]
    assert R.update_wire({**result, "markers": ["[ap:TEXTWT]"]}, json_mode=True)["result"] is None
    assert R.update_wire({**result, "markers": ["[ap:TEXTWT]"]}, json_mode=True)["doorbell"] is None


def test_text_marker_is_stub_only_and_completion_warning_is_not_account_failure(cache):
    run = requested(cache)
    run = R.attach_marker(cache, run, capture=lambda: "[ap:WAITAP]")
    wf = WF(fail="complete")
    result = run_owner(cache, run, wf=wf)
    assert result["state"] == "ready" and cache.load_entry(run["key"])["account"]["text"]
    assert [(f, v) for f, v, _, _ in wf.calls] == [("node", "complete")]
    assert "completion unconfirmed" in result["warning"] and result["error"] is None
    assert not any("text_file" in p for _, _, p, _ in wf.calls)


def test_marker_capture_failure_does_not_stop_local_run(cache):
    run = requested(cache, json_mode=True)
    marked = R.attach_marker(cache, run, capture=lambda: (_ for _ in ()).throw(RuntimeError("Fixture no writes")))
    assert not marked["markers"] and "unavailable" in marked["warning"]
    assert run_owner(cache, run)["state"] == "ready"


@pytest.mark.parametrize("cold", [True, False])
def test_failed_and_quota_attempts_preserve_success_and_wait_an_hour(cache, cold):
    key, before = (None, None) if cold else seed(cache, at=1000)
    run = requested(cache, json_mode=True)
    wf = WF()
    result = asyncio.run(R.owner(cache, run["runId"], wf=wf, gather=gather, quota=lambda: ("Fixture exhausted quota", "quota"), clock=lambda: 11000))
    assert result["state"] == "failed" and result["nextAutomaticAt"] == 14600
    saved = cache.load_entry(run["key"])
    if before:
        assert saved["account"] == before["account"] and saved["cut"] == before["cut"]
        assert saved["deltaCount"] == before["deltaCount"] and saved["lastFullAt"] == before["lastFullAt"]
    calls = []
    same = R.request(cache, key=run["key"], configuration={**CONFIG, "effort": "medium"}, row=row_data(), now=11001,
                     probe={"purposeChanged": True}, start=lambda *a: calls.append(a))
    assert not calls and same["runId"] == run["runId"]
    retried = R.request(cache, key=run["key"], configuration=CONFIG, row=row_data(), now=11002, refresh=True,
                        start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert retried["runId"] != run["runId"] and retried["regather"]
    assert not wf.calls


def test_unknown_probe_is_metadata_only_and_never_spends_on_unchanged_records(cache, monkeypatch):
    key, before = seed(cache)
    run = R.request(cache, key=key, configuration=CONFIG, row=row_data(), now=10000,
                    check_unknown=True, json_mode=True, start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert run["kind"] == "probe"
    async def no_bodies(*a, **kw):
        raise AssertionError("A metadata hit must not collect source bodies")
    no_bodies.__module__ = "oc_view_story"
    async def metadata(*a, **kw):
        return {"changed": False, "purposeChanged": False, "inventory": [], "coverage": {}}
    monkeypatch.setattr(T, "probe_program", metadata)
    monkeypatch.setattr(R, "_purpose_probe", lambda *a: asyncio.sleep(0, result=False))
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=no_bodies,
                                quota=lambda: (_ for _ in ()).throw(AssertionError("No admission on a hit")), clock=lambda: 10001))
    assert result["state"] == "ready" and result["noGeneration"]
    assert cache.load_entry(key)["account"] == before["account"]


def test_standing_probe_returns_small_metadata_delta_inside_generation_hour(cache, monkeypatch):
    cut = {"nodes": {"one": {"modifiedAt": 8900}}}
    key, before = seed(cache, cut=cut, build={"runId": "base"})
    cache.save_run("base", {"runId": "base", "key": key, "state": "ready", "startedAt": 8950})
    observe = dict(model=CONFIG["model"], effort=CONFIG["effort"], json_mode=True, cache=cache, now=10000,
                   live_reader=lambda *a, **kw: {"text": "Native messages remain here."})
    shown = R.observe(row(), window(), **observe, start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert shown["cache"]["focusMatched"] and shown["text"].startswith("Cached standing account; checking")
    run_id = shown["update"]["runId"]
    revised = {"id": "one", "handle": "[ap:REPORT]", "title": "Same-size report edit", "modifiedAt": 9900,
               "change": None, "programRecord": True, "observed": True}
    other = {**revised, "id": "outside", "handle": "[ap:EXTRNL]", "programRecord": False, "change": True}
    old = {**revised, "id": "registry", "handle": "[ap:OLDFIX]", "modifiedAt": 5000, "change": True}
    new = [{**revised, "id": str(n), "handle": f"[ap:LEG00{n}]", "title": f"New leg {n}", "modifiedAt": 9800 - n,
            "change": True} for n in range(5)]
    new[3]["modifiedAt"], new[4]["modifiedAt"] = 8990, 8980  # both arrived before the previous writer finished

    async def metadata(*a, **kw):
        return {"changed": True, "purposeChanged": False, "inventory": [old, other, *new, revised]}

    async def no_bodies(*a, **kw):
        pytest.fail("The successful-generation hour holds ordinary record changes")

    no_bodies.__module__ = "oc_view_story"
    monkeypatch.setattr(T, "probe_program", metadata)
    monkeypatch.setattr(R, "_purpose_probe", lambda *a: asyncio.sleep(0, result=False))
    result = asyncio.run(R.owner(cache, run_id, wf=WF(), gather=no_bodies,
                                quota=lambda: pytest.fail("No writer admission on a held update"), clock=lambda: 10001))
    assert result["state"] == "ready" and result["noGeneration"] and result["nextAutomaticAt"] == 12600
    monkeypatch.setattr(R, "request", lambda *a, **kw: pytest.fail("Collection must not launch another check"))
    shown = R.observe(row(), window(), **observe, collected={PROGRAM: run_id})
    assert shown["at"] == before["account"]["at"] and shown["update"]["runId"] == run_id
    assert "**New or revised records to check** (metadata only):\n- [ap:REPORT] · Same-size report edit" in shown["text"]
    assert "1 more candidate records" in shown["text"]
    assert "[ap:LEG003]" in shown["text"] and "[ap:LEG004]" not in shown["text"]
    assert "[ap:EXTRNL]" not in shown["text"] and "[ap:OLDFIX]" not in shown["text"]
    assert "Native messages remain here." in shown["text"]
    assert cache.load_entry(key)["cut"] == cut and cache.load_entry(key)["account"] == before["account"]


def sized_bundle(characters, **extra):
    value = bundle()
    value.update(text="Whole report. " + "x" * characters, **extra)
    return value


def selection(sections, size):
    """A rendered gatherer selection shaped like render_manifest's result."""
    rows, parts = [], []
    for order in range(1, sections + 1):
        body = f"Section {order} " + "y" * size
        rows.append({"order": order, "kind": "ap", "locator": f"[ap:SRC{order:03d}]", "status": "rendered",
                     "characters": len(body), **({"orientation": True} if order == 1 else {})})
        parts.append(["ap", f"[ap:SRC{order:03d}]", body, ""])
    import oc_pack
    return {"text": oc_pack.compose("Boom research", parts, "Selected."), "items": rows, "sections": parts,
            "name": "Boom research", "opening": "Selected.", "coverage": {"status": "complete"},
            "sessionId": "ses_gatherer", "usage": {}}


def test_small_packet_goes_direct_with_the_whole_packet(cache):
    run = requested(cache, json_mode=True)
    prompts = []
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=lambda *a, **k: asyncio.sleep(0, result=sized_bundle(220_000)),
                                 researcher=lambda *a, **k: (_ for _ in ()).throw(AssertionError("No gatherer under the budget")),
                                 writer=lambda prompt, *a, **k: prompts.append(prompt) or account(11000),
                                 quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "ready" and (result["route"], result["kind"]) == ("direct", "full")
    assert "x" * 220_000 in prompts[0] and result["plan"]["estimatedTokens"] <= C.BUDGET_TOKENS
    entry = cache.load_entry(run["key"])
    assert entry["build"]["route"] == "direct" and entry["build"]["actualTokens"] == 10
    assert entry["build"]["estimatedTokens"] == result["plan"]["estimatedTokens"]


@pytest.mark.parametrize("trimmed", [False, True], ids=["trim-fails-drops", "trim-turn-fits"])
def test_huge_packet_routes_to_the_gatherer_and_the_writer_never_exceeds_the_ceiling(cache, monkeypatch, trimmed):
    import oc_view_research
    monkeypatch.setattr(R, "result_parent", lambda *a: asyncio.sleep(0, result="[ap:MGRDOC]"))
    trims = []
    async def trim(run, bundle, *, target_characters, **kw):
        trims.append(target_characters)
        if not trimmed:
            raise RuntimeError("Fixture: the gatherer could not take the trim turn")
        return selection(4, 200_000)
    monkeypatch.setattr(oc_view_research, "trim_research", trim)
    run = requested(cache, json_mode=True)
    prompts, gathered = [], []
    async def gatherer(run, packet, *, base=None, **kw):
        gathered.append((run["kind"], base))
        return selection(10, 200_000)  # about 909K Opus tokens: over the ceiling
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=lambda *a, **k: asyncio.sleep(0, result=sized_bundle(3_500_000)),
                                 researcher=gatherer, writer=lambda prompt, *a, **k: prompts.append(prompt) or account(11000),
                                 quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "ready", result.get("error")
    assert (result["route"], result["kind"]) == ("gathered", "full") and gathered == [("full", None)]
    assert result["plan"]["estimatedTokens"] > C.BUDGET_TOKENS and len(trims) == 1
    assert len(prompts) == 1 and C.opus_tokens(prompts[0]) <= C.CEILING_TOKENS
    assert "x" * 10_000 not in prompts[0]  # the deterministic packet never reaches the writer whole
    ceiling = result["ceiling"]
    if trimmed:
        assert ceiling["trim"]["characters"] and not ceiling["dropped"]
    else:
        assert "error" in ceiling["trim"] and ceiling["dropped"]
        assert "Section 1 " in prompts[0]  # orientation is never dropped
        assert "Dropped to fit the writer's ceiling" in prompts[0]
    stored = cache.load_gathering()
    assert stored["mode"] == "deterministic" and "x" * 3_500_000 in stored["text"]


def legacy_question_receipt(cache, hint, **extra):
    """A sealed question's receipt as request wrote it before every question became a tool question."""
    key = C.account_key(PROGRAM, hint)
    run = {"schema_version": 1, "runId": "f" * 32, "program": PROGRAM, "target": HANDLE, "title": "Meaningful program",
           "key": key, "hint": hint, "mode": "summary", "configuration": CONFIG, "kind": "focus", "regather": False,
           "reason": "The requested account is missing.", "refresh": False, "state": "launching", "row": row_data(),
           "startedAt": 10000, "finishedAt": None, "result": None, "markers": [], "sessionId": None, "usage": {},
           "error": None, "nextAutomaticAt": None, "json": True, "researchAgent": None, "previousAt": None, **extra}
    cache.save_run(run["runId"], run)
    return run


def test_a_sealed_question_is_never_requested_and_a_receipt_left_from_before_is_never_generated(cache):
    """[ap:UZA2ED] §4: request and _execute never start a sealed build for a question; an answer such a build had
    already generated is still published (old ordinary answers stay readable)."""
    standing_key, standing = seed(cache)
    hint = "What happened in the program's first week?"
    with pytest.raises(ValueError, match="tool mode"):
        requested(cache, hint=hint, json_mode=True)
    assert not [row for row in cache.runs() if row["state"] not in ("ready", "failed", "cancelled")]
    run = legacy_question_receipt(cache, hint)
    writes, gathers = [], []

    async def gather(*a, **kw):
        gathers.append(kw)
        return bundle()
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, writer=lambda *a, **k: writes.append(a)
                                 or account(11000), quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "failed" and "tool mode" in result["error"] and not writes and not gathers
    assert cache.load_entry(run["key"])["attempt"]["state"] == "failed" and not cache.load_entry(run["key"]).get("account")
    assert cache.load_entry(standing_key)["account"] == standing["account"]


def test_the_standing_account_s_due_update_over_budget_is_still_a_delta_on_its_previous_account(cache, monkeypatch):
    monkeypatch.setattr(R, "result_parent", lambda *a: asyncio.sleep(0, result="[ap:MGRDOC]"))
    standing_key, standing = seed(cache, at=5000, lastFullAt=5000)
    run = requested(cache, json_mode=True, probe={"changed": True})
    assert (run["key"], run["kind"]) == (standing_key, "delta")
    seen, bases, prompts = [], [], []
    async def gather(*a, changes_cut=None, **kw):
        seen.append(changes_cut)
        return sized_bundle(900_000, changes={"text": "Only the new report.", "items": [{"id": "one"}],
                                              "cut": {"nodes": {}}, "coverage": {"status": "complete"}})
    async def gatherer(run, packet, *, base=None, **kw):
        bases.append(base)
        assert packet["changes"]["text"] == "Only the new report."
        return selection(3, 1_000)
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, researcher=gatherer,
                                 writer=lambda prompt, *a, **k: prompts.append(prompt) or account(11000),
                                 quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "ready", result.get("error")
    assert (result["route"], result["kind"], result["baseKey"]) == ("gathered", "delta", standing_key)
    assert seen == [standing["cut"]] and bases[0]["account"] == standing["account"]
    assert standing["account"]["text"] in prompts[0] and "Prior model-written base account" in prompts[0]
    entry = cache.load_entry(standing_key)
    assert entry["deltaCount"] == 1 and entry["lastFullAt"] == 5000
    assert entry["build"]["base"] == {"key": standing_key, "at": 5000}


@pytest.mark.parametrize("size, route", [(40_000, "direct"), (60_000, "gathered")])
def test_every_leg_result_is_in_the_one_measured_total_and_a_direct_writer_reads_them_all(cache, monkeypatch, size, route):
    """Twelve leg Results pass the old soft target (about 400K characters here): each is in the packet whole and
    counted in the measured direct prompt, which routes past the 300K budget only because of them."""
    monkeypatch.setattr(R, "result_parent", lambda *a: asyncio.sleep(0, result="[ap:MGRDOC]"))
    rows, _ = program(3)
    for number in range(12):
        rows.append(node(300 + number, f"LEG{number:03d}", f"RESULT · Leg {number + 1} · conductor -{number // 4 + 1:03d}",
                         f"Prompt {number}.\n\n## Result\nLEG RESULT {number} " + "r" * size + f" END {number}\n",
                         tags=["prog-result"], created=NOW - 4000 + number))

    async def gather(target, *, wf, **kw):
        return await T.gather_program(target, wf=FakeWF(rows), **kw)
    packets, prompts = [], []

    async def gatherer(run, packet, *, base=None, **kw):
        packets.append(packet)
        return selection(3, 1_000)
    run = requested(cache, json_mode=True)
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, researcher=gatherer,
                                 writer=lambda prompt, *a, **k: prompts.append(prompt) or account(11000),
                                 quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "ready", result.get("error")
    assert result["route"] == route and result["plan"]["estimatedTokens"] > C.opus_tokens(12 * size)
    stored = cache.load_gathering()
    assert [leg["status"] for leg in stored["legs"]] == ["result"] * 12
    assert all(f"LEG RESULT {number} " + "r" * size + f" END {number}\n" in stored["text"] for number in range(12))
    if route == "direct":
        assert all(f"LEG RESULT {number} " + "r" * size + f" END {number}\n" in prompts[0] for number in range(12))
        assert not packets
    else:
        assert result["plan"]["estimatedTokens"] > C.BUDGET_TOKENS and len(packets[0]["legs"]) == 12


@pytest.mark.parametrize("size, route", [(40_000, "direct"), (60_000, "gathered")])
def test_every_final_is_in_the_one_measured_total_and_a_direct_writer_reads_them_all(cache, monkeypatch, size, route):
    """Twelve consolidators' FINALs (untagged, their titles naming no "Unit N") pass the old soft target: each is in
    the packet whole and counted in the measured direct prompt, which routes past the 300K budget only because of them;
    over it the gatherer's packet lists every one."""
    monkeypatch.setattr(R, "result_parent", lambda *a: asyncio.sleep(0, result="[ap:MGRDOC]"))
    rows, _ = program(3)
    for number in range(12):
        rows.append(node(300 + number, f"FIN{number:03d}", f"⚖️ CONSOLIDATION · accepted · FINAL · covers U{number:02d} · "
                         "rev 1 · SYNTHESIZE", f"FINAL {number} " + "f" * size + f" END {number}\n", created=NOW - 4000 + number))

    async def gather(target, *, wf, **kw):
        return await T.gather_program(target, wf=FakeWF(rows), **kw)
    packets, prompts = [], []

    async def gatherer(run, packet, *, base=None, **kw):
        packets.append(packet)
        return selection(3, 1_000)
    run = requested(cache, json_mode=True)
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, researcher=gatherer,
                                 writer=lambda prompt, *a, **k: prompts.append(prompt) or account(11000),
                                 quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "ready", result.get("error")
    assert result["route"] == route and result["plan"]["estimatedTokens"] > C.opus_tokens(12 * size)
    stored = cache.load_gathering()
    assert [final["kind"] for final in stored["consolidations"]] == ["FINAL"] * 12
    assert all(f"FINAL {number} " + "f" * size + f" END {number}\n" in stored["text"] for number in range(12))
    if route == "direct":
        assert all(f"FINAL {number} " + "f" * size + f" END {number}\n" in prompts[0] for number in range(12))
        assert not packets
    else:
        assert result["plan"]["estimatedTokens"] > C.BUDGET_TOKENS and len(packets[0]["consolidations"]) == 12


def picks(*related, base=None):
    """A fake selector's reply, as combine_questions returns it ([ap:NO3P6I] §1.7): {base, related}."""
    return {"base": base, "related": list(related)}


def observe_question(cache, hint, *, combiner, now=10000):
    """A question as the command asks it now: no `tools` given, and still a tool question ([ap:UZA2ED] §4)."""
    return R.observe(row(), window(), model=CONFIG["model"], effort="high", hint=hint, cache=cache, now=now,
                     json_mode=True, live_reader=lambda *a, **k: {"text": "", "messages": []},
                     start=lambda *a: (os.getpid(), R.process_start(os.getpid())), combiner=combiner)


def build_question(cache, observed, *, packet=None):
    """One tool build of an observed question, with fake gatherer, index and answering agent (tools_env)."""
    build = ToolBuild(packet or tool_packet(500), handoff_render(()))
    result = build.owner(cache, observed["update"])
    assert result["state"] == "ready", result.get("error")
    assert not build.writes  # the sealed writer never sees a question
    return result, build.prompts[0]


def test_zero_related_gives_the_question_its_own_tool_key_and_the_decision_rides_on_the_run(cache):
    hint = "What is the program's status?"
    seed(cache)
    seed(cache, hint="What happened in leg 2?", at=9100)
    calls = []
    observed = observe_question(cache, hint, combiner=lambda *a, **k: calls.append(a) or picks())
    run = observed["update"]
    assert len(calls) == 1 and run["key"] == C.account_key(PROGRAM, hint, tools=True) != C.account_key(PROGRAM, hint)
    assert (run["mode"], run["configuration"], run["tools"]) == ("tools", TOOL_CONFIG, C.tool_numbers(None))
    # Nothing picked, but the tool decision rides on the run: its safety net is the gatherer's.
    assert run["thread"]["selected"] == [] and run["thread"]["selectedBy"] == "combiner"
    # The decision is kept: asking again over the same earlier questions makes no call.
    again = observe_question(cache, hint, combiner=lambda *a, **k: pytest.fail("decision reused"), now=10001)
    assert again["update"]["runId"] == run["runId"]


def test_related_selection_attaches_earlier_questions_and_answers_verbatim_in_order_and_changes_the_key(tools_env):
    cache = tools_env.cache
    seed(cache)
    seed(cache, hint="Unrelated: what did the proxy cost?", at=8800, account=account(8800, text="UNRELATED ANSWER."))
    one, _ = seed(cache, hint="What happened in leg 2?", at=9000, account=account(9000, text="Leg 2 failed its audit.\n\nDetails A."))
    two, _ = seed(cache, hint="Why did the audit fail?", at=9100, account=account(9100, text="The audit found a missing lock.\n\nDetails B."))
    seen = []
    def combiner(hint, candidates, model, **kw):
        seen.append([row["key"] for row in candidates])
        return picks(two, one)  # any order: attached oldest first
    hint = "Following up on that: who fixed the lock?"
    observed = observe_question(cache, hint, combiner=combiner)
    key = observed["update"]["key"]
    assert key == C.account_key(PROGRAM, hint, thread=[one, two], tools=True) != C.account_key(PROGRAM, hint, tools=True)
    assert observed["update"]["thread"]["related"] == [one, two] and len(seen[0]) == 3
    assert any("This question draws on 2 earlier question(s)" in note for note in observed["notes"])
    result, prompt = build_question(cache, observed)
    block = prompt.index(S.THREAD_HEAD)
    first, second = prompt.index('"What happened in leg 2?"'), prompt.index('"Why did the audit fail?"')
    assert block < first < second < prompt.index("## Dan's summary focus")
    assert "Leg 2 failed its audit.\n\nDetails A." in prompt and "The audit found a missing lock.\n\nDetails B." in prompt
    assert "UNRELATED ANSWER." not in prompt
    entry = cache.load_entry(key)
    assert [row["key"] for row in entry["thread"]["attached"]] == [one, two] and entry["thread"]["dropped"] == []
    # The displayed follow-up carries its thread, additively, in the JSON projection.
    shown = observe_question(cache, hint, combiner=lambda *a, **k: pytest.fail("decision reused"), now=11001)
    wire = S.summary_wire(shown)
    assert shown["cache"]["focusMatched"] and wire["thread"]["dropped"] == []
    assert [row["question"] for row in wire["thread"]["attached"]] == ["What happened in leg 2?", "Why did the audit fail?"]
    assert wire["thread"]["attached"][0] == {"key": one, "question": "What happened in leg 2?", "answeredAt": 9_000_000}
    assert {"status", "text", "at", "cached", "model", "effort", "seconds", "usage", "error", "build"} <= set(wire)
    assert any("follow-up, built with 2 earlier" in line for line in S.summary_lines(shown))


def test_the_same_follow_up_words_in_two_threads_get_two_keys(cache):
    seed(cache)
    first, _ = seed(cache, hint="What happened in leg 2?", at=9000)
    words = "Tell me more about that."
    thread_a = observe_question(cache, words, combiner=lambda hint, rows, *a, **k: picks(rows[-1]["key"]))
    second, _ = seed(cache, hint="What is the proxy's backoff?", at=9500)
    thread_b = observe_question(cache, words, combiner=lambda hint, rows, *a, **k: picks(rows[-1]["key"]), now=10100)
    a, b = thread_a["update"]["key"], thread_b["update"]["key"]
    assert a == C.account_key(PROGRAM, words, thread=[first], tools=True)
    assert b == C.account_key(PROGRAM, words, thread=[second], tools=True)
    assert len({a, b, C.account_key(PROGRAM, words, tools=True)}) == 3


def test_an_unavailable_selector_answers_the_question_on_its_own(cache):
    seed(cache)
    seed(cache, hint="What happened in leg 2?", at=9000)
    def broken(*a, **k):
        raise RuntimeError("Max quota exhausted")
    observed = observe_question(cache, "And why?", combiner=broken)
    assert observed["update"]["key"] == C.account_key(PROGRAM, "And why?", tools=True) and "thread" not in observed["update"]
    assert any("selector was unavailable (Max quota exhausted)" in note for note in observed["notes"])
    assert cache.load_thread(C.account_key(PROGRAM, "And why?") + "|tools") is None  # a failure is never kept


def observe_standalone(cache, hint, *, now=10000):
    return R.observe(row(), window(), model=CONFIG["model"], effort="high", hint=hint, cache=cache, now=now,
                     json_mode=True, live_reader=lambda *a, **k: {"text": "", "messages": []},
                     start=lambda *a: (os.getpid(), R.process_start(os.getpid())), standalone=True,
                     combiner=lambda *a, **k: pytest.fail("--standalone makes no selector call"))


def test_a_legacy_standalone_receipt_makes_no_selector_call_and_its_answer_joins_the_shared_history(tools_env):
    """Only a legacy --standalone receipt (on --wait-on) still carries the mark into observe: no selector call, its
    plain key. B1 (Dan: "no standalone mode"): its stored answer is an earlier question like any other."""
    cache = tools_env.cache
    seed(cache)
    dans, _ = seed(cache, hint="What happened in leg 2?", at=9000)
    hint = "Since the cutoff: every accepted result, each with its record."
    observed = observe_standalone(cache, hint)
    key = observed["update"]["key"]
    assert key == C.account_key(PROGRAM, hint, tools=True) and observed["update"]["standalone"] is True
    assert observed["update"]["mode"] == "tools"  # an agent's --standalone question is a tool question too
    assert "thread" not in observed["update"] and cache.load_thread(C.account_key(PROGRAM, hint) + "|tools") is None
    result, prompt = build_question(cache, observed)
    assert "Earlier questions" not in prompt and cache.load_entry(key)["standalone"] is True
    assert observe_standalone(cache, hint, now=11001)["cache"]["focusMatched"]  # a re-ask is a hit, still standalone
    assert cache.load_entry(key)["standalone"] is True
    offered = []
    def combiner(new, candidates, model, **kw):
        offered.append([row["key"] for row in candidates])
        return picks(*[row["key"] for row in candidates])  # attach everything it is offered
    later = observe_question(cache, "Following up on that: why?", combiner=combiner, now=11002)
    assert offered == [[dans, key]] and later["update"]["thread"]["related"] == [dans, key]


def test_a_standalone_account_stays_standalone_only_while_every_ask_was():
    run = {"runId": "r", "program": PROGRAM, "kind": "full", "hint": "Q", "mode": "summary",
           "configuration": CONFIG, "standalone": True}
    assert R._entry_after(run, None, account(), {})["standalone"] is True
    assert R._entry_after(run, {"account": account(), "standalone": True}, account(), {})["standalone"] is True
    assert "standalone" not in R._entry_after(run, {"account": account()}, account(), {})  # Dan's answer stays his
    assert "standalone" not in R._entry_after({**run, "standalone": False}, {"account": account(), "standalone": True},
                                              account(), {})


AUTHOR_SID = "cc-aaaaaaaa-1111-2222-3333-444444444444"


def as_caller(monkeypatch, runtime, session):
    """The calling conversation as request reads it (oc_doorbell.nearest_runtime, then that runtime's own variable)."""
    import oc_doorbell
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env, pid=None: runtime)
    for name in ("CC_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    if session:
        monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID" if runtime == "claude" else "OPENCODE_SESSION_ID", session)


class Seen:
    """A ToolBuild whose gatherer and answering agent keep the whole run each was handed."""

    def __init__(self, build):
        self.build, self.runs = build, []
        original = build.research

        async def research(run, packet, **kw):
            self.runs.append(copy.deepcopy(run))
            return await original(run, packet, **kw)
        build.research = research


@pytest.mark.parametrize("runtime, session", [("claude", AUTHOR_SID), ("opencode", "ses_author")])
def test_a_prompt_author_question_is_an_ordinary_one_marked_on_its_receipt_its_briefs_and_its_entry(
        tools_env, monkeypatch, runtime, session):
    """K2 ([ap:IFKFO0] §2, §5): the author's question takes the ordinary key in the same thread (no --standalone);
    the caller comes from its own environment on either runtime; both agents' runs name it as waiting; the entry is
    marked; a later question of Dan's sees it marked; Dan asking the same words makes it his."""
    from oc_view_answer import waiting_paragraph
    cache = tools_env.cache
    as_caller(monkeypatch, runtime, session)
    seed(cache)
    dans, _ = seed(cache, hint="What happened in leg 2?", at=9000)
    told = []
    hint = "For Leg 5's prompt: which rulings since [ap:LEG004] still bind?"
    observed = tool_observe(cache, hint, combiner=lambda h, rows, model, **kw: told.append(kw) or picks(), prompt_author=True)
    run = observed["update"]
    assert told == [{"title": "Meaningful program", "effort": "xhigh", "author": True}]
    assert run["promptAuthor"] is True and (run["callerRuntime"], run["callerSession"]) == (runtime, session)
    assert run["key"] == C.account_key(PROGRAM, hint, tools=True) and "standalone" not in run
    assert not any("could not be read" in note for note in observed["notes"])
    seen = Seen(ToolBuild(tool_packet(500), handoff_render(())))
    assert seen.build.owner(cache, run)["state"] == "ready"
    for handed in (seen.runs[0], seen.build.answer_runs[0]):  # the gatherer's run, then the answering agent's
        assert f"`{session}` (the program's prompt author) asked this question" in waiting_paragraph(handed)
    entry = cache.load_entry(run["key"])
    assert entry["promptAuthor"] is True and "standalone" not in entry
    # Dan's next question: the author's is offered beside his own, marked, and the combiner is told he asks.
    import oc_managers
    as_caller(monkeypatch, "claude", "cc-manager")
    monkeypatch.setattr(oc_managers, "caller_identity", lambda env, runtime=None: {"kind": "manager"})
    later = []
    tool_observe(cache, "Following up on that: why?", now=11001,
                 combiner=lambda h, rows, model, **kw: later.append(([(r["key"], r["promptAuthor"]) for r in rows], kw)) or picks())
    assert later == [([(dans, False), (run["key"], True)], {"title": "Meaningful program", "effort": "xhigh"})]
    # The author's own second look keeps it the author's; Dan asking the very same words makes it his.
    as_caller(monkeypatch, runtime, session)
    assert tool_observe(cache, hint, now=11002, prompt_author=True)["cache"]["focusMatched"]
    assert cache.load_entry(run["key"])["promptAuthor"] is True
    as_caller(monkeypatch, "claude", "cc-manager")
    assert tool_observe(cache, hint, now=11003)["cache"]["focusMatched"]
    # R3(2) departure: a look at a stored answer no longer rewrites its JSON marker; publication-time
    # _entry_after keeps the authority (a Dan-joined build publishes an answer that is his).
    assert cache.load_entry(run["key"])["promptAuthor"] is True


def test_an_agent_s_question_is_named_as_that_agent_s_to_the_gatherer_and_the_answering_agent(tools_env, monkeypatch):
    """B2 ([ap:NO3P6I] §1.5): who asked is resolved once, before the briefs, so both agents read that an agent asked
    (never "Dan's question" unqualified); the record keeps the same asker."""
    import oc_managers
    from oc_view_answer import waiting_paragraph
    cache = tools_env.cache
    as_caller(monkeypatch, "claude", "cc-conductor-1")
    calls = []
    monkeypatch.setattr(oc_managers, "caller_identity",
                        lambda env, runtime=None: calls.append(env) or {"kind": "conductor", "program": HANDLE})
    run = tool_observe(cache, "What does the next leg need?")["update"]
    seen = Seen(ToolBuild(tool_packet(500), handoff_render(())))
    assert seen.build.owner(cache, run)["state"] == "ready"
    for handed in (seen.runs[0], seen.build.answer_runs[0]):  # the gatherer's run, then the answering agent's
        assert handed["asker"]["kind"] == "conductor" and handed["asker"]["own"] is True
        assert "This question was asked by a Conductor of this program, not by Dan" in waiting_paragraph(handed)
    prompt = seen.build.prompts[0]  # the answering agent's material heads the question as the Conductor's
    assert "## The question (JSON string), asked by a Conductor of this program\n" in prompt
    assert "Dan's summary focus" not in prompt
    record = cache.load_question(run["runId"])
    assert record["asker"]["kind"] == "conductor"
    assert len([env for env in calls if env == {"CC_CONTEXT_EXECUTION_ID": "cc-conductor-1"}]) == 1  # resolved once


def test_an_author_whose_session_cannot_be_read_still_asks_with_a_note(tools_env, monkeypatch):
    cache = tools_env.cache
    as_caller(monkeypatch, None, None)  # a terminal: no runtime, no session id
    observed = tool_observe(cache, "For Leg 3's prompt: what is owed?", prompt_author=True)
    assert observed["update"]["promptAuthor"] is True and observed["update"]["callerSession"] is None
    assert any("--prompt-author: this session's id could not be read" in note for note in observed["notes"])


def test_a_caller_joining_a_build_keeps_its_wait_and_its_provenance(tools_env, monkeypatch):
    """Receipt reuse across origins: Dan joining an author's build makes the answer his; an author joining Dan's build
    is named as waiting (once, however often it polls) and leaves the question his."""
    from oc_view_answer import waiting_paragraph, waiting_seats
    cache = tools_env.cache
    as_caller(monkeypatch, "claude", AUTHOR_SID)
    authors = tool_observe(cache, "Which tests cover the lock?", prompt_author=True)["update"]
    as_caller(monkeypatch, None, None)  # Dan, from the App or a terminal
    joined = tool_observe(cache, "Which tests cover the lock?", now=10001)["update"]
    assert joined["runId"] == authors["runId"] and joined["humanJoined"] is True and "joined" not in joined
    ToolBuild(tool_packet(500), handoff_render(())).owner(cache, joined)
    assert "promptAuthor" not in cache.load_entry(authors["key"])
    as_caller(monkeypatch, "claude", "cc-manager")
    dans = tool_observe(cache, "What is still owed?", now=11001)["update"]
    as_caller(monkeypatch, "claude", AUTHOR_SID)
    for now in (11002, 11003):  # the author joins, then polls
        polled = tool_observe(cache, "What is still owed?", now=now, prompt_author=True)["update"]
    assert polled["runId"] == dans["runId"] and "humanJoined" not in polled
    assert polled["joined"] == [{"session": AUTHOR_SID, "runtime": "claude", "promptAuthor": True}]
    assert waiting_seats(polled) == [{"session": AUTHOR_SID, "promptAuthor": True}]  # the Manager is outside it
    build = ToolBuild(tool_packet(500), handoff_render(()))
    assert build.owner(cache, polled)["state"] == "ready"
    assert f"`{AUTHOR_SID}` (the program's prompt author)" in waiting_paragraph(build.answer_runs[0])
    assert "This question is the prompt author's" not in waiting_paragraph(build.answer_runs[0])
    assert "promptAuthor" not in cache.load_entry(dans["key"])


def test_more_than_ten_author_questions_never_crowd_out_dans_antecedent_and_the_decision_is_kept(cache, monkeypatch):
    """K2's mitigation, measured: twelve recent author questions after Dan's would fill the newest-ten window alone; his
    question is still offered, marked as his, the real combiner prompt says who asked each, and the decision is kept."""
    seed(cache)
    dans, _ = seed(cache, hint="Why did the audit fail?", at=8000)
    authors = [seed_tool(cache, hint=f"For Leg {n}'s prompt: what binds?", at=9000 + n, promptAuthor=True)[0]
               for n in range(12)]
    offered = []

    def combiner(hint, candidates, model, **kw):
        offered.append([(row["key"], row["promptAuthor"]) for row in candidates])
        return picks(dans)
    words = "Following up on that: who fixed the lock?"
    thread = tool_follow_up(cache, words, combiner=combiner)
    assert offered == [[(dans, False)] + [(key, True) for key in authors[2:]]]
    assert thread["selected"] == [dans] and [row["n"] for row in thread["offered"]] == list(range(1, 12))
    assert [row.get("promptAuthor", False) for row in thread["offered"]] == [False] + [True] * 10
    assert tool_follow_up(cache, words, combiner=lambda *a, **k: pytest.fail("decision kept"), now=10001)["selected"] == [dans]
    prompts = []
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda system, prompt, model, effort, limit:
                                                              prompts.append(prompt) or {"text": '{"related": [1]}'}))
    assert R.follow_up(cache, "And who reviewed that fix?", now=10002)["selected"] == [dans]
    assert "· asked by Dan\nQuestion: " + json.dumps("Why did the audit fail?") in prompts[0]
    assert prompts[0].count("· asked by the program's prompt author\n") == 10 and S.COMBINER_ASKERS in prompts[0]


def test_a_prompt_authors_answer_stays_the_authors_only_while_every_ask_was():
    run = {"runId": "r", "program": PROGRAM, "kind": "full", "hint": "Q", "mode": "tools",
           "configuration": CONFIG, "promptAuthor": True}
    assert R._entry_after(run, None, account(), {})["promptAuthor"] is True
    assert R._entry_after(run, {"account": account(), "promptAuthor": True}, account(), {})["promptAuthor"] is True
    assert "promptAuthor" not in R._entry_after(run, {"account": account()}, account(), {})  # Dan's answer stays his
    assert "promptAuthor" not in R._entry_after({**run, "humanJoined": True}, None, account(), {})
    assert "promptAuthor" not in R._entry_after({**run, "promptAuthor": False},
                                                {"account": account(), "promptAuthor": True}, account(), {})


def tool_follow_up(cache, hint, *, combiner=None, now=10000, combiner_model=None):
    return R.follow_up(cache, hint, title="Meaningful program", now=now, combiner=combiner,
                       combiner_model=combiner_model)


def test_follow_up_keeps_only_its_tool_branch(cache):
    """[ap:UZA2ED] §4: no sealed combiner (1.5K previews on the writer's model) is left: every decision is the tool
    form, read whole on the combiner's own model and level, and kept under the words' tool key only."""
    import inspect
    assert not {"model", "tools"} & set(inspect.signature(R.follow_up).parameters)
    seed(cache)
    one, _ = seed(cache, hint="What happened in leg 2?", at=9000)
    calls = []
    decision = R.follow_up(cache, "And then?", title="T", now=10000,
                           combiner=lambda *a, **k: calls.append((a[2], k)) or picks(one))
    assert calls == [("claude-opus-5-5", {"title": "T", "effort": "xhigh"})]  # its own model and level, whole answers
    assert decision["tools"] is True and (decision["selected"], decision["selectedBy"]) == ([one], "combiner")
    words = C.account_key(PROGRAM, "And then?")
    assert cache.load_thread(words) is None and cache.load_thread(words + "|tools") == {**decision, "at": 10000}
    assert R.follow_up_key(PROGRAM, "And then?", decision) == C.account_key(PROGRAM, "And then?", thread=[one], tools=True)


def test_a_tool_follow_up_sends_whole_answers_to_its_combiner_and_records_the_offer(cache, monkeypatch):
    seed(cache)  # the standing account is never a candidate
    long = "Leg 2 failed its audit. " + "d" * 6_000 + " THE END"
    one, _ = seed(cache, hint="What happened in leg 2?", at=9000, account=account(9000, text=long))
    two, _ = seed(cache, hint="Why did the audit fail?", at=9100, account=account(9100, text="A missing lock."))
    calls = []

    def combiner(hint, candidates, model, **kw):
        calls.append({"hint": hint, "keys": [row["key"] for row in candidates], "model": model, **kw})
        return picks(two)
    thread = tool_follow_up(cache, "Who fixed that lock?", combiner=combiner)
    assert calls == [{"hint": "Who fixed that lock?", "keys": [one, two], "model": "claude-opus-5-5",
                      "title": "Meaningful program", "effort": "xhigh"}]
    assert thread["offered"] == [
        {"n": 1, "key": one, "question": "What happened in leg 2?", "at": 9000, "characters": len(long), "path": None},
        {"n": 2, "key": two, "question": "Why did the audit fail?", "at": 9100, "characters": 15, "path": None}]
    assert (thread["selected"], thread["related"], thread["selectedBy"], thread["bypass"], thread["block"]) == \
        ([two], [two], "combiner", False, None)
    assert thread["questions"] == ["Why did the audit fail?"] and thread["combinerModel"] == "claude-opus-5-5:xhigh"
    assert thread["guardTokens"] == C.opus_tokens(len("What happened in leg 2?") + len(long)
                                                  + len("Why did the audit fail?") + len("A missing lock."))
    # End to end through the real combiner: the whole answer reaches the sealed call, on the requested model.
    prompts = []
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda system, prompt, model, effort, limit:
                                                              prompts.append((prompt, model, effort, limit))
                                                              or {"text": '{"related": [1]}'}))
    again = R.follow_up(cache, "And who reviewed the fix?", now=10000, combiner_model="claude-opus-5-5:high")
    prompt, model, effort, limit = prompts[0]
    assert long in prompt and (model, effort, limit) == ("claude-opus-5-5", "high", S.call_limit(prompt, "high"))
    assert again["selected"] == [one] and again["combinerModel"] == "claude-opus-5-5:high"


@pytest.mark.parametrize("extra, bypass", [(0, False), (1, True)])
def test_the_tool_guard_is_80k_tokens_over_the_ten_questions_and_whole_answers(cache, extra, bypass):
    total = 176_000  # characters: exactly the guard's 80K estimated tokens
    assert C.opus_tokens(total) == C.THREAD_GUARD_TOKENS < C.opus_tokens(total + 1)
    seed(cache)
    hints = [f"Earlier question {n:02d}?" for n in range(10)]
    room = total + extra - sum(map(len, hints))
    sizes = [room // 10] * 9 + [room - 9 * (room // 10)]
    keys = [seed(cache, hint=hint, at=9000 + n, account=account(9000 + n, text="a" * size))[0]
            for n, (hint, size) in enumerate(zip(hints, sizes))]
    calls = []
    thread = tool_follow_up(cache, "And the eleventh?", combiner=lambda *a, **k: calls.append(a) or picks(keys[-1]))
    assert thread["guardTokens"] == C.THREAD_GUARD_TOKENS + extra
    assert thread["bypass"] is bypass and len(calls) == (0 if bypass else 1)
    assert [row["key"] for row in thread["offered"]] == keys and [row["n"] for row in thread["offered"]] == list(range(1, 11))
    if bypass:
        assert (thread["selected"], thread["related"], thread["selectedBy"]) == ([], [], "gatherer")
        assert "combinerModel" not in thread
        assert R.follow_up_key(PROGRAM, "And the eleventh?", thread, tools=True) == \
            C.account_key(PROGRAM, "And the eleventh?", thread={"all": keys}, tools=True)
    else:
        assert (thread["selected"], thread["selectedBy"]) == ([keys[-1]], "combiner")
    # Kept: a re-ask, a poll or a --wait-on makes no second call and no second measurement.
    kept = tool_follow_up(cache, "And the eleventh?", combiner=lambda *a, **k: pytest.fail("decision reused"), now=10001)
    assert kept == {**thread, "at": 10000}


def test_a_tool_decision_is_kept_per_words(cache):
    seed(cache)
    one, _ = seed(cache, hint="What happened in leg 2?", at=9000)
    hint = "Following up on that: who fixed it?"
    calls = []

    def combiner(new, candidates, model, **kw):
        calls.append(kw["effort"])
        return picks(one)
    words = C.account_key(PROGRAM, hint)
    tools = tool_follow_up(cache, hint, combiner=combiner)
    assert calls == ["xhigh"] and cache.load_thread(words + "|tools") == {**tools, "at": 10000}
    assert cache.load_thread(words) is None
    assert tool_follow_up(cache, hint, combiner=lambda *a, **k: pytest.fail("decision reused"), now=10001) == \
        {**tools, "at": 10000}
    assert tool_follow_up(cache, hint, combiner=lambda *a, **k: pytest.fail("still kept"), now=10003)["tools"] is True
    # Another earlier question answered: the candidates changed, so the combiner is asked again.
    two, _ = seed(cache, hint="Why did the audit fail?", at=9500)
    tool_follow_up(cache, hint, combiner=combiner, now=10004)
    assert calls == ["xhigh", "xhigh"]


def test_a_failed_tool_combiner_stands_alone_and_is_never_kept(cache):
    seed(cache)
    one, _ = seed(cache, hint="What happened in leg 2?", at=9000)

    def broken(*a, **k):
        raise RuntimeError("Max quota exhausted")
    thread = tool_follow_up(cache, "And why?", combiner=broken)
    assert thread == {"candidates": [one], "related": [], "base": None, "error": "Max quota exhausted", "tools": True}
    assert cache.load_thread(C.account_key(PROGRAM, "And why?") + "|tools") is None
    assert R.follow_up_key(PROGRAM, "And why?", thread, tools=True) == C.account_key(PROGRAM, "And why?", tools=True)
    bad = tool_follow_up(cache, "And why?", combiner=lambda *a, **k: pytest.fail("no call"), combiner_model="gpt-6.1:high")
    assert "invalid combiner model" in bad["error"] and bad["related"] == [] and bad["tools"] is True


def test_a_base_only_reply_attaches_its_question_and_records_it_as_the_base(cache, monkeypatch):
    """[ap:NO3P6I] §1.7, E3 [ap:KLWN5E] build note 1: under the new bar the selector often names the earlier question
    only as `base` ({"base": 1, "related": []}); reading `related` alone would attach nothing. Through the real
    combine_questions: base and related are both attached, oldest first, the base's key kept as "base", and the key
    covers every attached question."""
    seed(cache)
    one, _ = seed(cache, hint="Is the archive still failing to parse ConductorState?", at=9000)
    two, _ = seed(cache, hint="Who owns U24 now?", at=9100)
    three, _ = seed(cache, hint="What did the proxy cost?", at=9200)
    replies = []
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda system, prompt, model, effort, limit:
                                                              {"text": replies.pop(0)}))

    def decide(hint, reply):
        replies.append(reply)
        return R.follow_up(cache, hint, now=10000)
    words = "Is ConductorState still failing to parse in the daily archive?"
    alone = decide(words, '{"base": 1, "related": []}')
    assert (alone["base"], alone["related"], alone["selected"]) == (one, [one], [one])
    assert alone["questions"] == ["Is the archive still failing to parse ConductorState?"]
    assert R.follow_up_key(PROGRAM, words, alone, tools=True) == C.account_key(PROGRAM, words, thread=[one], tools=True)
    both = decide("And U24's owner, and the archive?", 'Chosen.\n{"base": 3, "related": [2, 1]}')
    assert (both["base"], both["selected"]) == (three, [one, two, three])  # oldest first, the base among them
    twice = decide("The archive again?", '{"base": 1, "related": [1, 2]}')
    assert (twice["base"], twice["selected"]) == (one, [one, two])  # a base also listed counts once
    old = decide("Following up on that?", '{"related": [2]}')
    assert (old["base"], old["selected"]) == (None, [two])  # the older reply: no base
    outside = decide("What else?", '{"base": 7, "related": [9, true, "1", 3]}')
    assert (outside["base"], outside["selected"]) == (None, [three])  # numbers outside the candidates are ignored
    garbage = decide("Anything?", "Probably the second one.")
    assert garbage["error"] == "the selector's reply named neither a base nor a related list"
    assert (garbage["base"], garbage["related"]) == (None, []) and "selected" not in garbage
    assert cache.load_thread(C.account_key(PROGRAM, "Anything?") + "|tools") is None  # a failure is never kept
    # Kept: the base rides on the decision kept per words, and a re-ask reuses it without a call.
    kept = R.follow_up(cache, words, now=10001)
    assert kept == {**alone, "at": 10000} and kept["base"] == one and replies == []


def test_a_kept_decision_from_before_the_base_is_reused_as_it_is_and_keeps_its_key(cache):
    """No migration: a decision kept in threads.json before B2 (no "base") is reused for the same words and candidates,
    without a call; it reads as base None and its key is the one it always had."""
    seed(cache)
    one, _ = seed(cache, hint="What happened in leg 2?", at=9000)
    hint = "Following up on that: who fixed it?"
    words = C.account_key(PROGRAM, hint) + "|tools"
    legacy = {"candidates": [one], "related": [one], "questions": ["What happened in leg 2?"], "tools": True,
              "guardTokens": 10, "offered": [{"n": 1, "key": one, "question": "What happened in leg 2?", "at": 9000,
                                              "characters": 5, "path": None}],
              "block": None, "selected": [one], "selectedBy": "combiner", "bypass": False,
              "combinerModel": "claude-opus-5-5:xhigh"}
    cache.save_thread(words, legacy, now=9500)
    kept = tool_follow_up(cache, hint, combiner=lambda *a, **k: pytest.fail("decision kept"))
    assert kept == {**legacy, "at": 9500, "base": None}
    assert cache.load_thread(words) == {**legacy, "at": 9500}  # the stored decision is left as it is
    assert R.follow_up_key(PROGRAM, hint, kept, tools=True) == R.follow_up_key(PROGRAM, hint, legacy, tools=True) == \
        C.account_key(PROGRAM, hint, thread=[one], tools=True)


def test_the_selector_is_told_which_agent_asks_and_which_agent_asked_each_earlier_question(cache, monkeypatch):
    """[ap:NO3P6I] §1.5: the new question's asker comes from the caller's own identity (a --prompt-author flag still
    makes it the author's); Dan's Manager and a terminal are Dan. An offered row an agent asked carries its asker."""
    import oc_managers
    seed(cache)
    conductor = {"kind": "conductor", "session": "cc-c", "runtime": "claude", "program": HANDLE, "own": True}
    asked, _ = seed(cache, hint="Which tests cover the lock?", at=9000, asker=conductor)
    told = []

    def combiner(hint, rows, model, **kw):
        told.append(([row["asker"] for row in rows], kw))
        return picks()
    as_caller(monkeypatch, "claude", "cc-worker-1")
    monkeypatch.setattr(oc_managers, "caller_identity",
                        lambda env, runtime=None: {"kind": "worker", "program": "[ap:OTHER1]"})
    thread = tool_follow_up(cache, "What does the next leg need?", combiner=combiner)
    assert told[-1] == ([{"kind": "conductor", "own": True}],
                        {"title": "Meaningful program", "effort": "xhigh", "asker": {"kind": "worker", "own": False}})
    assert thread["offered"][0]["asker"] == {"kind": "conductor", "own": True} and "promptAuthor" not in thread["offered"][0]
    monkeypatch.setattr(oc_managers, "caller_identity", lambda env, runtime=None: {"kind": "manager"})
    tool_follow_up(cache, "And who reviewed it?", combiner=combiner)
    assert told[-1][1] == {"title": "Meaningful program", "effort": "xhigh"}  # Dan's Manager: Dan, no asker passed
    as_caller(monkeypatch, None, None)
    tool_follow_up(cache, "Anything else?", combiner=combiner)
    assert told[-1][1] == {"title": "Meaningful program", "effort": "xhigh"}  # a terminal: Dan


def test_the_bypass_records_no_base(cache):
    seed(cache)
    for n in range(10):
        seed(cache, hint=f"Question {n}?", at=9000 + n, account=account(9000 + n, text="a" * 20_000))
    thread = tool_follow_up(cache, "And the eleventh?", combiner=lambda *a, **k: pytest.fail("past the guard: no call"))
    assert thread["bypass"] is True and thread["base"] is None and thread["selected"] == []


def test_follow_up_key_gives_each_tool_shape_its_own_key():
    hint = "Who fixed it?"
    ten = [f"k{n}" for n in range(1, 11)]
    selected = {"tools": True, "related": ["k1", "k2"], "selected": ["k1", "k2"], "bypass": False,
                "offered": [{"key": key} for key in ten]}
    bypass = {**selected, "related": [], "selected": [], "bypass": True}
    picked, offered = R.follow_up_key(PROGRAM, hint, selected, tools=True), R.follow_up_key(PROGRAM, hint, bypass, tools=True)
    alone = C.account_key(PROGRAM, hint, tools=True)
    assert picked == C.account_key(PROGRAM, hint, thread=["k1", "k2"], tools=True)
    assert offered == C.account_key(PROGRAM, hint, thread={"all": ten}, tools=True)
    assert R.follow_up_key(PROGRAM, hint, None, tools=True) == alone
    assert R.follow_up_key(PROGRAM, hint, {"related": [], "error": "x", "tools": True}, tools=True) == alone
    assert R.follow_up_key(PROGRAM, hint, {**selected, "related": [], "selected": []}, tools=True) == alone
    assert R.follow_up_key(PROGRAM, hint, selected) == picked  # a tool decision never yields an ordinary key
    ordinary = R.follow_up_key(PROGRAM, hint, {"candidates": ["k1"], "related": ["k1"], "questions": ["Q"]})
    plain = C.account_key(PROGRAM, hint)
    assert ordinary == C.account_key(PROGRAM, hint, thread=["k1"])
    assert R.follow_up_key(PROGRAM, hint, None) == R.follow_up_key(PROGRAM, hint, {"related": [], "error": "x"}) == plain
    assert len({plain, ordinary, alone, picked, offered}) == 5


def offered_run(cache, hint, thread):
    run = R.request(cache, key=R.follow_up_key(PROGRAM, hint, thread, tools=True), configuration=TOOL_CONFIG,
                    row=row_data(), hint=hint, mode="tools", tools=C.tool_numbers(None), thread=thread, now=10000,
                    start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    R._save_run(cache, run, scratch=str(cache.scratch / run["runId"]))
    return run, cache.scratch / run["runId"] / "earlier"


def test_offer_thread_writes_the_bypass_s_ten_files_and_its_elided_block(cache):
    seed(cache)
    texts = [f"ANSWER {n} " + ("e" * 36_000 if n % 2 else "s" * 100) + f" END {n}" for n in range(10)]
    keys = [seed(cache, hint=f"Question {n}?", at=9000 + n, account=account(9000 + n, text=text))[0]
            for n, text in enumerate(texts)]
    hint = "And the next one?"
    thread = tool_follow_up(cache, hint, combiner=lambda *a, **k: pytest.fail("over the guard: no call"))
    assert thread["bypass"] and thread["block"] is None and all(row["path"] is None for row in thread["offered"])
    run, folder = offered_run(cache, hint, thread)
    offer = R.offer_thread(cache, run)
    assert sorted(path.name for path in folder.iterdir()) == [f"{n:02d}.md" for n in range(1, 11)]
    for n, (key, text) in enumerate(zip(keys, texts), 1):
        path = folder / f"{n:02d}.md"
        body = path.read_text(encoding="utf-8")
        assert body.startswith(f"### Earlier question {n} · answered ") and f'"Question {n - 1}?"' in body
        assert body.endswith("Answer (verbatim):\n" + text + "\n")
        assert offer["offered"][n - 1] == {"n": n, "key": key, "question": f"Question {n - 1}?", "at": 9000 + n - 1,
                                           "characters": len(text), "path": str(path)}
    block = offer["block"]
    assert block.startswith(S.OFFER_HEAD.splitlines()[0])
    for n, text in enumerate(texts, 1):
        if len(text) > C.ELIDE_CHARS:
            assert (text[:C.ELIDE_HEAD] + f"\n… [{len(text) - C.ELIDE_HEAD - C.ELIDE_TAIL:,} characters elided: the whole "
                    f"answer is at {folder / f'{n:02d}.md'}] …\n" + text[-C.ELIDE_TAIL:]) in block
        else:
            assert "Answer (verbatim):\n" + text in block
    assert (offer["selected"], offer["selectedBy"], offer["bypass"]) == ([], "gatherer", True)
    assert cache.load_run(run["runId"])["thread"] == offer  # the receipt carries it, for the brief and `earlier N`
    # Offered once: an owner restarting while the gatherer may be reading the files leaves them as they are.
    (folder / "01.md").write_text("being read", encoding="utf-8")
    assert R.offer_thread(cache, run) == offer and (folder / "01.md").read_text(encoding="utf-8") == "being read"


def test_offer_thread_gives_the_combiner_s_choice_a_safety_net_of_the_others(cache):
    seed(cache)
    keys = [seed(cache, hint=f"Question {n}?", at=9000 + n, account=account(9000 + n, text=f"Answer {n}."))[0]
            for n in range(4)]
    hint = "Following up on question 2?"
    thread = tool_follow_up(cache, hint, combiner=lambda *a, **k: picks(keys[2]))
    run, folder = offered_run(cache, hint, thread)
    _drop_account(cache, keys[0])  # swept before the owner offered it
    offer = R.offer_thread(cache, run)
    assert offer["offered"][0]["path"] is None and not (folder / "01.md").exists()
    assert all(Path(row["path"]).read_text(encoding="utf-8").endswith(f"Answer {row['n'] - 1}.\n")
               for row in offer["offered"][1:])
    assert offer["block"].startswith(S.SAFETY_NET_HEAD)
    lines = [line for line in offer["block"].split("\n") if line.startswith("- `earlier ")]
    assert [line.split("`")[1] for line in lines] == ["earlier 2", "earlier 4"]  # neither the pick nor the swept one
    assert lines[0].endswith(" · 9 characters · " + str(folder / "02.md")) and '"Question 1?"' in lines[0]
    assert (offer["selected"], offer["selectedBy"], offer["bypass"]) == ([keys[2]], "combiner", False)
    # Nothing to offer: a run without a tool thread is left as it is.
    assert R.offer_thread(cache, {"thread": {"candidates": keys, "related": [keys[2]]}}) == \
        {"candidates": keys, "related": [keys[2]]}
    assert R.offer_thread(cache, {}) is None


def test_research_cut_reoffers_a_skipped_change_until_incorporated():
    packet = {"cut": {"nodes": {"kept": {"fingerprint": "a", "incorporated": True},
                                "new": {"fingerprint": "n2", "handle": "[ap:NEWREC]"}}}}
    base = {"cut": {"nodes": {"kept": {"fingerprint": "a", "incorporated": True}, "new": {"fingerprint": "n1", "incorporated": True}}}}
    changes = {"items": [{"id": "new"}]}
    skipped = R._research_cut(packet, {"items": []}, base, changes=changes)
    assert skipped["nodes"]["new"]["pendingChange"] and not skipped["nodes"]["new"]["incorporated"]
    assert skipped["nodes"]["kept"]["incorporated"] and "pendingChange" not in skipped["nodes"]["kept"]
    read = {"items": [{"status": "rendered", "calls": [{"family": "node", "verb": "read", "params": {"node_handle": "[ap:NEWREC]"}}]}]}
    taken = R._research_cut(packet, read, {"cut": skipped}, changes=changes)
    assert taken["nodes"]["new"]["incorporated"] and "pendingChange" not in taken["nodes"]["new"]


def test_wait_runs_returns_unfinished_and_stops_when_ready(cache):
    run = requested(cache, json_mode=True)
    ticks = iter(range(100))
    pending = R.wait_runs([(PROGRAM, run["runId"])], 3, root=cache.root, sleep=lambda s: None, clock=lambda: next(ticks))
    assert pending == [(PROGRAM, run["runId"])]
    R._save_run(cache, run, state="ready")
    assert R.wait_runs([(PROGRAM, run["runId"])], 3, root=cache.root, sleep=lambda s: None) == []


class TriggerWF(FakeWF):
    """Real collector/probe reads with isolated publication and optional metadata gaps."""

    def __init__(self, rows, external, *, missing_metadata=(), metadata_omitted=()):
        super().__init__(rows, external)
        self.external.update({source["id"]: source for source in external})
        self.missing_metadata, self.metadata_omitted = set(missing_metadata), set(metadata_omitted)
        self.effects = WF()

    async def call(self, family, verb, params, **kwargs):
        if (family, verb) == ("anchor", "dock.peek"):
            self.calls.append((family, verb, params))
            rows = [source for source in self.rows if source["id"] not in self.metadata_omitted]
            return await MetadataWF(rows).call(family, verb, params)
        if (family, verb) == ("node", "ancestors") and params["node_handle"] in self.missing_metadata:
            self.calls.append((family, verb, params))
            raise RuntimeError("Fixture outside metadata is unavailable")
        if verb in {"point.capture", "append_note", "complete"}:
            return await self.effects.call(family, verb, params, **kwargs)
        return await super().call(family, verb, params)

    async def read_note_text(self, handle):
        if handle in self.effects.notes:
            return await self.effects.read_note_text(handle)
        return await super().read_note_text(handle)


def trigger_case(tmp_path, monkeypatch, *, mode="summary", packet=True, uuid_reference=False,
                 rows=None, external=None, age=4000):
    """A successful, clock-coherent cut followed through the production owner, not a policy stub."""
    if rows is None:
        rows, _ = program(3)
        # An unchanged large report keeps later accumulated continuations on the delta path.
        rows[4]["note"] += "Earlier program history.\n" * 6500
        handle = uid(90) if uuid_reference else "[ap:EXTERN]"
        rows[-1]["note"] += f"\nNavigator account: {handle}\n"
        external = [node(90, "EXTERN", "Shared Navigator account", "Earlier outside context.",
                         parent=999, tags=["prog-human"], in_program=False)]
    external = external or []
    for source in [*rows, *external]:
        for field in ("created_at", "modified_at"):
            if source.get(field) is not None:
                source[field] -= 7200
    from engine.prog import Boom, ProgRecords, ensure
    from engine.meta import Meta
    from engine.seats import load, tenures
    from engine.store import FILE_NAME as ENGINE_FILE, Store
    from test_oc_view_story import _registry_rows
    engine = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine))
    store = Store.open(engine / ENGINE_FILE)
    ensure(store)
    Boom(store).mark_migrated()
    ProgRecords(store).mark_migrated()
    ProgRecords(store).mark_engine_typed_migrated()
    from oc_view import extract_yaml_block
    policy = (extract_yaml_block(rows[0].get("note") or "", "policy") or {}).get("policy") or {}
    kind = "quick" if policy.get("profile") == "quick" else "full"
    Meta(store, clock=lambda: NOW).set_program_meta("[ap:PROG01]", root_id=uid(1), kind=kind,
                                                  sensitivity_class="standard", job_ap=policy.get("job"))
    if kind == "quick":
        ProgRecords(store).set_program_config("[ap:PROG01]", kind="quick", stage_config_handle=None,
                                              policy_source="quick_policy", policy=policy)
    # W4-A: both the successful cut and every later probe read the same authoritative tenure cohort.
    # The YAML only describes this fixture's input; the production collector reads Room.tenures.
    for entry in sorted(_registry_rows(rows), key=lambda item: item["number"]):
        briefs = entry.get("briefs") or []
        if isinstance(briefs, str):
            briefs = [briefs]
        tenures.bind(store, load(), scope="program:[ap:PROG01]", role="conductor",
                     to=entry["opencode_session_id"], number=entry["number"],
                     report_ap=entry.get("report"), briefs=briefs, source="launch",
                     now=NOW - 7200 + entry["number"])
    store.close()
    first = asyncio.run(T.gather_program("[ap:PROG01]", wf=TriggerWF(rows, external),
                                        current={"text": "", "messages": [], "errors": []}))
    cache = FixtureCache(uid(1), root=tmp_path / "cache", scratch=tmp_path / "scratch")
    key = C.account_key(uid(1), None)
    before = {"hint": None, "mode": mode, "account": account(NOW - age), "configuration": CONFIG,
              "cut": first["cut"], "purposeFingerprint": first["purposeFingerprint"],
              "purposeSources": first["purposeSources"], "reportVersions": first["reportVersions"],
              "watermark": first["watermark"], "estimatedTokens": first["fullEstimatedTokens"],
              "lastFullAt": NOW - 4000, "deltaCount": 1, "cardPurpose": R._purpose(None)}
    cache.save_entry(key, before)
    if packet:
        cache.store_gathering({**first, "hint": None, "mode": mode, "gatheredAt": NOW - 4000})
    view = row()
    view.handle, view.card = "[ap:PROG01]", None
    current = {"text": "Fresh native words alone are not progress.", "messages": [
        {"id": "msg_new", "sessionId": "ses_3", "at": NOW, "text": "Fresh native words."}], "errors": []}
    monkeypatch.setattr(T, "current_material", lambda *args: current)
    monkeypatch.setattr(R, "result_parent", lambda *args: asyncio.sleep(0, result="[ap:MGRDOC]"))
    return SimpleNamespace(rows=rows, external=external, first=first, cache=cache, key=key,
                           before=cache.load_entry(key), view=view, current=current, mode=mode,
                           calls={"writer": [], "research": [], "quota": []})


def observe_trigger(case, *, now=NOW, hint=None, refresh=False, effort="high", missing_metadata=(), metadata_omitted=()):
    wf = TriggerWF(case.rows, case.external, missing_metadata=missing_metadata, metadata_omitted=metadata_omitted)
    observed = R.observe(case.view, window(), model=CONFIG["model"], effort=effort, hint=hint, mode=case.mode,
                         refresh=refresh, cache=case.cache, now=now, json_mode=True,
                         live_reader=lambda *args, **kwargs: case.current,
                         start=lambda *args: (os.getpid(), R.process_start(os.getpid())))

    def write(prompt, *args, **kwargs):
        case.calls["writer"].append(prompt)
        return {**account(now), "effort": effort}

    def quota():
        case.calls["quota"].append(True)
        return None, "Fake quota; no live admission"

    async def research(run, sources, *, base=None, **kwargs):
        case.calls["research"].append({"sources": sources, "base": base, "kind": run["kind"]})
        # A fake gatherer approves the whole deterministic changes file (a delta) or
        # packet (a full build); its rendered witnesses become incorporated.
        chosen = sources["changes"] if run["kind"] == "delta" else sources
        return {"text": chosen["text"], "coverage": chosen["coverage"], "sessionId": "ses_fake_research",
                "items": [{"status": "rendered", "file": {"provenance": {"cut": chosen["cut"]}}}]}

    run = observed.get("update")
    result = (asyncio.run(R.owner(case.cache, run["runId"], wf=wf, researcher=research, writer=write,
                                  quota=quota, clock=lambda: now)) if run and run["state"] not in R.TERMINAL else run)
    return observed, result, wf


@pytest.mark.parametrize("packet", [True, False])
@pytest.mark.parametrize("missing_metadata", [False, True], ids=["discovery-gap", "unknown-outside-metadata"])
def test_outside_only_collector_owner_preserves_success_without_writer(tmp_path, monkeypatch, packet, missing_metadata):
    case = trigger_case(tmp_path, monkeypatch, packet=packet, uuid_reference=missing_metadata)
    case.external[0].update(note="Revised outside context, with no program record change.", modified_at=NOW)
    unavailable = [uid(90)] if missing_metadata else []
    observed, result, wf = observe_trigger(case, missing_metadata=unavailable)
    assert observed["at"] == case.before["account"]["at"] and observed["cached"]
    assert result["state"] == "ready" and result.get("noGeneration") and not result.get("localPublished")
    assert case.calls == {"writer": [], "research": [], "quota": []}
    after = case.cache.load_entry(case.key)
    assert after["account"] == case.before["account"] and after["cut"] == case.before["cut"]
    assert not wf.effects.calls
    # The outside account is never in the cut (the packet renders the program's own material only), so the
    # metadata probe settles freshness alone: no body gathering, with or without a stored packet.
    assert not any(verb == "scry" and params.get("size_limit") == 0 for _, verb, params in wf.calls)
    direct = asyncio.run(T.gather_program("[ap:PROG01]", wf=wf, previous_cut=case.before["cut"],
                                         delta=True, current=case.current))
    changed = [identifier for identifier, version in direct["cut"]["nodes"].items()
               if T._different(case.before["cut"]["nodes"].get(identifier), version)]
    # The packet renders the program's own material only (Dan, 2026-11-16): the account its note merely names is
    # never read, so its change is no change at all.
    assert changed == [] and direct["changed"] is False and uid(90) not in direct["cut"]["nodes"]
    assert case.external[0]["note"] not in direct["text"]
    packet_after = case.cache.load_gathering()
    assert (packet_after["cut"] == case.first["cut"]) if packet else packet_after is None


def test_program_update_after_outside_only_probe_keeps_accumulated_context(tmp_path, monkeypatch):
    case = trigger_case(tmp_path, monkeypatch)
    case.external[0].update(note="Useful revised outside context.", modified_at=NOW)
    _, quiet, _ = observe_trigger(case)
    assert quiet.get("noGeneration") and not case.calls["writer"]
    # Metadata misses the changed reports as well as the outside handle. The
    # common owner must resolve that uncertainty from bodies.
    for source in case.rows[-2:]:
        source["note"] += "\nAccumulated program continuation.\n"
        source["modified_at"] = NOW + 10
    omitted = [source["id"] for source in case.rows[-2:]]
    _, result, wf = observe_trigger(case, now=NOW + 20, metadata_omitted=omitted)
    assert result["state"] == "ready" and result["localPublished"]
    assert len(case.calls["writer"]) == len(case.calls["quota"]) == 1
    prompt = case.calls["writer"][0]
    assert prompt.count("Accumulated program continuation.") == 2
    assert "Useful revised outside context." not in prompt and case.current["text"] in prompt  # never read
    after = case.cache.load_entry(case.key)
    assert after["account"]["at"] == NOW + 20
    assert uid(90) not in after["cut"]["nodes"]
    assert after["cut"]["messages"]["msg_new"]["incorporated"]
    # Under the budget every due update is a full rebuild from the whole packet.
    assert (result["route"], result["kind"]) == ("direct", "full")
    assert after["deltaCount"] == 0 and after["lastFullAt"] == NOW + 20
    assert "Prior model-written base account" not in prompt and "Earlier program history." in prompt
    assert not case.calls["research"] and not wf.effects.calls


@pytest.mark.parametrize("kind", ["skyview", "brief", "assignment"])
def test_external_orientation_contract_uses_real_purpose_probe_inside_hour(tmp_path, monkeypatch, kind):
    if kind == "assignment":
        rows = [root(policy={"profile": "quick", "job": "[ap:JOB001]"}, quick={"state": "working"})]
        external = node(90, "JOB001", "Original job", "Original contract.\n\n## Result\nEarlier work.\n",
                        parent=999, tags=["prog-result"])
    else:
        rows, _ = program(1)
        external = rows.pop(1 if kind == "skyview" else 3)
        external["parent_id"] = uid(999)
    case = trigger_case(tmp_path, monkeypatch, rows=rows, external=[external], age=100)
    external["note"] = external["note"].replace("Original contract.", "Changed assignment contract.") if kind == "assignment" else external["note"] + "\nChanged orientation contract.\n"
    external["modified_at"] = NOW
    _, result, wf = observe_trigger(case)
    assert result["state"] == "ready" and result["localPublished"] and result["kind"] == "full" and result["regather"]
    assert len(case.calls["writer"]) == 1 and external["note"].split("\n\n## Result")[0] in case.calls["writer"][0]
    after = case.cache.load_entry(case.key)
    assert after["purposeFingerprint"] != case.before["purposeFingerprint"] and after["deltaCount"] == 0
    assert after["cut"]["nodes"][external["id"]]["inProgram"] is False
    assert any(verb == "scry" and params.get("depth") == 0 for _, verb, params in wf.calls)
    assert any(verb == "read" and params["node_handle"] == external["name"].split()[0] for _, verb, params in wf.calls)


@pytest.mark.parametrize("exception", ["writer-change", "refresh"])  # a new question is a tool question now
def test_authorized_builds_never_read_outside_context_into_the_packet(tmp_path, monkeypatch, exception):
    case = trigger_case(tmp_path, monkeypatch, age=100)
    case.external[0].update(note="Outside material a program note only names.", modified_at=NOW)
    effort = "medium" if exception == "writer-change" else "high"
    _, result, _ = observe_trigger(case, effort=effort, refresh=exception == "refresh")
    assert result["state"] == "ready" and result["localPublished"] and len(case.calls["writer"]) == 1
    assert "Outside material a program note only names." not in case.calls["writer"][0]
    after = case.cache.load_entry(C.account_key(uid(1), None))
    assert uid(90) not in after["cut"]["nodes"]
    assert after["account"]["effort"] == effort and after["hint"] is None
    assert result["regather"] is (exception == "refresh")


def test_external_purpose_change_does_not_bypass_failed_attempt_hour(tmp_path, monkeypatch):
    rows, _ = program(1)
    external = rows.pop(1)
    external["parent_id"] = uid(999)
    case = trigger_case(tmp_path, monkeypatch, rows=rows, external=[external])
    before = case.cache.load_entry(case.key)
    before["attempt"] = {"state": "failed", "at": NOW - 10, "nextAutomaticAt": NOW + 3590, "error": "Earlier fake failure"}
    case.cache.save_entry(case.key, before)
    external.update(note="Changed external purpose after the failed attempt.", modified_at=NOW)
    observed, result, wf = observe_trigger(case)
    assert result is None and observed["status"] == "ready"
    assert case.calls == {"writer": [], "research": [], "quota": []} and not wf.calls
    assert case.cache.load_entry(case.key)["account"] == before["account"]
    _, refreshed, _ = observe_trigger(case, refresh=True)
    assert refreshed["state"] == "ready" and refreshed["regather"] and len(case.calls["writer"]) == 1


@pytest.mark.parametrize("packet", [True, False])
@pytest.mark.parametrize("record_kind", ["registry-report", "actual-quick-job-result", "actual-quick-job-partial"])
def test_direct_primary_record_change_is_eligible_after_hour(tmp_path, monkeypatch, packet, record_kind):
    continuation = "The implementation is integrated and ready for Dan to try."
    if record_kind == "registry-report":
        rows, _ = program(2)
        rows[4]["note"] += "Older unchanged historical evidence.\n" * 5000
        record, external = rows[-1], []
    else:
        rows = [root(policy={"profile": "quick", "job": "[ap:JOB001]"}, quick={"state": "working"})]
        record = node(90, "JOB001", "Actual quick job", "Assignment contract.\n\n## Result\nEarlier work.\n",
                      parent=999, tags=["prog-result"])
        external = [record]
    case = trigger_case(tmp_path, monkeypatch, packet=packet, rows=rows, external=external, age=100)
    heading = "PARTIAL" if record_kind.endswith("partial") else "Result" if record_kind.endswith("result") else "Dated continuation"
    # Meaningful work happens after the successful cut, while the report is
    # live. Archival follows it; no immutable archive is edited by this fixture.
    record["note"] += f"\n## {heading}\n{continuation}\n"
    record["modified_at"] = NOW - 50
    if record_kind == "registry-report":
        case.rows = [source for source in case.rows if source["id"] != record["id"]]
        record.update(parent_id=uid(888), archived=True, archive_file="fixture-only.json")
        case.external.append(record)
    shown, early, _ = observe_trigger(case)
    assert shown["at"] == NOW - 100 and early.get("noGeneration")
    assert case.calls == {"writer": [], "research": [], "quota": []}
    assert case.cache.load_entry(case.key)["account"] == case.before["account"]

    due_at = NOW + 3500  # exactly one hour after the prior successful generation
    _, normal, wf = observe_trigger(case, now=due_at)
    normal_entry = case.cache.load_entry(case.key)
    normal_counts = {name: len(calls) for name, calls in case.calls.items()}
    # The explicit-refresh control sees precisely the same source arrangement.
    _, refreshed, _ = observe_trigger(case, now=due_at + 1, refresh=True)
    assert refreshed["state"] == "ready" and refreshed["localPublished"]
    assert len(case.calls["writer"]) == normal_counts["writer"] + 1
    assert continuation in case.calls["writer"][-1]
    print("DIRECT_PRIMARY_WITNESS " + json.dumps({
        "record_kind": record_kind, "packet": packet,
        "normal_counts": normal_counts, "normal_no_generation": normal.get("noGeneration", False),
        "normal_cut_preserved": normal_entry["cut"] == case.before["cut"],
        "explicit_refresh_includes_record": continuation in case.calls["writer"][-1]}, sort_keys=True))
    assert normal_counts["writer"] == normal_counts["quota"] == 1
    assert normal_counts["research"] == 0
    assert normal["state"] == "ready" and normal["localPublished"]
    assert continuation in case.calls["writer"][0]
    assert normal_entry["purposeFingerprint"] == case.before["purposeFingerprint"]
    assert normal_entry["account"]["at"] == due_at
    version = normal_entry["cut"]["nodes"][record["id"]]
    assert version["inProgram"] is False and version["programRecord"] is True
    assert version["incorporated"] and version["fingerprint"] != case.before["cut"]["nodes"][record["id"]]["fingerprint"]
    assert version["modifiedAt"] == NOW - 50
    assert any(verb == "read" and params["node_handle"] == record["name"].split()[0] for _, verb, params in wf.calls)
    assert (normal["route"], normal["kind"]) == ("direct", "full") and not normal["regather"]
    assert normal_entry["deltaCount"] == 0 and normal_entry["lastFullAt"] == due_at
    if record_kind == "registry-report":
        assert "(archived)" in case.calls["writer"][0]


@pytest.mark.parametrize("packet", [True, False])
def test_unchanged_registry_report_recovered_from_archive_is_not_progress(tmp_path, monkeypatch, packet):
    rows, _ = program(2)
    case = trigger_case(tmp_path, monkeypatch, packet=packet, rows=rows)
    record = case.rows.pop()
    record.update(parent_id=uid(888), archived=True, archive_file="fixture-only.json", modified_at=NOW)
    case.external.append(record)
    _, result, wf = observe_trigger(case)
    assert result.get("noGeneration") and case.calls == {"writer": [], "research": [], "quota": []}
    assert case.cache.load_entry(case.key)["account"] == case.before["account"]
    recovered = asyncio.run(T.gather_program("[ap:PROG01]", wf=wf, previous_cut=case.before["cut"],
                                            delta=True, current=case.current))
    assert recovered["changed"] is False
    assert recovered["cut"]["nodes"][record["id"]]["programRecord"] is True
    assert recovered["cut"]["nodes"][record["id"]]["inProgram"] is False


@pytest.mark.parametrize("packet", [True, False])
@pytest.mark.parametrize("tag", ["prog-report", "prog-result"])
def test_unrelated_direct_reference_class_does_not_grant_primary_ownership(tmp_path, monkeypatch, packet, tag):
    rows, _ = program(1)
    rows[-1]["note"] += "\nNavigator account: [ap:EXTERN]\n"
    external = node(90, "EXTERN", "Another program's record", "Useful outside context, not this program's work.",
                    parent=999, tags=[tag])
    case = trigger_case(tmp_path, monkeypatch, packet=packet, rows=rows, external=[external])
    external.update(note="Changed unrelated record, still useful outside context.", modified_at=NOW)
    _, result, wf = observe_trigger(case)
    assert result.get("noGeneration") and case.calls == {"writer": [], "research": [], "quota": []}
    assert case.cache.load_entry(case.key)["account"] == case.before["account"]
    gathered = asyncio.run(T.gather_program("[ap:PROG01]", wf=wf, previous_cut=case.before["cut"],
                                           delta=True, current=case.current))
    assert gathered["changed"] is False and external["note"] not in gathered["text"]
    assert uid(90) not in gathered["cut"]["nodes"]  # only named, so never read: not the program's own


def test_full_refresh_owed_runs_after_useful_delta_and_resets_count(cache, monkeypatch):
    monkeypatch.setattr(R, "spawn_owner", lambda *a, **kw: (os.getpid(), R.process_start(os.getpid())))
    seed(cache, at=1000)
    run = requested(cache, json_mode=True)
    R._save_run(cache, run, kind="delta")
    calls = []
    def write(*a, **kw):
        calls.append(a)
        if len(calls) == 1:
            R._save_run(cache, run, fullOwed=True)
        return account(11000)
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, writer=write,
                                quota=lambda: (None, "quota"), clock=lambda: 11000))
    assert result["state"] == "ready" and len(calls) == 1
    assert cache.load_entry(run["key"])["deltaCount"] == 0
    # The owed full rebuild became its own fresh full run, never a second cycle on the published one.
    runs = [row for row in cache.runs()
            if row["key"] == run["key"] and row["runId"] != run["runId"] and not row.get("fixture")]
    assert len(runs) == 1 and runs[0]["kind"] == "full" and runs[0]["refresh"] is True


def test_research_cut_does_not_claim_unrendered_sources_were_incorporated():
    sources = bundle()
    sources["cut"]["nodes"]["one"].update(incorporated=True, handle="[ap:ONEONE]")
    cut = R._research_cut(sources, {"items": []}, {})
    assert not cut["nodes"]["one"]["incorporated"] and cut["nodes"]["one"]["deliberatelyOmitted"]
    selected = {"items": [{"status": "rendered", "calls": [{"family": "node", "verb": "read", "params": {"node_handle": "[ap:ONEONE]"}}]}]}
    assert R._research_cut(sources, selected, {})["nodes"]["one"]["incorporated"]


def test_owner_loss_during_sealed_call_is_not_a_duplicate_launch(cache):
    key, before = seed(cache, at=1000)
    run = requested(cache, json_mode=True)
    R._save_run(cache, run, state="summarizing")
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(),
                                writer=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("No duplicate writer")), clock=lambda: 11000))
    assert result["state"] == "failed" and "not replayed" in result["error"]
    assert cache.load_entry(key)["account"] == before["account"]


def test_detachment_real_pipe_draining_parent_does_not_wait_for_child(tmp_path):
    """Pre-fix inherited stdout makes communicate() wait for the sleeping owner."""
    output = tmp_path / "owner-finished"
    code = '''import subprocess,sys
from types import SimpleNamespace
from pathlib import Path
import oc_view_run as R
def spawn(argv, **kwargs):
    return subprocess.Popen([sys.executable, '-c', "import time; from pathlib import Path; time.sleep(1.5); Path(" + repr(sys.argv[1]) + ").write_text('done')"], **kwargs)
R.spawn_owner(SimpleNamespace(directory=Path(sys.argv[2])/'program', scratch=Path(sys.argv[2])/'scratch'), {'program':'program','runId':'run'}, popen=spawn)
print('initial result', flush=True)
'''
    env = {**os.environ, "PYTHONPATH": str(Path(R.__file__).parent)}
    started = time.monotonic()
    parent = subprocess.Popen([sys.executable, "-c", code, str(output), str(tmp_path)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env)
    stdout, stderr = parent.communicate(timeout=1)
    assert parent.returncode == 0 and stdout == b"initial result\n" and not stderr
    assert time.monotonic() - started < 1 and not output.exists()
    # Collect the exact owned child before removing test scratch.
    deadline = time.monotonic() + 4
    while not output.exists() and time.monotonic() < deadline:
        time.sleep(.05)
    assert output.read_text() == "done"


def _slot_job(root, queue, gate):
    gate.wait()
    with R.writer_slot(root):
        queue.put(("start", os.getpid(), time.monotonic()))
        time.sleep(.15)
        queue.put(("end", os.getpid(), time.monotonic()))


def test_writer_slots_are_six_across_processes_not_six_per_owner(tmp_path):
    ctx = multiprocessing.get_context("fork")
    queue, gate = ctx.Queue(), ctx.Event()
    workers = [ctx.Process(target=_slot_job, args=(tmp_path, queue, gate)) for _ in range(9)]
    for process in workers:
        process.start()
    gate.set()
    events = [queue.get(timeout=5) for _ in range(18)]
    for process in workers:
        process.join(timeout=5)
        assert process.exitcode == 0
    active, peak = 0, 0
    for event, _, _at in sorted(events, key=lambda x: x[2]):
        active += 1 if event == "start" else -1
        peak = max(peak, active)
    assert peak <= 6 and peak > 1 and active == 0


def test_a_no_chinese_request_never_joins_a_build_started_without_the_rule(cache):
    starts = lambda *a: (os.getpid(), R.process_start(os.getpid()))
    plain = requested(cache)
    assert "noChinese" not in plain
    guarded = R.request(cache, key=plain["key"], configuration=CONFIG, row=row_data(), now=10001, start=starts,
                        no_chinese=True)
    assert guarded["runId"] != plain["runId"] and guarded["noChinese"] is True
    # A plain request may join the guarded build: it is stricter, never looser.
    joined = R.request(cache, key=plain["key"], configuration=CONFIG, row=row_data(), now=10002,
                       start=lambda *a: (_ for _ in ()).throw(AssertionError("No duplicate owner")))
    assert joined["runId"] == guarded["runId"]
    again = R.request(cache, key=plain["key"], configuration=CONFIG, row=row_data(), now=10003, no_chinese=True,
                      start=lambda *a: (_ for _ in ()).throw(AssertionError("No duplicate owner")))
    assert again["runId"] == guarded["runId"]


def observe_with(cache, **kw):
    return R.observe(row(), window(), model=CONFIG["model"], effort="high", cache=cache, now=10000, json_mode=True,
                     live_reader=lambda *a, **k: {"text": "", "messages": []},
                     start=lambda *a: (os.getpid(), R.process_start(os.getpid())), **kw)


def company_facing_cache(tmp_path):
    """Sample Swarm's cache, company-facing only through the engine's durable truth (W6, the old dict is gone)."""
    from engine.store import Store
    with Store.open() as store:
        _seed_program_truth(store, ("[ap:SWSMP1]", "SWSMP1", SAMPLE_SWARM, "company_restricted"))
    return C.Cache(SAMPLE_SWARM, root=tmp_path / "v2", scratch=tmp_path / "scratch")


def test_a_company_facing_program_puts_every_build_under_the_rule_whoever_asks(cache, tmp_path, capsys):
    swarm = company_facing_cache(tmp_path)
    update = observe_with(swarm, research_agent="quick-glm53sub-high")["update"]  # no flag, a Chinese investigator
    assert update["noChinese"] is True and update["researchAgent"] == "quick-glm53sub-high"
    assert capsys.readouterr().err == ""  # The owner's start allow-list checks it; a view does not rewrite it.
    ordinary = observe_with(cache, research_agent="quick-glm53sub-high")["update"]
    assert "noChinese" not in ordinary and ordinary["researchAgent"] == "quick-glm53sub-high"


def test_the_flag_reaches_the_run_record_through_summarize_rows(cache, monkeypatch):
    seen = []
    monkeypatch.setattr(R, "observe", lambda row, window, **kw: seen.append(kw) or {"status": "skipped"})
    monkeypatch.delenv("OC_VIEW_NO_CHINESE", raising=False)
    S.summarize_rows([row()], window(), structured=True, research_agent="quick-ds41-flash", no_chinese=True)
    S.summarize_rows([row()], window(), structured=True)
    monkeypatch.setenv("OC_VIEW_NO_CHINESE", "1")
    S.summarize_rows([row()], window(), structured=True)
    assert [kw["no_chinese"] for kw in seen] == [True, False, True]
    assert seen[0]["research_agent"] == "quick-ds41-flash"


SEALED_OBSERVE = {"model", "effort", "hint", "mode", "refresh", "json_mode", "research_agent", "standalone", "no_chinese"}


def test_summarize_rows_passes_raw_seat_requests_and_size_to_the_owner(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(R, "observe", lambda row, window, **kw: seen.append(kw) or {"status": "skipped"})
    for twin in ("OC_VIEW_NO_CHINESE", "OC_VIEW_ANSWER_AGENT", "OC_VIEW_RESEARCH_AGENT", "OC_VIEW_HELPER_AGENT"):
        monkeypatch.delenv(twin, raising=False)
    S.summarize_rows([row(), row()], window(), structured=True)
    assert set(seen[0]) == SEALED_OBSERVE and seen[0]["mode"] == "summary"  # the standing account's call, unchanged
    assert seen[0]["research_agent"] is None and seen[0]["hint"] is None
    seen.clear()
    # A question without --tools is a tool question at the default size ([ap:UZA2ED] §4).
    S.summarize_rows([row()], window(), structured=True, hint="Q")
    assert set(seen[0]) == SEALED_OBSERVE | {"tools", "answer_agent", "helper_agent", "check_model", "combiner_model"}
    assert (seen[0]["mode"], seen[0]["tools"], seen[0]["research_agent"]) == (
        "tools", C.tool_numbers(None), None)
    seen.clear()
    S.summarize_rows([row()], window(), structured=True, hint=" \n\t")  # blank is no question
    assert seen[0]["mode"] == "summary" and set(seen[0]) == SEALED_OBSERVE
    seen.clear()
    S.summarize_rows([row(), row()], window(), structured=True, hint="Q", tools="medium", answer_agent="quick-nonesuch",
                     check_model="claude-haiku-5-5:max", combiner_model="claude-opus-5-5:low")
    assert capsys.readouterr().err == ""  # The owner resolves and warns once, before spending.
    assert len(seen) == 2 and seen[0] == seen[1] and set(seen[0]) == SEALED_OBSERVE | {
        "tools", "answer_agent", "helper_agent", "check_model", "combiner_model"}
    assert (seen[0]["mode"], seen[0]["tools"]) == ("tools", C.tool_numbers("medium"))
    assert (seen[0]["answer_agent"], seen[0]["helper_agent"], seen[0]["research_agent"]) == (
        "quick-nonesuch", "quick-ds41go-flash", None)
    assert (seen[0]["check_model"], seen[0]["combiner_model"]) == ("claude-haiku-5-5:max", "claude-opus-5-5:low")
    seen.clear()
    S.summarize_rows([row()], window(), structured=True, hint="Q", tools=True, no_chinese=True,
                     answer_agent="quick-glm53sub-max", helper_agent="quick-ds41go-flash")
    assert seen[0]["tools"] == C.tool_numbers(None) and seen[0]["no_chinese"] is True
    assert (seen[0]["answer_agent"], seen[0]["helper_agent"]) == ("quick-glm53sub-max", "quick-haiku55-high")


def test_observe_reads_other_modes_as_summary_and_carries_the_rule_and_raw_agent_requests(cache, tmp_path, capsys):
    assert observe_with(cache, mode="research")["update"]["mode"] == "summary"  # --research is gone
    assert observe_with(cache, hint="Q", mode="research")["update"]["mode"] == "tools"  # a question: tool mode
    swarm = company_facing_cache(tmp_path)
    update = observe_with(swarm, hint="Q", tools=C.tool_numbers("small"), answer_agent="quick-glm53sub-max",
                          helper_agent="quick-ds41go-flash", research_agent="quick-glm53sub-high")["update"]
    assert update["noChinese"] is True and update["mode"] == "tools"
    assert (update["answerAgent"], update["helperAgent"], update["researchAgent"]) == (
        "quick-glm53sub-max", "quick-haiku55-high", "quick-glm53sub-high")
    assert capsys.readouterr().err == ""


def test_an_old_research_receipt_and_entry_stay_readable(cache):
    """[ap:GMOCN3] §12: --research is gone; what it left (receipts, entries with mode research) still displays."""
    old = {"runId": "r" * 32, "mode": "research", "kind": "full", "state": "ready", "result": "[ap:ANSWER]",
           "markers": [], "usage": {}}
    assert R.update_wire(old)["result"] is None and R.update_wire(old)["doorbell"] is None  # never its answer AP
    assert R.update_wire({**old, "markers": ["[ap:WAITAP]"]})["result"] == "[ap:WAITAP]"
    seed(cache, mode="research")
    shown = observe_with(cache, probe={"changed": False})
    assert shown["status"] == "ready" and shown["text"].startswith(account()["text"])
    assert shown["cache"]["displayed"] == {"mode": "research", "hint": None} and shown["cache"]["focusMatched"]
    assert R._entry_after({"runId": "x", "program": PROGRAM, "mode": "summary", "kind": "full", "configuration": CONFIG},
                          {}, account(), {})["build"]["route"] is None  # a run without a route records none: no guess


# ------------------------------------------------------------------------- tool mode: the owner (piece 9)

TOOLS = C.tool_numbers(30_000)  # D 30K, S 24K, C 45K tokens: small enough to route a fixture either way
TOOL_CONFIG = {"mode": "tools", "policy": C.POLICY}
QUESTION = "Why did unit 3 change its approach, and what does the code do now?"
INDEX = ("### Other sources\n#### A · What its StageConfiguration names · [ap:STAGE1]\n"
         "- [ap:SKYVW1] · in this program's records · standing_inputs")
OUTSIDE = "OUTSIDE BODY: the code does X now; the Conductor said why (its word)."


def record(n, size, created):
    return {"id": f"{n:08x}-0000-4000-8000-000000000000", "handle": f"[ap:REC{n:03d}]", "class": "report",
            "title": f"Report {n}", "section": "history", "provenance": {"kind": "live"}, "ranges": [[1, 1]],
            "full": True, "lineCount": 1, "createdAt": created, "modifiedAt": created, "completed": None,
            "text": f"RECORD {n} " + "h" * size, "order": n}


def tool_packet(size=2_000, created=(1001, 1002, 1003)):
    """A deterministic packet as gather_program shapes it: orientation, history from its items (by UUID), overlays."""
    items = [record(n, size, at) for n, at in enumerate(created, 1)]
    history = "\n\n".join(T._render(item) for item in items)
    return {"program": PROGRAM, "handle": HANDLE, "title": "Meaningful program",
            "orientation": "### Card Purpose\nA useful result.", "history": history, "overlays": "",
            "text": "### Card Purpose\nA useful result.\n\n" + history, "items": items,
            "inventory": [{"id": item["id"]} for item in items],
            "cut": {"nodes": {item["id"]: {"fingerprint": "f", "incorporated": True, "handle": item["handle"]}
                              for item in items}},
            "coverage": {"status": "complete", "missing": [], "omissions": [], "gaps": []}, "registry": [],
            "purposeFingerprint": "same", "changed": True}


def handoff_render(packet_rows=(), outside_rows=((OUTSIDE,),), earlier=()):
    """A gatherer's tool-mode render shaped like render_handoff's: packet rows (by UUID) and outside rows aligned with
    their sections, text and outsideText composed by handoff_texts."""
    from oc_view_research import handoff_texts
    items, sections = [], []
    for item in packet_rows:
        body = item["text"]
        items.append({"order": len(items) + 1, "kind": "ap", "locator": item["handle"], "status": "rendered",
                      "characters": len(body), "packet": True, "uuid": item["id"]})
        sections.append(["ap", item["handle"], body, ""])
    for (body,) in outside_rows:
        items.append({"order": len(items) + 1, "kind": "file", "locator": "/scratch/dossier.md", "status": "rendered",
                      "characters": len(body), "packet": False})
        sections.append(["file", "/scratch/dossier.md", body, ""])
    rendered = {"items": items, "sections": sections, "name": "Meaningful program", "opening": "Selected.",
                "earlier": list(earlier), "gaps": [], "coverage": {"status": "complete", "missing": [], "gaps": []},
                "usage": {"gatherer": {"sessionId": "ses_gatherer"}}, "sessionId": "ses_gatherer",
                "gathererSocket": "[ap:GATHER]",
                "investigator": {"agent": "quick-grok47sub-xhigh", "model": "xai/grok-4.7", "effort": "xhigh",
                                 "requested": "quick-grok47sub-xhigh", "fallback": False}}
    rendered["text"], rendered["outsideText"] = handoff_texts(rendered)
    return rendered


ANSWERER = {"agent": "quick-opus55-xhigh", "model": "claude-opus-5-5", "effort": "xhigh", "sessionId": "cc-answer",
            "socket": "[ap:ANSWR1]", "toolCalls": 9, "asks": 2, "messages": 3, "completionTurn": False, "seconds": 660,
            "modelCalls": 14, "peakInputTokens": 200_000, "contextWindowTokens": 1_000_000,
            "usage": {"input": 2_000_000, "cacheRead": 100_000, "cacheWrite": 0, "output": 9_000}, "noChinese": False}


class ToolBuild:
    """Fake gatherer, answering agent and index for one tool run, recording what each saw."""

    def __init__(self, packet, rendered=None, *, answer_text="THE ANSWER: unit 3 changed approach because of X.",
                 answer_status="ready"):
        self.packet, self.rendered = packet, rendered if rendered is not None else handoff_render()
        self.answer_text, self.answer_status = answer_text, answer_status
        self.gathers, self.gatherers, self.prompts, self.answer_runs, self.indexes, self.writes = [], [], [], [], [], []

    async def gather(self, *a, **kw):
        self.gathers.append(kw)
        return copy.deepcopy(self.packet)

    async def sources(self, packet, *, wf, members, **kwargs):
        self.indexes.append({"members": members, "orientation": packet.get("orientation")})
        return {"text": INDEX, "entries": [{"part": "A", "kind": "handle", "locator": "[ap:SKYVW1]"}],
                "measure": {"characters": len(INDEX)}}

    async def research(self, run, packet, *, base=None, wf=None, progress=None):
        scratch = Path(run["scratch"])
        self.gatherers.append({"route": run.get("route"), "job": run.get("job"), "base": base,
                               "frozen": json.loads((scratch / "research-input.json").read_text(encoding="utf-8")),
                               "index": (scratch / "other-sources.md").read_text(encoding="utf-8"),
                               "thread": copy.deepcopy(run.get("thread")), "plan": run.get("plan"),
                               "threadFile": run.get("threadFile"), "resume": run.get("resumeGatherer")})
        await progress(phase="gathering", sessionId="ses_gatherer", gathererSocket="[ap:GATHER]",
                       manifestPath=str(scratch / "research-manifest.txt"),
                       gathererInputs={"packetPath": str(scratch / "deterministic-packet.txt"), "job": run.get("job")})
        return copy.deepcopy(self.rendered)

    async def answer(self, run, prompt, *, wf=None, progress=None):
        self.prompts.append(prompt)
        self.answer_runs.append(copy.deepcopy(run))
        await progress(phase="summarizing", answerAgent="quick-opus55-xhigh")
        await progress(answerSocket="[ap:ANSWR1]", answerSessionId="cc-answer")
        if self.answer_status != "ready":
            return {**S.summary_result("unavailable", model="claude-opus-5-5", effort="xhigh",
                                       error="Fixture: the answering agent failed"), "answerer": ANSWERER}
        return {"status": "ready", "error": None, "text": self.answer_text, "seconds": 660,
                "usage": {"input": 2_000_000, "cacheRead": 100_000, "cacheWrite": 0, "output": 9_000},
                "model": "claude-opus-5-5", "effort": "xhigh", "account": "personal",
                "route": {"backend": "claude", "seat": "cc-answer", "launcher": "oc_view.answer"}, "cached": False,
                "at": 11000, "answerer": ANSWERER}

    def writer(self, *a, **kw):
        self.writes.append(a)
        raise AssertionError("the sealed writer is never called in tool mode")

    def owner(self, cache, run, *, quota=None, trim=None):
        return asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=self.gather, researcher=self.research,
                                   answerer=self.answer, sources=self.sources, writer=self.writer,
                                   quota=quota or (lambda: (None, "Fixture quota")), clock=lambda: 11000))


def test_boom_ladders_are_saved_before_the_answering_rung_quota_check(tools_env, monkeypatch):
    import oc_seat_posture as posture
    calls = []
    monkeypatch.setattr(posture, "disabled", lambda: False)
    monkeypatch.setattr(posture, "read_bands", lambda: (calls.append("bands") or {"grok": "wall"}, "now", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: ({
        "boom_answerers": {"preferred": ["sol61-high"]},
        "boom_gatherers": {"preferred": ["grok47sub-xhigh"], "acceptable": ["glm54sub-max"]}}, posture.LADDERS_PAGE))
    cache = tools_env.cache
    observed = tool_observe(cache)
    run = cache.load_run(observed["update"]["runId"])
    build = ToolBuild(tool_packet())
    result = build.owner(cache, run, quota=lambda: pytest.fail("The resolved answering rung is not Claude."))
    assert result["state"] == "ready"
    assert calls == ["bands"]
    assert build.answer_runs[0]["seatChoices"]["answerer"] == ["quick-sol61-high"]
    assert build.answer_runs[0]["seatChoices"]["gatherer"] == ["quick-glm54sub-max"]


def test_a_walled_answering_ladder_stops_before_any_gatherer_spend(tools_env, monkeypatch):
    import oc_seat_posture as posture
    monkeypatch.setattr(posture, "disabled", lambda: False)
    monkeypatch.setattr(posture, "read_bands", lambda: ({"claude": "wall"}, "now", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: ({
        "boom_answerers": {"preferred": ["opus55-xhigh"]},
        "boom_gatherers": {"preferred": ["grok47sub-xhigh"]}}, posture.LADDERS_PAGE))
    cache = tools_env.cache
    observed = tool_observe(cache)
    run = cache.load_run(observed["update"]["runId"])
    build = ToolBuild(tool_packet())
    result = build.owner(cache, run)
    assert result["state"] == "failed" and "No open rung" in result["error"]
    assert build.gatherers == build.prompts == []


def test_a_claimed_answerer_is_collected_without_another_quota_admission(monkeypatch):
    import oc_view_answer
    monkeypatch.setattr(oc_view_answer, "answer_agent_choice", lambda *a, **k: pytest.fail("Already claimed."))
    assert R._claude_answerer({"seats": {"answerer": [{"session": None, "socket": "[ap:CLAIM]"}]}}) is False
    assert R._claude_answerer({"answerSessionId": "cc-already-started"}) is False


@pytest.fixture
def tools_env(cache, monkeypatch):
    import oc_view_research
    monkeypatch.setattr(R, "result_parent", lambda *a: asyncio.sleep(0, result="[ap:MGRDOC]"))
    monkeypatch.setattr(R, "_members_now", lambda members: [dict(m, status="idle") for m in members or []])
    monkeypatch.setattr(R, "_gatherer_asks", lambda sid: 2)
    trims = []

    async def trim(run, rendered, *, target_characters, **kw):
        trims.append(target_characters)
        raise RuntimeError("Fixture: the gatherer could not take the trim turn")
    monkeypatch.setattr(oc_view_research, "trim_research", trim)
    return SimpleNamespace(cache=cache, trims=trims)


def tool_observe(cache, hint=QUESTION, *, now=10000, start=None, refresh=False, probe=None, combiner=None, **kw):
    return R.observe(row(), window(), model=CONFIG["model"], effort="high", hint=hint, cache=cache, now=now,
                     json_mode=True, live_reader=lambda *a, **k: {"text": "", "messages": []}, refresh=refresh,
                     probe=probe, combiner=combiner or (lambda *a, **k: picks()),
                     start=start or (lambda *a: (os.getpid(), R.process_start(os.getpid()))),
                     tools=kw.pop("tools", TOOLS), **kw)


def seed_tool(cache, hint=QUESTION, *, at=9000, text="THE STORED TOOL ANSWER.", **kw):
    key = C.account_key(PROGRAM, hint, tools=True)
    entry = {"program": PROGRAM, "mode": "tools", "hint": hint, "configuration": TOOL_CONFIG,
             "account": {**account(at, text=text), "model": "claude-opus-5-5", "effort": "xhigh", "answerer": ANSWERER},
             "investigator": {"agent": "quick-grok47sub-xhigh", "model": "xai/grok-4.7", "effort": "xhigh",
                              "job": "outside", "asks": 2, "handoffTokens": 31},
             "build": {"route": "direct", "request": "tools", "tools": {**{k: TOOLS[k] for k in ("size", "budget", "selection", "ceiling")}, "handoff": 31}},
             "cut": {"nodes": {}}, "deltaCount": 0, "lastFullAt": at, "cardPurpose": R._purpose(row().card), **kw}
    cache.save_entry(key, entry)
    return key, entry


@pytest.mark.parametrize("size, route, job", [(2_000, "direct", "outside"), (30_000, "gathered", "select")])
def test_a_tool_run_always_gathers_on_its_route_and_never_calls_the_sealed_writer(tools_env, size, route, job):
    cache = tools_env.cache
    seed(cache)  # the standing account: shown meanwhile, never a question's base
    observed = tool_observe(cache)
    run = observed["update"]
    assert (run["mode"], run["configuration"], run["tools"]) == ("tools", TOOL_CONFIG, TOOLS)
    assert run["key"] == C.account_key(PROGRAM, QUESTION, tools=True) != C.account_key(PROGRAM, QUESTION)
    packet = tool_packet(size)
    selected = [] if route == "direct" else packet["items"][:1]
    build = ToolBuild(packet, handoff_render(selected))
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    assert (result["route"], result["job"], result["kind"]) == (route, job, "full")
    assert result["plan"]["budgetTokens"] == TOOLS["budget"]
    assert (result["plan"]["estimatedTokens"] <= TOOLS["budget"]) is (route == "direct")
    assert build.gathers[0]["earlier_records"] is True and build.gathers[0]["changes_cut"] is None
    # The gatherer always runs, after the index joined orientation and the packet was frozen for --measure.
    assert len(build.gatherers) == 1 and build.gatherers[0]["route"] == route and build.gatherers[0]["job"] == job
    assert build.gatherers[0]["base"] is None and build.gatherers[0]["index"] == INDEX
    assert build.gatherers[0]["frozen"]["packet"]["orientation"].endswith(INDEX)
    assert build.indexes[0]["members"] == [] and build.writes == []
    prompt = build.prompts[0]
    assert prompt.count(INDEX) == 1 and prompt.index(INDEX) < prompt.index(S.GATHERED_HEAD)
    assert S.GATHERED_HEAD + "\n" + S.GATHERED_FIRST_LINE in prompt and OUTSIDE in prompt
    assert prompt.rstrip().endswith(json.dumps(QUESTION, ensure_ascii=True))
    if route == "direct":
        assert all(item["text"] in prompt for item in packet["items"])  # the whole packet reaches the answering agent
    else:
        assert packet["items"][0]["text"] in prompt and packet["items"][2]["text"] not in prompt
        assert build.answer_runs[0]["packetPath"].endswith("deterministic-packet.txt")
    entry = cache.load_entry(run["key"])
    assert entry["mode"] == "tools" and entry["account"]["text"] == build.answer_text
    assert entry["build"]["request"] == "tools" and entry["build"]["route"] == route
    handed = C.opus_tokens(len(build.rendered["text"]) + len(build.rendered["outsideText"]))
    assert entry["build"]["tools"] == {"size": "30K", "budget": 30_000, "selection": 24_000, "ceiling": 45_000,
                                       "handoff": handed}
    assert entry["build"]["answerer"] == ANSWERER and entry["account"]["answerer"] == ANSWERER
    assert entry["investigator"] == {**build.rendered["investigator"], "job": job, "asks": 2, "handoffTokens": handed}
    assert result["usage"]["answerer"]["model"] == "claude-opus-5-5" and "sealed" not in result["usage"]
    # Shown afterwards with its provenance, in text and JSON.
    shown = tool_observe(cache, now=11001, start=lambda *a: pytest.fail("a stored tool answer starts no build"))
    lines = S.summary_lines(shown)
    assert lines[0].startswith(
        "🧰 Answer · claude-opus-5-5:xhigh (quick-opus55-xhigh) on Max · 9 tool calls · 2 asks · 11 min · "
        "context in use: 200K input tokens (largest single call; 20.0% of a 1.0M window) · "
        "total input: 2.1M tokens summed over all 14 model calls · 9K out")
    assert "cached from" in lines[0] and lines[1].startswith("   Investigated by xai/grok-4.7:xhigh (quick-grok47sub-xhigh)")
    assert lines[1].endswith(" · gathered outside the packet · 2 asks" if job == "outside" else
                             " · selected from the packet and gathered outside it · 2 asks")
    wire = S.summary_wire(shown)
    assert wire["mode"] == "tools" and wire["build"]["request"] == "tools" and wire["build"]["route"] == route
    assert wire["build"]["tools"]["ceiling"] == 45_000 and wire["answerer"] == ANSWERER
    assert wire["investigator"]["job"] == job and wire["investigator"]["asks"] == 2
    assert wire["update"]["state"] == "ready"


def orientation_item(n, kind, size, created, title):
    return {**record(n, size, created), "class": kind, "section": "orientation", "title": title, "conductor": 4,
            "handle": f"[ap:ORI{n:03d}]", "text": f"{kind.upper()} {n} " + "o" * size}


def test_a_tool_run_fits_an_extraordinarily_long_frame_to_half_its_ceiling_before_the_index_joins_it(tools_env):
    """§4 in the owner (_fit_frame): a frame over C / 2 sends the older current Brief by reference before the index is
    appended, so the index, the card and the newest Brief reach the gatherer and the answering agent; the receipt and
    the coverage record it."""
    cache = tools_env.cache
    run = tool_observe(cache)["update"]
    packet = tool_packet()
    frame = [orientation_item(51, "skyview", 9_000, 900, "SkyView"),
             orientation_item(52, "brief", 25_000, 901, "Older current Brief · rev 4"),
             orientation_item(53, "brief", 20_000, 902, "Newest current Brief")]
    packet["items"] = frame + packet["items"]
    packet["orientation"] = T.frame_text(row().card, frame)
    assert len(packet["orientation"]) > int(TOOLS["ceiling"] / 2 * C.CHARS_PER_TOKEN)
    build = ToolBuild(packet)
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    assert result["frameFit"]["byReference"] == ["[ap:ORI052]"] and result["frameFit"]["cropped"] == []
    shaped = build.gatherers[0]["frozen"]["packet"]["orientation"]
    assert shaped.endswith("\n\n" + INDEX) and build.indexes[0]["orientation"] + "\n\n" + INDEX == shaped
    assert shaped.startswith("### Card Purpose\n\n") and "- [ap:ORI052] · for -004 · rev 4 · " in shaped
    assert "BRIEF 52 " not in shaped and "BRIEF 53 " + "o" * 20_000 in shaped and "SKYVIEW 51 " + "o" * 9_000 in shaped
    prompt = build.prompts[0]
    assert prompt.count(INDEX) == 1 and "BRIEF 52 " not in prompt and "A current Brief by reference in the frame" in prompt


OC_SH = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"


def shell_calls(tool, commands):
    """A gatherer's transcript as its backend's reader returns it: one assistant message per shell call."""
    return [{"id": f"msg_{n}", "type": "assistant", "time": {"created": n}, "content": [
        {"type": "tool", "name": tool, "state": {"status": "completed", "input": {"command": command, "timeout": 20000}}}]}
        for n, command in enumerate(commands)]


def test_the_gatherers_asks_are_counted_from_a_claude_transcript(monkeypatch):
    """The investigator's ask count (piece 13's D1, [ap:H2DCKG]), Claude: a Bash call running `oc.sh ask` is one ask;
    a look at its --help (alone or in a chained command, as the live gatherers did), a --wait-on that collects an
    earlier ask and a read of oc_ask.py's code ask nothing."""
    sid = "cc-15d18cca-9b5c-4ec7-9092-b1a60c330450"
    transcript = shell_calls("Bash", [
        f"git -C /tmp/w status -sb && echo \"==== ASK HELP ====\" && {OC_SH} ask --help 2>&1 | head -100",
        f"{OC_SH} ask \"[ap:PROGRM]\" --max 540 --when-idle 300 --check-answer <<'EOF'\nWhy did unit 3 change?\nEOF",
        f"{OC_SH} ask --wait-on 5f1c0e2a-1111-2222-3333-444444444444 --max 540",
        "rg -n 'def ask' /tmp/w/scripts/oc_ask.py"])
    monkeypatch.setattr("oc_claude_view.messages", lambda eid: transcript if eid == sid else [])
    assert R._gatherer_asks(sid) == 1


def test_the_gatherers_asks_are_counted_from_an_opencode_history(monkeypatch):
    """The same count on OpenCode, whose shell tool is `shell`, not Bash (it read 0 for every OpenCode gatherer): a
    question that mentions --wait-on or --help in its heredoc is still an ask; only the ask's own arguments decide."""
    sid = "ses_e20b28abeffeZmIobLKg2HV1Bc"
    history = shell_calls("shell", [
        f"{OC_SH} ask --help 2>&1 | head -100",
        f"{OC_SH} ask \"[ap:PROGRM]\" --max 540 --when-idle 300 --check-answer --check-model claude-haiku-5-5:xhigh "
        "<<'EOF'\nI am the boom's gatherer for a question about this program; I only read.\nEOF",
        f"{OC_SH} ask cc-1 --max 540 --when-idle 300 --check-answer <<'EOF'\nWhat did its --wait-on and --help "
        "lines print?\nEOF",
        f"{OC_SH} ask --wait-on msg_1df531e66001BvJJLIp880c0Ex --max 540"])
    monkeypatch.setattr("oc_common.oc_messages", lambda session: history if session == sid else [])
    assert R._gatherer_asks(sid) == 2


def test_a_tool_ceiling_drops_selected_packet_evidence_oldest_record_first_never_the_index_or_outside(tools_env):
    cache = tools_env.cache
    run = tool_observe(cache)["update"]
    # Three selected records of 40K characters (the manifest lists the newest first) and the outside hand-off:
    # far over C (45K tokens, about 99K characters) with the frame.
    packet = tool_packet(40_000, created=(3000, 2000, 1000))
    build = ToolBuild(packet, handoff_render(packet["items"], ((OUTSIDE + " " + "o" * 20_000,),)))
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    ceiling = result["ceiling"]
    assert tools_env.trims and "error" in ceiling["trim"]  # 1 · the trim turn first; it failed here
    assert [row["locator"] for row in ceiling["dropped"]] == ["[ap:REC003]", "[ap:REC002]"]  # 2 · oldest record first
    assert ceiling["currentCropped"] == 0 and ceiling["earlierDropped"] == [] and ceiling["ceiling"] == 45_000
    prompt = build.prompts[0]
    assert C.opus_tokens(prompt) <= TOOLS["ceiling"] == ceiling["ceiling"] and ceiling["after"] <= 45_000
    assert INDEX in prompt and OUTSIDE + " " + "o" * 20_000 in prompt  # never the index or the outside hand-off
    assert packet["items"][0]["text"] in prompt and packet["items"][2]["text"] not in prompt
    assert "were dropped oldest-first to fit the answering agent's ceiling" in prompt
    assert "Dropped to fit the writer's ceiling: 2" in prompt  # recorded in coverage
    assert cache.load_entry(run["key"])["build"]["ceiling"]["dropped"] == ceiling["dropped"]


def test_a_direct_tool_ceiling_drops_the_packet_s_oldest_history_and_keeps_the_outside_hand_off(tools_env):
    cache = tools_env.cache
    run = tool_observe(cache)["update"]
    packet = tool_packet(20_000)  # about 28K tokens: under D, so direct
    outside = OUTSIDE + " " + "q" * 45_000
    build = ToolBuild(packet, handoff_render((), ((outside,),)))
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    assert result["route"] == "direct" and [row["handle"] for row in result["ceiling"]["dropped"]] == ["[ap:REC001]"]
    prompt = build.prompts[0]
    assert C.opus_tokens(prompt) <= TOOLS["ceiling"] and outside in prompt and INDEX in prompt
    assert packet["items"][0]["text"] not in prompt and packet["items"][2]["text"] in prompt


def test_the_tool_ceiling_s_last_resort_drops_the_oldest_earlier_answer_and_keeps_the_newest(tools_env):
    cache = tools_env.cache
    seed(cache)
    keys = [seed(cache, hint=f"Earlier question {n}?", at=9000 + n,
                 account=account(9000 + n, text=f"EARLIER ANSWER {n} " + "e" * 40_000))[0] for n in range(3)]
    observed = tool_observe(cache, "Following up on all three: and then?", combiner=lambda *a, **k: picks(*keys))
    run = observed["update"]
    assert run["thread"]["selected"] == keys and run["thread"]["selectedBy"] == "combiner"
    build = ToolBuild(tool_packet(500), handoff_render(()))
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    assert result["route"] == "gathered"  # the picks count against the budget
    assert build.gatherers[0]["threadFile"] and build.gatherers[0]["thread"]["block"] == ""  # all three attached
    ceiling = result["ceiling"]
    assert ceiling["dropped"] == [] and ceiling["earlierDropped"] == [keys[0]]  # 4 · the oldest earlier answer
    prompt = build.prompts[0]
    assert "EARLIER ANSWER 0 " not in prompt and "EARLIER ANSWER 1 " in prompt and "EARLIER ANSWER 2 " in prompt
    thread = cache.load_entry(run["key"])["thread"]
    assert thread["related"] == keys[1:] and [row["key"] for row in thread["attached"]] == keys[1:]
    assert [row["key"] for row in thread["dropped"]] == [keys[0]] and thread["selectedBy"] == "combiner"
    assert [row["n"] for row in thread["offered"]] == [1, 2, 3] and all("path" not in row for row in thread["offered"])
    shown = tool_observe(cache, "Following up on all three: and then?", now=11001,
                         start=lambda *a: pytest.fail("a stored tool answer starts no build"))
    assert any("built with 2 earlier question(s)" in line and "(1 older dropped for size)" in line
               for line in S.summary_lines(shown))
    wire = S.summary_wire(shown)
    assert wire["thread"]["selectedBy"] == "combiner" and [row["n"] for row in wire["thread"]["offered"]] == [1, 2, 3]


def test_the_gatherer_s_earlier_n_lines_attach_offered_answers_whole(tools_env):
    cache = tools_env.cache
    seed(cache)
    keys = [seed(cache, hint=f"Earlier question {n}?", at=9000 + n,
                 account=account(9000 + n, text=f"EARLIER ANSWER {n} " + "e" * 60_000))[0] for n in range(3)]
    run = tool_observe(cache, "And then?", combiner=lambda *a, **k: pytest.fail("past the guard: no call"))["update"]
    assert run["thread"]["bypass"] is True and run["thread"]["selectedBy"] == "gatherer"
    build = ToolBuild(tool_packet(500), handoff_render((), earlier=[3]))
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    offered = build.gatherers[0]["thread"]
    assert offered["block"].startswith(S.OFFER_HEAD.splitlines()[0])
    assert all(Path(row["path"]).name == f"{row['n']:02d}.md" for row in offered["offered"])
    prompt = build.prompts[0]
    assert ("EARLIER ANSWER 2 " + "e" * 60_000) in prompt and "EARLIER ANSWER 0 " not in prompt
    thread = cache.load_entry(run["key"])["thread"]
    assert thread["related"] == [keys[2]] and thread["earlier"] == [3]


def test_a_stored_tool_answer_is_shown_in_its_hour_brought_up_to_date_past_it_and_refresh_rebuilds_it(cache):
    """B3 ([ap:NO3P6I] §1.8): within its hour a stored tool answer is shown and nothing starts, whatever the probe;
    past it one update run checks the records (kind delta), the stored answer shown meanwhile with its age; --refresh
    is the one explicit full build. (Before B3 a stored tool answer was never rebuilt on its own.)"""
    key, entry = seed_tool(cache, at=1000)
    never = lambda *a: pytest.fail("a stored tool answer starts no build inside its hour")  # noqa: E731
    for probe in ({"changed": True}, {"changed": None}, {"changed": True, "purposeChanged": True}):
        shown = tool_observe(cache, now=1000 + 3599, probe=probe, start=never)
        assert shown["cache"]["focusMatched"] and shown["cache"]["action"] == "hit" and shown["update"] is None
        assert shown["text"].startswith("THE STORED TOOL ANSWER.")
        assert shown["cache"]["reason"] == "Within the hour of this answer: the stored answer."
    assert not any("Answered" in line for line in S.summary_lines(tool_observe(cache, now=4000, start=never)))
    started = []
    starter = lambda *a: started.append(a) or (os.getpid(), R.process_start(os.getpid()))  # noqa: E731
    updated = tool_observe(cache, now=100_000, start=starter)  # 27.5 hours later
    assert len(started) == 1 and updated["update"]["kind"] == "delta" and updated["update"]["base"]["key"] == key
    assert updated["cache"]["updating"] is True and "THE STORED TOOL ANSWER." in updated["text"]
    assert "   Answered 27 hours ago." in S.summary_lines(updated)
    R._save_run(cache, updated["update"], state="ready", finishedAt=100_001)  # its check ended
    rebuilt = tool_observe(cache, now=100_002, refresh=True, start=starter)
    assert len(started) == 2 and rebuilt["update"]["kind"] == "full" and rebuilt["update"]["refresh"] is True
    assert rebuilt["text"].startswith("This answer (") and "THE STORED TOOL ANSWER." in rebuilt["text"]  # meanwhile


def test_a_tool_answer_s_delta_runs_no_gatherer_and_records_no_route(tools_env):
    """A question's delta (one answering seat, no gatherer) records no route: its kind 'delta' says what it is, and the
    store's route CHECK admits only NULL, 'direct' or 'gathered' (W4-C). Writing route 'delta' failed every delta."""
    cache = tools_env.cache
    base_cut = {"nodes": {record(1, 1, 1001)["id"]: {"fingerprint": "f", "incorporated": True}}}
    key, _ = seed_tool(cache, at=1000, cut=base_cut)
    updated = tool_observe(cache, now=100_000)
    assert updated["update"]["kind"] == "delta"
    run = cache.load_run(updated["update"]["runId"])
    changed = [record(9, 400, 50_000)]
    changes = {"changed": True, "text": "\n\n".join(T._render(item) for item in changed), "items": changed,
               "cut": {"nodes": {changed[0]["id"]: {"fingerprint": "new", "incorporated": True}}},
               "coverage": {"status": "complete", "missing": [], "omissions": [], "gaps": []}}
    build = ToolBuild({**tool_packet(500), "changes": changes})
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    stored = cache.load_run(run["runId"])
    assert (stored["kind"], stored["route"]) == ("delta", None) and not build.gatherers
    entry = cache.load_entry(key)
    assert (entry["build"]["kind"], entry["build"]["route"], entry["deltaCount"]) == ("delta", None, 1)


def test_a_failed_tool_key_waits_its_hour_then_builds(cache):
    key = C.account_key(PROGRAM, QUESTION, tools=True)
    cache.save_entry(key, {"program": PROGRAM, "mode": "tools", "hint": QUESTION, "configuration": TOOL_CONFIG,
                           "attempt": {"state": "failed", "at": 9000, "nextAutomaticAt": 12600, "error": "x"}})
    assert tool_observe(cache, now=10000, start=lambda *a: pytest.fail("inside the hour"))["update"] is None
    assert tool_observe(cache, now=12700)["update"]["kind"] == "focus"


def test_while_a_tool_answer_builds_the_same_words_ordinary_answer_is_shown_else_the_standing_account(cache):
    seed(cache)
    seed(cache, hint="Another question?", at=9500, account=account(9500, text="ANOTHER QUESTION'S ANSWER."))
    standing = tool_observe(cache)
    assert standing["cache"]["action"] == "fallback" and standing["cache"]["displayed"] == {"mode": "summary", "hint": None}
    assert standing["text"].startswith("Showing the standing account; the tool answer to this question is not ready yet.")
    seed(cache, hint=QUESTION, at=8000, account=account(8000, text="THE SEALED ANSWER TO THESE WORDS."))
    same = tool_observe(cache, now=10001)
    assert same["cache"]["displayed"] == {"mode": "summary", "hint": QUESTION} and not same["cache"]["focusMatched"]
    assert same["text"].startswith("Showing the ordinary answer to these same words (the sealed writer's); the tool "
                                   "answer to this question is not ready yet.\n\nTHE SEALED ANSWER TO THESE WORDS.")
    assert same["update"]["runId"] == standing["update"]["runId"]  # the one build is joined, not doubled
    assert S.summary_lines(same)[0].startswith("🧭 Summary ·")  # the fallback keeps its own provenance


def test_with_no_standing_account_a_tool_question_shows_no_stand_in_never_another_question_s_answer(cache):
    """Piece 13's D5 ([ap:H2DCKG]): while a tool answer builds on a program with no standing account, nothing stands
    in (only the building line), never the newest answer to another question ([ap:GMOCN3] §2.3, the Help)."""
    seed(cache, hint="Another question?", at=9500, account=account(9500, text="ANOTHER QUESTION'S ANSWER."))
    seed_tool(cache, hint="A third question?", at=9600, text="ANOTHER TOOL ANSWER.")
    shown = tool_observe(cache)
    assert shown["status"] == "skipped" and shown["text"] is None and shown["cache"]["displayed"] is None
    assert shown["cache"]["action"] == "pending" and shown["update"]["state"] == "launching"
    assert "no standing account to show meanwhile" in shown["error"]
    assert not any("ANOTHER" in line for line in S.summary_lines(shown))
    # The same words' ordinary answer still stands in.
    seed(cache, hint=QUESTION, at=8000, account=account(8000, text="THE SEALED ANSWER TO THESE WORDS."))
    assert tool_observe(cache, now=10001)["text"].startswith("Showing the ordinary answer to these same words")
    # With no question, the standing account's own request keeps its fallback exactly as before.
    standing = observe_with(cache)
    assert standing["text"].startswith("Showing the answer to another question; the current standing account is not "
                                       "ready yet.\n\nANOTHER TOOL ANSWER.")


def test_a_tool_request_carries_its_choices_outside_the_configuration_so_none_splits_a_key(cache):
    first = tool_observe(cache, answer_agent="quick-sol61-low", helper_agent="quick-ds41go-flash",
                         check_model="claude-haiku-5-5:high", combiner_model="claude-opus-5-5:low",
                         research_agent="quick-grok47sub-xhigh")["update"]
    assert first["configuration"] == TOOL_CONFIG and first["mode"] == "tools"
    assert (first["tools"], first["answerAgent"], first["helperAgent"], first["checkModel"], first["combinerModel"],
            first["researchAgent"]) == (TOOLS, "quick-sol61-low", "quick-ds41go-flash", "claude-haiku-5-5:high",
                                        "claude-opus-5-5:low", "quick-grok47sub-xhigh")
    joined = tool_observe(cache, now=10001, tools=C.tool_numbers("large"), answer_agent="quick-opus55-xhigh",
                          start=lambda *a: pytest.fail("the same key joins the one build"))["update"]
    assert joined["runId"] == first["runId"]
    assert R.typed_marker(first).count('"mode": "tools"') == 1
    assert R.update_wire({**first, "markers": ["[ap:WAITAP]"]})["doorbell"]["target"] == "[ap:WAITAP]"
    assert tool_observe(cache, "Another question?", mode="tools", tools=None)["update"]["tools"] == C.tool_numbers(None)


def test_a_text_caller_of_a_tool_run_gets_a_wait_marker_like_an_ordinary_one(cache):
    marked = []
    shown = R.observe(row(), window(), model=CONFIG["model"], effort="high", hint=QUESTION, cache=cache, now=10000,
                      live_reader=lambda *a, **k: {"text": "", "messages": []}, combiner=lambda *a, **k: picks(),
                      start=lambda *a: (os.getpid(), R.process_start(os.getpid())), tools=TOOLS,
                      marker=lambda cache, run: marked.append(run["mode"]) or {**run, "markers": ["[ap:WAITAP]"]})
    assert marked == ["tools"] and shown["update"]["markers"] == ["[ap:WAITAP]"]


def test_an_owner_restarted_mid_answer_collects_its_gatherer_and_answering_seat(tools_env):
    cache = tools_env.cache
    run = tool_observe(cache)["update"]
    scratch = cache.scratch / run["runId"]
    scratch.mkdir(parents=True)
    packet = {**tool_packet(), "orientation": "### Card Purpose\nA useful result.\n\n" + INDEX}
    (scratch / "research-input.json").write_text(json.dumps({"packet": packet}), encoding="utf-8")
    (scratch / "other-sources.md").write_text(INDEX, encoding="utf-8")
    R._save_run(cache, run, scratch=str(scratch), state="summarizing", route="direct", job="outside",
                plan={"estimatedTokens": 900}, sessionId="ses_gatherer", gathererSocket="[ap:GATHER]",
                manifestPath=str(scratch / "research-manifest.txt"), answerSocket="[ap:ANSWR1]",
                answerSessionId="cc-answer")
    build = ToolBuild(tool_packet())
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    assert build.gathers == [] and build.indexes == [] and build.gatherers[0]["resume"] is True
    assert build.answer_runs[0]["answerSessionId"] == "cc-answer" and build.prompts[0].count(INDEX) == 1


def test_the_max_quota_is_checked_only_for_a_claude_answering_agent(tools_env):
    cache = tools_env.cache
    refused = []
    claude = tool_observe(cache)["update"]
    result = ToolBuild(tool_packet()).owner(cache, claude, quota=lambda: refused.append(1) or ("the Max quota is exhausted", "q"))
    assert result["state"] == "failed" and result["quotaRefused"] and refused == [1]
    assert cache.load_entry(claude["key"])["attempt"]["quotaRefused"] is True
    other = tool_observe(cache, "Another question?", answer_agent="quick-grok47sub-xhigh")["update"]
    build = ToolBuild(tool_packet())
    result = build.owner(cache, other, quota=lambda: pytest.fail("no Max quota check for an OpenCode answering agent"))
    assert result["state"] == "ready", result.get("error")
    assert "not a Claude seat" in (build.answer_runs[0].get("quota") or "")


def test_a_failed_answering_agent_fails_the_build_and_waits_its_hour(tools_env):
    cache = tools_env.cache
    run = tool_observe(cache)["update"]
    result = ToolBuild(tool_packet(), answer_status="failed").owner(cache, run)
    assert result["state"] == "failed" and "the answering agent failed" in result["error"]
    assert result["nextAutomaticAt"] == 11000 + 3600 and result["answerSessionId"] == "cc-answer"
    assert tool_observe(cache, now=11500, start=lambda *a: pytest.fail("inside the hour"))["update"]["state"] == "failed"


def test_a_partial_answer_stays_labelled_in_the_cache_and_in_print(tools_env):
    cache = tools_env.cache
    run = tool_observe(cache)["update"]
    text = "Partial answer — Important work remains unchecked.\n\nI checked desktop, not phone."
    build = ToolBuild(tool_packet(), answer_text=text)
    fake_answer = build.answer

    async def partial(*args, **kwargs):
        result = await fake_answer(*args, **kwargs)
        return {**result, "answerer": {**result["answerer"], "partialReason": "unchecked"}}
    build.answer = partial
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    shown = tool_observe(cache, now=11500, start=lambda *a: pytest.fail("no rebuild"))
    assert shown["cached"] and shown["text"] == text
    lines = S.summary_lines(shown)
    assert lines[0].startswith("🧰 Partial answer ·")
    assert "context in use: 200K input tokens" in lines[0] and "summed over all 14 model calls" in lines[0]
    assert "cached from" in lines[0] and "   Partial answer — Important work remains unchecked." in lines
    assert S.summary_wire(shown)["answerer"]["partialReason"] == "unchecked"


@pytest.mark.parametrize("size", [2_000, 30_000])
def test_incomplete_research_reaches_the_answerer_and_stays_labelled_in_the_cache(tools_env, size):
    cache = tools_env.cache
    run = tool_observe(cache)["update"]
    packet = tool_packet(size)
    rendered = handoff_render(packet["items"][:1])
    rendered["investigator"]["researchIncomplete"] = True
    rendered["investigator"]["end"] = {"phase": "attention", "category": "context"}
    rendered["investigator"]["reasons"] = ["A native context stop."]
    build = ToolBuild(packet, rendered)
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    assert "**Research incomplete** — The gatherer stopped before finishing." in build.prompts[0]
    assert OUTSIDE in build.prompts[0]
    entry = cache.load_entry(run["key"])
    assert entry["investigator"]["researchIncomplete"] is True
    shown = tool_observe(cache, now=11500, start=lambda *a: pytest.fail("no rebuild"))
    lines = S.summary_lines(shown)
    assert lines[0].startswith("🧰 Answer ·") and "cached from" in lines[0]
    assert lines[1].startswith("   Investigated by ") and "; Research incomplete (context)" in lines[1]
    assert "A native context stop." in lines[1]
    assert S.summary_wire(shown)["investigator"]["researchIncomplete"] is True


@pytest.mark.parametrize("previous", [True, False])
def test_a_confirmed_answer_stop_explains_refresh_and_keeps_the_previous_answer(tools_env, previous):
    cache = tools_env.cache
    if previous:
        key, entry = seed_tool(cache)
    run = tool_observe(cache, refresh=previous)["update"]
    build = ToolBuild(tool_packet())

    async def stopped(*args, **kwargs):
        return S.summary_result("unavailable", error="No new answer: context window exceeded")
    build.answer = stopped
    result = build.owner(cache, run)
    assert result["state"] == "failed" and result["nextAutomaticAt"] == 14600
    shown = tool_observe(cache, now=11500, start=lambda *a: pytest.fail("no automatic retry"))
    lines = S.summary_lines(shown)
    assert lines[0] == "⚠️ No new answer: context window exceeded. Ask the same question with --refresh to try now."
    if previous:
        assert cache.load_entry(key)["account"] == entry["account"]
        assert lines[1] == "Showing the previous saved answer." and lines[2].startswith("🧰 Answer ·")
        assert "   THE STORED TOOL ANSWER." in lines
    else:
        assert shown["status"] == "unavailable" and not (cache.load_entry(run["key"]) or {}).get("account")
        assert all("previous saved answer" not in line and "Summary unavailable" not in line for line in lines)


def test_the_sealed_boom_reads_its_earlier_records_and_never_starts_tool_agents(cache):
    seen = []

    async def gather(*a, **kw):
        seen.append(kw)
        return bundle()
    run = requested(cache, json_mode=True)
    result = asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather, writer=lambda *a, **k: account(11000),
                                 quota=lambda: (None, "q"), clock=lambda: 11000,
                                 answerer=lambda *a, **k: pytest.fail("no answering agent for the sealed boom"),
                                 sources=lambda *a, **k: pytest.fail("no other-sources index for the sealed boom")))
    assert result["state"] == "ready" and seen[0]["earlier_records"] is True  # Dan's ruling 1 ([ap:FAALZ9])
    entry = cache.load_entry(run["key"])
    assert "tools" not in entry["build"] and "answerer" not in entry["build"] and "investigator" not in entry
    assert not {"tools", "answerAgent", "helperAgent", "checkModel", "combinerModel"} & set(cache.load_run(run["runId"]))


def test_members_get_their_liveness_at_build_time(monkeypatch):
    import oc_claude_view
    import oc_client
    import oc_meta
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude, MemoryOpenCode
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store
    busy = "cc-11111111-1111-4111-8111-111111111111"
    idle = "cc-22222222-2222-4222-8222-222222222222"
    monkeypatch.setattr(oc_client, "oc_status", lambda: (True, {"ses_busy": "busy"}))
    monkeypatch.setattr(oc_claude_view, "inventory", lambda *a, **k: {"ok": True, "status": {busy: "busy"}})
    members = [{"id": "ses_busy"}, {"id": "ses_idle"}, {"id": busy}, {"id": idle}]

    def open_meta(**kwargs):
        cc = MemoryClaude([{"id": sid, "owner": "host", "state": "ready"} for sid in (busy, idle)])
        cc.records[busy] = {"phase": "running"}
        oc = MemoryOpenCode([{"id": sid} for sid in ("ses_busy", "ses_idle")])
        oc.busy.add("ses_busy")
        store = make_meta_store(sessions=[make_card1(m["id"], phase="running" if m["id"] in ("ses_busy", busy) else "done")
                                          for m in members])
        return Meta(store, Seats(store), feeds={"claude": cc, "opencode": oc}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    assert [m["status"] for m in R._members_now(members)] == ["busy", "idle", "busy", "idle"]
    assert "status" not in members[0]  # the request's row is left as it was
    monkeypatch.setattr(oc_client, "oc_status", lambda: (False, {}))
    monkeypatch.setattr(oc_claude_view, "inventory", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no host")))
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: (_ for _ in ()).throw(OSError("Room unavailable")))
    assert all("status" not in m for m in R._members_now(members))  # unknown stays unknown, never idle


def test_tool_mode_s_ceiling_never_drops_a_decision_and_the_sealed_writer_s_drops_stay_as_they_were():
    """Dan's open call 2: tool mode's oldest-first drop at the ceiling C never takes a DECISION (the direct route by
    its class, the gathered route by the packet's DECISION uuids); the standing account's drop is unchanged."""
    def item(number, kind):
        row = {"id": f"{number}{number}{number}{number}{number}{number}{number}{number}-0000-4000-8000-000000000000",
               "name": f"[ap:N{number:05d}] {kind} {number}", "title": f"{kind} {number}", "parent_id": None,
               "note": "x" * 1000, "created_at": number, "modified_at": number, "completed": False, "order": number}
        return T._item(row, kind, "history")
    items = [item(1, "decision"), item(2, "report"), item(3, "report")]
    tool = R._drop_oldest({"items": list(items), "cut": {"nodes": {}}}, 1500, direct=True, tools=True)
    assert [row["class"] for row in tool] == ["report", "report"]
    sealed = R._drop_oldest({"items": list(items), "cut": {"nodes": {}}}, 1500, direct=True)
    assert [row["class"] for row in sealed] == ["decision", "report"]
    rendered = {"sections": [("ap", "[ap:A]", "a" * 1000, ""), ("ap", "[ap:B]", "b" * 1000, "")], "name": "Boom",
                "opening": "Selected.", "items": [{"packet": True, "uuid": "u1", "status": "rendered", "locator": "[ap:A]",
                                                   "kind": "ap"},
                                                  {"packet": True, "uuid": "u2", "status": "rendered", "locator": "[ap:B]",
                                                   "kind": "ap"}]}
    dropped = R._drop_oldest(rendered, 500, direct=False, tools=True, created={"u1": 1, "u2": 2}, keep={"u1"})
    assert [row["locator"] for row in dropped] == ["[ap:B]"]


def test_claude_answerer_quota_refusal_steps_down_to_neon_backup_rung(tools_env, monkeypatch):
    """When posture has not yet walled Claude so Opus is rung 0 and Neon is rung 1, a Max quota refusal records
    the refused Claude rung and steps down to Neon instead of failing with quotaRefused."""
    import oc_seat_posture as posture
    monkeypatch.setattr(posture, "disabled", lambda: False)
    monkeypatch.setattr(posture, "read_bands", lambda: ({"claude": "hot", "neon": "hot", "grok": "wall"}, "now", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: ({
        "boom_answerers": {"preferred": ["opus55-xhigh"], "acceptable": ["neon-xhigh"], "last_resort": ["sol61-xhigh"]},
        "boom_gatherers": {"preferred": ["grok47sub-xhigh"], "acceptable": ["glm54sub-max"]}}, posture.LADDERS_PAGE))
    cache = tools_env.cache
    observed = tool_observe(cache)
    run = cache.load_run(observed["update"]["runId"])
    build = ToolBuild(tool_packet())
    result = build.owner(cache, run, quota=lambda: ("the Max quota is exhausted; no summary sent", "🔋 Max quota: 100%"))
    assert result["state"] == "ready", result.get("error")
    assert not result.get("quotaRefused")
    assert "stepped down to quick-neon-xhigh" in (result.get("quota") or "")
    answer_run = build.answer_runs[0]
    assert answer_run["seatChoices"]["answerer"] == ["quick-opus55-xhigh", "quick-neon-xhigh"]
    refused_row = answer_run["seats"]["answerer"][0]
    assert refused_row["rung"] == 0 and refused_row["agent"] == "quick-opus55-xhigh"
    assert refused_row["failed"] is True
    assert refused_row["end"] == {"phase": "attention", "category": "quota"}
    assert refused_row["reasons"] == ["the Max quota is exhausted; no summary sent"]


# --------------------------------------------------------------------------- W4-C Chain 1 Track A regressions

def _owner_at(cache, run, clock, *, writer=None):
    """Run the owner at one fixture clock with the sealed writer stubbed (raise to prove it never runs)."""
    return asyncio.run(R.owner(cache, run["runId"], wf=WF(), gather=gather,
                               writer=writer or (lambda *a, **kw: account(clock)),
                               quota=lambda: (None, "Fixture quota"), clock=lambda: clock))


def _request(cache, *, key=None, now=10000, start="live", configuration=CONFIG, **kw):
    """One request with the standing key and the live fixture owner by default (start=None is an override)."""
    starter = (lambda *a: (os.getpid(), R.process_start(os.getpid()))) if start == "live" else start
    return R.request(cache, key=key or C.account_key(PROGRAM, kw.get("hint")), configuration=configuration,
                     row=row_data(), now=now, start=starter, **kw)


def _never_writer(*a, **kw):
    pytest.fail("the sealed writer must never run on this path")


def test_a_generated_answer_survives_cache_publication_failure(cache, monkeypatch):
    """A transient publication I/O failure retains the committed generation; request recovers it, owner publishes it
    without calling the writer, and the stored answer is the generated one."""
    run = requested(cache, json_mode=True)
    original = cache.write_body_blob

    def failing(*a, **kw):
        raise OSError("Fixture storage failure")

    monkeypatch.setattr(cache, "write_body_blob", failing)
    wf = WF()
    result = _owner_at(cache, run, 11000)
    assert result["state"] == "failed"
    assert (result["failedStage"], result["errorCode"]) == ("publication", "publication_error")
    assert result["publicationState"] == "pending"
    assert result["writerState"] == "completed" and result["generation_sha256"]
    assert Path(result["generation_path"]).exists()
    monkeypatch.setattr(cache, "write_body_blob", original)
    recovering = R.request(cache, key=run["key"], configuration=CONFIG, row=row_data(), now=11001,
                           start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert recovering["runId"] == run["runId"] and recovering["state"] == "publishing"
    recovered = _owner_at(cache, run, 11002, writer=_never_writer)
    assert recovered["state"] == "ready" and recovered["localPublished"] is True
    assert cache.load_entry(run["key"])["account"]["text"] == account()["text"]
    assert wf.calls == []


def test_cached_question_request_records_durable_operation_id(tools_env):
    """A cached-hit request binds its operation_id to the existing ready run; a conflicting request is refused."""
    from engine.prog.boom import OperationConflictError
    from engine.room import Room
    cache = tools_env.cache
    key = C.account_key(PROGRAM, QUESTION, tools=True)
    started = _request(cache, key=key, configuration=TOOL_CONFIG, hint=QUESTION, tools=TOOLS, mode="tools",
                       now=10000, json_mode=True)
    assert ToolBuild(tool_packet()).owner(cache, started)["state"] == "ready"
    base = {"key": key, "sameWords": True, "usable": True, "at": 11000}
    cached = _request(cache, key=key, configuration=TOOL_CONFIG, hint=QUESTION, tools=TOOLS, mode="tools",
                      base=base, operation_id="op-cached-q1", now=11001, json_mode=True)
    assert cached is not None and cached["state"] == "ready" and cached["runId"] == started["runId"]
    room = Room.open()
    try:
        answer = room.boom_run("op-cached-q1")
    finally:
        room.store.close()
    assert answer["ok"] is True
    assert answer["data"]["state"] == "ready" and answer["data"]["runId"] == started["runId"]
    with pytest.raises(OperationConflictError):
        _request(cache, key=key, configuration=TOOL_CONFIG, hint=QUESTION + " (v2)", tools=TOOLS, mode="tools",
                 base=base, operation_id="op-cached-q1", now=11002, json_mode=True)


def test_meta_only_program_auto_registers_offline_and_claims_run(cache, monkeypatch):
    """A program known only to the Meta index registers into prog_boom_programs on first contact with zero Workflowy
    I/O, so its very first request claims a run."""
    from engine.meta import index
    from engine.store import Store
    meta_uuid = "feedface-0000-4000-8000-00000000c0de"
    meta_handle = "[ap:METAPG]"
    with Store.open() as store:
        index.ensure(store)
        with store.write("meta") as tx:
            index.put_program(tx, {"handle": meta_handle, "core": "METAPG", "root_id": meta_uuid,
                                   "name": "A Meta-only program", "kind": "quick", "status": "running",
                                   "version": 1, "updated_at": 9000})

    def forbidden(*a, **kw):
        raise AssertionError("a Meta-only program must resolve locally: zero Workflowy I/O")

    monkeypatch.setattr(R, "_resolve", forbidden)
    with Store.reader() as store:
        assert store.read("SELECT program_uuid FROM prog_boom_programs WHERE program_uuid=?", (meta_uuid,)) == []
    assert R.canonical_program(meta_handle) == meta_uuid
    with Store.reader() as store:
        assert store.read("SELECT program_uuid FROM prog_boom_programs WHERE program_uuid=?", (meta_uuid,))
    local = FixtureCache(meta_uuid, root=cache.directory.parent, scratch=cache.scratch)
    run = R.request(local, key=C.account_key(meta_uuid, None), configuration=CONFIG,
                    row={"handle": meta_handle, "title": "Meta-only program", "card": row().card, "members": [],
                         "state": "running", "conductors": [], "leads": [], "numbers": {}},
                    now=10000, json_mode=True,
                    start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert run is not None and run["state"] == "launching"
    row_now = R._run_row(run["runId"])
    assert row_now["program_uuid"] == meta_uuid and row_now["program"] == meta_handle


def test_owner_and_publish_only_write_typed_owner_witness_not_detail_json(cache):
    """owner() and publish_only() attach their typed witness through Boom.attach_owner (a dead witness replaced),
    never diverting ownerPid/ownerStart/ownerBootId into detail_json."""
    from engine.room import Room
    live = (os.getpid(), R.process_start(os.getpid()))
    first = _request(cache, json_mode=True, start=lambda *a: (None, None))
    assert first["state"] == "launching" and first["ownerPid"] is None
    assert _owner_at(cache, first, 11000)["state"] == "ready"
    row = R._run_row(first["runId"])
    assert (row["owner_pid"], row["owner_start"], row["owner_boot_id"]) == (live[0], live[1], R._boot_id())
    assert "ownerPid" not in row["detail_json"] and "ownerStart" not in row["detail_json"]
    assert "ownerBootId" not in row["detail_json"]
    room = Room.open()
    try:
        answer = room.boom_run(first["runId"])
    finally:
        room.store.close()
    assert answer["data"]["owner_alive"] is True and answer["data"]["owner_pid"] == live[0]

    dead = R.request(cache, key=first["key"], configuration=CONFIG, row=row_data(), now=11050, refresh=True,
                     json_mode=True, start=lambda *a: (999999, "1"))
    assert dead["ownerPid"] == 999999 and dead["state"] == "launching"
    assert _owner_at(cache, dead, 11100)["state"] == "ready"
    replaced = R._run_row(dead["runId"])
    assert replaced["owner_pid"] == live[0] and replaced["owner_start"] == live[1]
    assert "ownerPid" not in replaced["detail_json"] and "ownerStart" not in replaced["detail_json"]

    kept = R.request(cache, key=first["key"], configuration=CONFIG, row=row_data(), now=11200, refresh=True,
                     json_mode=True, start=lambda *a: (None, None))
    path = Path(cache.scratch) / kept["runId"]
    path.mkdir(parents=True, exist_ok=True)
    draft_path, draft_sha = R._write_draft(path, account(11201), bundle(), None, None)
    R._save_run(cache, kept, state="publishing", scratch=str(path),
                generation_path=draft_path, generation_sha256=draft_sha)
    assert R.publish_only(kept["runId"], root=cache.directory.parent, scratch=cache.scratch) == 0
    published = R._run_row(kept["runId"])
    assert published["state"] == "ready" and published["owner_pid"] == live[0]
    assert published["owner_start"] == live[1] and published["owner_boot_id"] == R._boot_id()
    assert "ownerPid" not in published["detail_json"] and "ownerBootId" not in published["detail_json"]


def test_normal_request_recovery_rejects_corrupt_or_uncommitted_draft_without_local_draft(cache):
    """The unverified draft fallback is gone: a tampered committed generation commits generation_blob_missing and an
    uncommitted scratch draft on a summarizing run is refused; neither reaches the writer or the account."""
    assert not hasattr(R, "_local_draft")
    run = requested(cache, json_mode=True)
    path = Path(cache.scratch) / run["runId"]
    path.mkdir(parents=True, exist_ok=True)
    draft_path, draft_sha = R._write_draft(path, account(11000, text="THE REAL ANSWER"), bundle(), None, None)
    R._save_run(cache, run, state="publishing", scratch=str(path), writerState="completed",
                generation_path=draft_path, generation_sha256=draft_sha)
    Path(draft_path).write_text(json.dumps({"account": {"status": "ready", "text": "TAMPERED", "at": 1}}),
                                encoding="utf-8")
    corrupt = _owner_at(cache, run, 11001, writer=_never_writer)
    assert corrupt["state"] == "failed"
    assert (corrupt["failedStage"], corrupt["errorCode"]) == ("publication", "generation_blob_missing")
    assert corrupt["publicationState"] == "failed"
    assert not (cache.load_entry(run["key"]) or {}).get("account")

    fresh = requested(cache, refresh=True, json_mode=True)
    fresh_path = Path(cache.scratch) / fresh["runId"]
    fresh_path.mkdir(parents=True, exist_ok=True)
    (fresh_path / "draft.json").write_text(
        json.dumps({"account": account(11002), "bundle": bundle(), "packet": None, "base": None}), encoding="utf-8")
    R._save_run(cache, fresh, state="summarizing", scratch=str(fresh_path))
    uncommitted = _owner_at(cache, fresh, 11002, writer=_never_writer)
    assert uncommitted["state"] == "failed" and "not replayed" in uncommitted["error"]
    assert not (cache.load_entry(fresh["key"]) or {}).get("account")


def test_repeated_question_publication_updates_account_record_and_keep_now(tools_env):
    """Each question build is its own publication cycle: the second generation's slim record replaces the account's
    record pointer."""
    cache = tools_env.cache
    key = C.account_key(PROGRAM, QUESTION, tools=True)

    def ask(now, **kw):
        return R.request(cache, key=key, configuration=TOOL_CONFIG, row=row_data(), hint=QUESTION, tools=TOOLS,
                         mode="tools", now=now, json_mode=True, **kw)

    first = ask(10000, start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert ToolBuild(tool_packet()).owner(cache, first)["state"] == "ready"
    first_entry = cache.load_entry(key)
    assert first_entry["record"] == first["runId"] and C.record_id(key, first_entry) == first["runId"]
    second = ask(11000, refresh=True, start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert second["runId"] != first["runId"]
    assert ToolBuild(tool_packet()).owner(cache, second)["state"] == "ready"
    entry = cache.load_entry(key)
    assert entry["record"] == second["runId"] and C.record_id(key, entry) == second["runId"]


def test_owner_died_without_cooldown_is_immediately_retryable_via_request(cache):
    """owner_died commits no cooldown, so the very next request claims a new run; a writer failure that set its hour
    still holds the next automatic request."""
    run = requested(cache, json_mode=True)
    with R._boom(clock=lambda: 10001) as boom:
        boom.record_failure(run["runId"], failed_stage="owner", error_code="owner_died",
                            error_detail="Fixture owner death.", set_cooldown=False, now=10001)
    assert R._run_row(run["runId"])["retry_eligible_at"] is None
    retried = R.request(cache, key=run["key"], configuration=CONFIG, row=row_data(), now=10002, json_mode=True,
                        start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert retried["runId"] != run["runId"] and retried["state"] == "launching"
    with R._boom(clock=lambda: 10003) as boom:
        boom.record_failure(retried["runId"], failed_stage="writer", error_code="writer_failed",
                            error_detail="Fixture writer failure.", set_cooldown=True, now=10003)
    held = R.request(cache, key=run["key"], configuration=CONFIG, row=row_data(), now=10004, json_mode=True,
                     start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert held["runId"] == retried["runId"] and held["state"] == "failed"


def test_active_join_preserves_both_keep_under_targets(cache):
    """A joiner's --keep-under merges into the active run's list instead of replacing the starter's."""
    key = C.account_key(PROGRAM, QUESTION, tools=True)
    first = R.request(cache, key=key, configuration=TOOL_CONFIG, row=row_data(), hint=QUESTION, tools=TOOLS,
                      mode="tools", now=10000, json_mode=True, keep_under=["[ap:KEEP01]"],
                      start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert first["keepUnder"] == ["[ap:KEEP01]"]
    joined = R.request(cache, key=key, configuration=TOOL_CONFIG, row=row_data(), hint=QUESTION, tools=TOOLS,
                       mode="tools", now=10001, json_mode=True, keep_under=["[ap:KEEP02]"],
                       start=lambda *a: (os.getpid(), R.process_start(os.getpid())))
    assert joined["runId"] == first["runId"]
    assert joined["keepUnder"] == ["[ap:KEEP01]", "[ap:KEEP02]"]


def test_unmigrated_run_helpers_raise_boom_not_migrated(cache):
    """find_run, show_asked, show_answer and wait_runs fail closed on an unmigrated store instead of reporting a
    missing run, an empty history or a ready wait."""
    from engine.prog.boom import BoomNotMigrated
    from engine.store import Store
    with Store.open() as store:
        with store.write("prog") as tx:
            tx.execute("DELETE FROM prog_boom_meta WHERE key='migrated_v2_at'")
    with pytest.raises(BoomNotMigrated):
        R.find_run("no-such-run")
    with pytest.raises(BoomNotMigrated):
        R.show_asked(HANDLE)
    with pytest.raises(BoomNotMigrated):
        R.show_answer("no-such-run")
    with pytest.raises(BoomNotMigrated):
        R.show_answer("no-such-run", program=HANDLE)
    with pytest.raises(BoomNotMigrated):
        R.wait_runs([(PROGRAM, "no-such-run")], 5, sleep=lambda _s: None)
