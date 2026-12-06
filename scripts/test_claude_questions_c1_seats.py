"""Line C1 (seats) at the question helpers' seam (contract rev 1 §4, §5; [ap:BQKQDF]): every fact a converted call site
learns equals the same fact computed from every record, and no converted site reads the whole inventory on a host
that answers the questions. Fixtures and fakes only; no test reads ``cards``."""
import json
import math
import os
import random
import uuid
from pathlib import Path

import pytest

import oc_backend as backend
import oc_usage as usage
from claude_headless import accounts, annual_enrollment, client
from claude_headless.host import list_view

NOW = 1_800_000_000
LOGIN_AT = NOW - 20 * 86400
REV1, REV2 = "a" * 32, "b" * 32
WORK = {"label": "work", "identity": "id-work", "epoch": 1}
HOME = {"label": "home", "identity": "id-home", "epoch": 2}
HOUSE = {"label": "house", "identity": "id-home", "epoch": 3}          # the same login, relabelled
THIRD = {"label": "third", "identity": "id-third", "epoch": 4}
DEFAULT = {"label": "default", "identity": None, "epoch": 0, "config_dir": None}   # the untouched default login
ACCOUNTS = (WORK, HOME, HOUSE, THIRD, DEFAULT, {**DEFAULT, "identity": "id-default"})
LABELS = ("default", "work", "home", "third")
ENROLLED = {"third": {"label": "third", "phase": "stored", "revision": REV1},
            "home": {"label": "home", "phase": "expired", "revision": REV2}}


def unexpected(*args, **kwargs):
    pytest.fail("the fixture reached provider, native or renewal I/O")


# ------------------------------------------------------------------------------------ the quota question's double

def frame_at(row):
    at = row.get("last_rate_limit_at")
    return at if type(at) in (int, float) and math.isfinite(at) else None


def is_frame(row):
    info = row.get("last_rate_limit_info")
    return isinstance(info, dict) and bool(info) and frame_at(row) is not None


def newest(rows, n=4):
    return sorted(rows, key=lambda r: (frame_at(r), backend.cursor_seq(r.get("last_rate_limit_cursor"))),
                  reverse=True)[:n]


def quota_question(records, *, identity=None, annual=None):
    """Section 4's ``quota`` as [ap:BQKQDF] item 39 reads it, computed over every record (this file's double of line
    A): the four newest frame rows of each stored login group (the frame's account: identity, epoch, label), and for
    an annual {label, revision} the distinct bindings and readiness of its generations and their four newest
    own-generation frames. Rows are whole records."""
    stored = {}
    for row in records:
        if is_frame(row) and not backend._is_annual(row.get("credential_binding")):
            account = backend._frame_account(row) or {}
            if identity is None or account.get("identity") == identity:
                key = json.dumps({k: account.get(k) for k in ("identity", "epoch", "label")}, sort_keys=True)
                stored.setdefault(key, []).append(row)
    lane = None
    if annual is not None:
        want = {"mode": accounts.ANNUAL_OAUTH, "label": annual["label"], "revision": annual["revision"]}
        candidates = [row for row in records if backend._generation_binding(row, annual["label"]) == want]
        bindings = []
        for row in candidates:
            if row["credential_binding"] not in bindings:
                bindings.append(row["credential_binding"])
        lane = {"bindings": bindings, "any_ready": any(row.get("state") == "ready" for row in candidates),
                "frames": newest([row for row in candidates
                                  if is_frame(row) and backend._matches_annual_frame(row, want)])}
    return {"stored": [row for rows in stored.values() for row in newest(rows)], "annual": lane, "version": 7}


def fast_ask_quota(call, *, identity=None, annual=None):
    """Line B's fast path, as a double: the question itself on a host that announces ``questions``."""
    assert annual is None or set(annual) == {"label", "revision"}
    return call("quota", **{k: v for k, v in (("identity", identity), ("annual", annual)) if v is not None})


def render(record, fields):
    from claude_headless.catalog import rules
    from claude_headless.host import LIST_SUMMARY_OMITS
    if fields == "card":
        return rules.card_of(record)
    if fields == "summary":
        return {**{k: v for k, v in record.items() if k not in LIST_SUMMARY_OMITS}, "summary": True}
    return record


def own_window(row, model):
    from claude_headless.controls import compare_model
    return next((w for name, w in ((row or {}).get("context_windows") or {}).items()
                 if type(w) is int and w > 0 and compare_model(model, name) == "match"), None)


def page(rows, cursor, size=2):
    """Pages of two through an opaque offset cursor: every converted reader must follow the cursor."""
    start = int(cursor or 0)
    more = start + size < len(rows)
    return {"rows": rows[start:start + size], "cursor": str(start + size) if more else None, "has_more": more,
            "version": 7}


def question(records, method, params):
    """Section 4's other questions over every record (this file's double of line A)."""
    from claude_headless.catalog import rules
    params = dict(params)
    fields = params.pop("fields", "card")
    if method == "session":
        record = next((r for r in records if r["execution_id"] == params["id"]), None)
        answer = {"row": render(record, fields) if record else None, "version": 7}
        if params.get("window_for"):
            model = params["window_for"]
            found = own_window(record, model)
            if found is None:
                hits = sorted((r for r in records if own_window(r, model) is not None),
                              key=lambda r: rules.recency(r) or 0, reverse=True)
                found = own_window(hits[0], model) if hits else None
            answer["window"] = found
        return answer
    if method == "live":
        rows = [r for r in records if rules.is_live(r) and not r.get("archived")
                and (params.get("role") is None or r.get("role") == params["role"])]
        return page([render(r, fields) for r in rows], params.get("cursor"))
    if method == "inventory":
        by, value = params["by"], params.get("value")
        keep = {"prefix": lambda r: r["native_uuid"].startswith(value),
                "socket": lambda r: backend.same_socket(r.get("socket"), value),
                "ids": lambda r: r["execution_id"] in value,
                "launched_by": lambda r: (r.get("labels") or {}).get("launched_by") == value,
                "program": lambda r: rules.program_of(r) == value,
                "title": lambda r: (r.get("labels") or {}).get("title") == value,
                "role": lambda r: r.get("role") == value,
                "parent": lambda r: r.get("parent") == value,
                "window": lambda r: not r.get("archived") and (rules.recency(r) or 0) >= NOW - value,
                "all": lambda r: True}[by]
        return page([render(r, fields) for r in records if keep(r)], params.get("cursor"))
    if method == "seat_facts":
        socket, title = params["socket"], params.get("title")
        busy = [r for r in records if rules.is_busy(r)]
        return {"busy_on_socket": [rules.card_of(r) for r in busy if backend.same_socket(r.get("socket"), socket)
                                   and r.get("role") != "Manager"],
                "seats_busy": sum(1 for r in busy if r.get("role") in backend.SEAT_ROLES),
                "title_taken": [rules.card_of(r) for r in records if title is not None
                                and (r.get("labels") or {}).get("title") == title][:4],
                "quota": quota_question(records), "version": 7}
    raise AssertionError(f"no double for {method}")


def fast_session(call, id, *, fields="card", include=(), window_for=None):
    return call("session", id=id, fields=fields, include=list(include),
                **({"window_for": window_for} if window_for else {}))


def fast_live(call, *, fields="card", role=None, cursor=None, limit=None):
    return call("live", fields=fields, **{k: v for k, v in (("role", role), ("cursor", cursor)) if v is not None})


def fast_inventory(call, by, value=None, *, fields="card", cursor=None, limit=None, newest=None, purpose=None):
    return call("inventory", by=by, value=value, fields=fields, **({"cursor": cursor} if cursor is not None else {}))


def fast_seat_facts(call, socket, *, title=None):
    return call("seat_facts", socket=socket, **({"title": title} if title else {}))


class QuestionHost:
    """A host that announces the questions: each one answered by the doubles above over every record, v1 ``list``
    and ``state`` by the host's own list_view."""
    socket_path = Path("/no-live-host/c1.sock")

    def __init__(self, records, *, questions=True, now=NOW):
        self.records, self.calls, self.now = records, [], now
        self.health = {"seat_interface": 1, **({"questions": 1} if questions else {})}

    def call(self, method, wait=None, **params):
        self.calls.append((method, params))
        if method == "quota":
            return quota_question(self.records, **params)
        if method == "list":
            return list_view(self.records, {**params, "limit": 50}, now=self.now)
        if method == "state":
            record = next((r for r in self.records if r["execution_id"] == params["execution_id"]), None)
            if record is None:
                raise backend.SeatError("❌ Claude host state: ValueError: unknown exact execution ID")
            return record
        return question(self.records, method, params)


def whole_reads(calls):
    """Every v1 list read that is not narrowed to the live set, named ids, programs or a window under a day (the
    fork checks' UNSENT_GRACE): the default two-week window or all time."""
    return [params for method, params in calls if method == "list"
            and not (params.get("live") is True or params.get("execution_ids") or params.get("programs")
                     or (params.get("all") is not True and 0 < (params.get("window_days") or 0) < 1))]


@pytest.fixture
def fast_questions(monkeypatch):
    """Line B's fast path, as doubles: each helper asks its own question of the host."""
    for name, double in (("ask_session", fast_session), ("ask_live", fast_live), ("ask_inventory", fast_inventory),
                         ("ask_seat_facts", fast_seat_facts), ("ask_quota", fast_ask_quota)):
        monkeypatch.setattr(client, name, double)


# ------------------------------------------------------------------------------------ fixtures

def annual_binding(label, revision, identity=None):
    binding = {"mode": accounts.ANNUAL_OAUTH, "label": label, "revision": revision}
    return {**binding, "identity": identity, "config_dir": f"/fixture/{label}"} if identity else binding


def fixture_records(seed, n=260):
    """Many sessions per login, frames of every age (some older than the default window), relabels, legacy frames
    with no account, annual generations of two revisions with several native identities, tombstones, foreign frame
    accounts and other generations' frames."""
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        sid = str(uuid.UUID(int=(seed + 1) << 80 | i + 1))
        account = rnd.choice([WORK, HOME, HOUSE, THIRD, None])
        row = {"execution_id": "cc-" + sid, "native_uuid": sid, "generation": rnd.choice([0, 1, 2, 3]),
               "role": rnd.choice(["worker", "helper", "Manager", "conductor"]),
               "state": rnd.choice(["ready", "exited", "launching", "ready"]), "owner": rnd.choice(["host", "gone"]),
               "first_launched_at": NOW - rnd.randint(0, 40 * 86400), "labels": {}}
        if account is not None:
            row["account"] = dict(account)
        if rnd.random() < 0.4:
            label = rnd.choice(["third", "third", "home"])
            row["credential_binding"] = annual_binding(label, rnd.choice([REV1, REV2]), rnd.choice([None, "v1", "v2"]))
            if rnd.random() < 0.85:
                row["account"] = {**(THIRD if label == "third" else HOME)}
        elif rnd.random() < 0.3:
            row["credential_binding"] = {"mode": accounts.STORED_OAUTH}
        if rnd.random() < 0.12:
            row["archived"] = {"at": (NOW - rnd.randint(0, 30 * 86400)) * 1000, "key": "fixture", "by": "trim"}
        if rnd.random() < 0.75:
            at = NOW - rnd.randint(1, 30 * 86400) + i / 1000   # distinct observation times, as the host's clock gives
            row.update(last_rate_limit_at=at, last_rate_limit_cursor=f"{sid}:{rnd.randint(-1, 400)}",
                       last_rate_limit_info={"status": rnd.choice(["allowed", "allowed_warning", "rejected"]),
                                             "rateLimitType": "seven_day",
                                             "resetsAt": at + rnd.randint(-86400, 7 * 86400),
                                             "unifiedWindows": {"seven_day": {"utilization": round(rnd.random(), 3),
                                                                              "resetsAt": at + 3 * 86400}}})
            marker = rnd.random()
            if marker < 0.6 and row.get("account"):
                row["last_rate_limit_account"] = dict(row["account"])
            elif marker < 0.75:
                row["last_rate_limit_account"] = dict(rnd.choice([WORK, HOME, THIRD]))
            row["last_rate_limit_generation"] = row["generation"] if rnd.random() < 0.8 else row["generation"] + 1
        rows.append(row)
    return rows


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """The annual lane's edges, inert: enrolment metadata, the failure owner, the label registry, no monthly I/O."""
    def no_login(label):
        raise backend.SeatError("no enrolled native Max login currently holds " + label)

    monkeypatch.setattr(backend, "account_for_label", no_login)
    monkeypatch.setattr(accounts, "known_login_expiry", lambda binding, **kw: "annual_credential_expired"
                        if binding.get("identity") == "v2" and binding.get("revision") == REV2 else None)
    monkeypatch.setattr(accounts, "login_rows", lambda **kw: [])
    monkeypatch.setattr(accounts, "account_labels", lambda registry=None: list(LABELS))
    monkeypatch.setattr(annual_enrollment, "status", lambda label: ENROLLED.get(
        label, {"label": label, "phase": "not_enrolled", "revision": None}))
    monkeypatch.setattr(usage, "CLAUDE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(usage, "claude_usage", unexpected)
    monkeypatch.setattr(usage, "trigger_claude_renewal", unexpected)
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "absent.sqlite"))
    monkeypatch.setattr(client, "ask_quota", fast_ask_quota)


def projected_bindings(records):
    found = []
    for row in records:
        binding = row.get("credential_binding")
        if backend._is_annual(binding):
            projected = backend._annual_binding(binding["label"], binding)
            if projected not in found:
                found.append(projected)
    return found


def stored_snapshot(rows, account):
    return backend.quota_snapshot(rows, NOW, LOGIN_AT, account=account)


# ------------------------------------------------------------------------------------ the quota seam

@pytest.mark.parametrize("seed", range(16))
def test_quota_rows_answer_every_reading_as_every_record_does(seed, offline):
    """Stored lane per login (relabel, legacy default, identities), annual lane per binding, the observer binding and
    the annual guard: the quota question's candidates answer exactly as every record, with no list read."""
    records = fixture_records(seed)
    host = QuestionHost(records)
    every = backend.quota_rows(host)    # no account: every enrolled login at once, both lanes
    for account in ACCOUNTS:
        expected = stored_snapshot(records, account)
        assert stored_snapshot(backend.quota_rows(host, account=account), account) == expected
        assert stored_snapshot(every, account) == expected
    for binding in projected_bindings(records):
        account = {**(THIRD if binding["label"] == "third" else HOME)}
        expected = backend.quota_snapshot(records, NOW, account=account, credential_binding=binding)
        rows = backend.quota_rows(host, account=account, credential_binding=binding)
        assert backend.quota_snapshot(rows, NOW, account=account, credential_binding=binding) == expected
        assert backend._annual_guard_snapshot(rows, account, binding, NOW) == \
            backend._annual_guard_snapshot(records, account, binding, NOW)
        if binding["revision"] == ENROLLED[binding["label"]]["revision"]:
            assert backend.quota_snapshot(every, NOW, account=account, credential_binding=binding) == expected
    for label in LABELS:
        assert backend.annual_meter_binding(label, lambda: every) == backend.annual_meter_binding(label, lambda: records)
    assert not [method for method, _ in host.calls if method != "quota"]


def test_the_fixtures_discriminate(offline):
    """The equality above is not vacuous: readings are known, the four-newest cut drops rows, the annual lane sees
    failed and healthy bindings, and the default window differs from every record (item 39's question)."""
    known = annual_known = failed = cut = window_differs = 0
    for seed in range(16):
        records = fixture_records(seed)
        rows = backend.quota_rows(QuestionHost(records))
        cut += len(rows) < len(records)
        window = list_view(records, {}, now=NOW)
        for account in ACCOUNTS:
            snap = stored_snapshot(records, account)
            known += snap["known"]
            window_differs += snap != stored_snapshot(window, account)
        for binding in projected_bindings(records):
            account = THIRD if binding["label"] == "third" else HOME
            snap = backend.quota_snapshot(records, NOW, account=account, credential_binding=binding)
            annual_known += snap["known"]
            candidates = [r for r in records if backend._generation_binding(r, binding["label"]) == binding]
            failed += backend._annual_failure(candidates)
    assert cut == 16 and known > 30 and annual_known > 10 and failed > 3 and window_differs > 0


def test_quota_rows_follow_logins_and_epochs_never_sessions(offline):
    """Two thousand sessions on one login and one annual revision: a handful of rows, all of the newest frames."""
    records = []
    for i in range(2000):
        sid = str(uuid.UUID(int=i + 1))
        records.append({"execution_id": "cc-" + sid, "native_uuid": sid, "generation": 1, "state": "ready",
                        "account": dict(THIRD), "credential_binding": annual_binding("third", REV1, f"v{i % 3}"),
                        "last_rate_limit_account": dict(THIRD), "last_rate_limit_generation": 1,
                        "last_rate_limit_at": NOW - i, "last_rate_limit_cursor": f"{sid}:{i}",
                        "last_rate_limit_info": {"status": "allowed", "rateLimitType": "seven_day"}})
        records.append({**records[-1], "execution_id": "cc-w" + sid, "native_uuid": "w" + sid,
                        "credential_binding": None, "account": dict(WORK), "last_rate_limit_account": dict(WORK)})
    rows = backend.quota_rows(QuestionHost(records))
    assert len(rows) <= 4 + 4 + 3   # one stored group, one annual lane's frames, its three bindings as witnesses
    assert backend.quota_snapshot(rows, NOW, account=THIRD, credential_binding=annual_binding("third", REV1)) == \
        backend.quota_snapshot(records, NOW, account=THIRD, credential_binding=annual_binding("third", REV1))


def test_a_witness_row_is_never_a_frame_or_a_source(offline):
    binding = annual_binding("third", REV1, "v1")
    lane = {"bindings": [binding], "any_ready": True, "frames": []}
    witness, = backend._annual_witnesses("third", lane)
    assert witness["state"] == "ready" and witness["quota_witness"] and "last_rate_limit_info" not in witness
    assert backend.annual_meter_binding("third", lambda: [witness]) == annual_binding("third", REV1)
    snap = backend.quota_snapshot([witness], NOW, account=THIRD, credential_binding=annual_binding("third", REV1))
    assert snap["known"] is False and snap["source"] is None


def test_an_older_host_keeps_todays_one_default_window_read(offline):
    """A host without ``questions`` (and the helpers' fallback answer) keeps today's read: the default window."""
    records = fixture_records(3)
    host = QuestionHost(records, questions=False)
    rows = backend.quota_rows(host)
    assert [method for method, _ in host.calls] == ["list"] * len(host.calls) and "all" not in host.calls[0][1]
    window = list_view(records, {}, now=NOW)
    for account in ACCOUNTS:
        assert stored_snapshot(rows, account) == stored_snapshot(window, account)


# ------------------------------------------------------------------------------------ the seat readers

SOCKETS = ("[ap:SOCKA1]", "[ap:SOCKA1] · a title after the core", "[ap:SOCKB2]", "plain socket text", None)
SETTINGS = {"claude_quota_seven_day": 0.97, "claude_max_seats": 5}


def seat_records(seed, n=90):
    """Sessions of every role on a few sockets: busy by a turn, a pending recovery (also on a tombstone) or unknown
    ownership; Managers busy too; context windows that agree per model; frames for the guard's reading."""
    rnd = random.Random(1000 + seed)
    rows = []
    for i in range(n):
        sid = str(uuid.UUID(int=rnd.getrandbits(128)))
        model = rnd.choice(["claude-opus-5-5", "claude-sonnet-5-5"])
        row = {"execution_id": "cc-" + sid, "native_uuid": sid, "generation": 1, "requested_model": model,
               "role": rnd.choice(["worker", "helper", "base", "conductor", "Manager"]), "socket": rnd.choice(SOCKETS),
               "owner": "gone", "state": "exited", "exit_code": 0, "account": dict(WORK),
               "first_launched_at": NOW - rnd.randint(0, 40 * 86400),
               "labels": {"title": f"t{i}", "launched_by": rnd.choice(["cc-forka", "cc-forkb", None])}}
        busy = rnd.random()
        if busy < 0.2:
            row.update(owner="host", state="ready", exit_code=None, native_session_state="running")
        elif busy < 0.27:
            row.update(pending_recovery="r1")
        elif busy < 0.32:
            row.update(owner="unknown", state="ownership_unknown", exit_code=None)
        if rnd.random() < 0.1:
            row["archived"] = {"at": (NOW - rnd.randint(0, 30 * 86400)) * 1000, "key": "fixture", "by": "trim"}
        if rnd.random() < 0.3:
            row["context_windows"] = {model: 1_000_000 if "opus" in model else 200_000}
        if rnd.random() < 0.5:
            at = NOW - rnd.randint(1, 20 * 86400) + i / 1000
            row.update(last_rate_limit_at=at, last_rate_limit_cursor=f"{sid}:{i}", last_rate_limit_account=dict(WORK),
                       last_rate_limit_info={"status": "allowed", "rateLimitType": "seven_day",
                                             "unifiedWindows": {"seven_day": {"utilization": round(rnd.random(), 2),
                                                                              "resetsAt": NOW + 86400}}})
        rows.append(row)
    return rows


@pytest.mark.parametrize("seed", range(8))
def test_the_seat_readers_equal_every_record_and_never_read_it_all(seed, offline, fast_questions, monkeypatch):
    """The cc- router, the socket inventory, busy on a socket, a model's window and the guard's quota and seat count,
    each against the same fact computed from every record; no default-window or all-time list read."""
    import oc_claude
    from claude_headless.catalog import rules
    monkeypatch.setattr(backend, "_quota_usage", lambda *a: {"ok": False})
    records = seat_records(seed)
    host = QuestionHost(records)
    for record in records[::9]:
        for handle in ("cc-" + record["native_uuid"][:8], "cc-" + record["native_uuid"][:13],
                       "cc-" + record["native_uuid"][:13].replace("-", "")):
            flat = handle[3:].replace("-", "")
            hits = [r for r in records if r["native_uuid"].replace("-", "").startswith(flat)]
            assert backend.resolve_claude_id(handle, host) == "cc-" + hits[0]["native_uuid"] and len(hits) == 1
    for socket in SOCKETS[:4]:
        expected = sorted((rules.card_of(r) for r in records if backend.same_socket(r.get("socket"), socket)),
                          key=lambda r: r.get("created") or 0, reverse=True)
        assert oc_claude.sessions_on_socket(socket, host=host) == expected
        known, busy = oc_claude.busy_on_socket(socket, host=host)
        assert known and sorted(c["id"] for c in busy) == sorted(
            r["execution_id"] for r in records if backend.same_socket(r.get("socket"), socket)
            and r.get("role") != "Manager" and backend.seat_busy(r))
    for record in records[::7]:
        for model in ("claude-opus-5-5", "claude-sonnet-5-5"):
            expected = next((w for r in [record] + records if (w := own_window(r, model)) is not None), None)
            assert oc_claude.known_window(host, model, record) == expected
    guard = backend.quota_guard(host, role="conductor", settings=SETTINGS, account=WORK, now=NOW, out=lambda _: None)
    assert guard["quota"] == backend.quota_snapshot(records, NOW, account=WORK, include_extra_usage=True)
    assert guard["busy_seats"] == sum(1 for r in records if r.get("role") in backend.SEAT_ROLES and backend.seat_busy(r))
    assert whole_reads(host.calls) == []


def test_the_guard_refuses_at_the_cap_in_todays_words_and_excludes_the_follow_up(offline, fast_questions, monkeypatch):
    monkeypatch.setattr(backend, "_quota_usage", lambda *a: {"ok": False})
    journal = []
    monkeypatch.setattr(backend, "journal_guard_refusal", lambda *a, **k: journal.append((a, k)))
    records = [r for r in seat_records(2) if not (r.get("role") in backend.SEAT_ROLES and backend.seat_busy(r))]
    busy = [{**records[i], "role": "worker", "owner": "host", "state": "ready", "exit_code": None,
             "native_session_state": "running"} for i in range(5)]
    host = QuestionHost(records[5:] + busy)
    with pytest.raises(backend.SeatError) as refused:
        backend.quota_guard(host, role="worker", settings=SETTINGS, account=WORK, now=NOW, out=lambda _: None)
    assert refused.value.exit_code == backend.EXIT_CAP
    assert str(refused.value).startswith("❌ Claude seat cap: 5 seat(s) already busy (cap 5); wait for one to finish")
    assert all(f"   {r['execution_id']} · worker · " in str(refused.value) for r in busy)
    assert journal[0][0][0] == "seat_cap" and journal[0][1]["busy_seats"] == 5
    follow_up = backend.quota_guard(host, role="worker", settings=SETTINGS, account=WORK, now=NOW, out=lambda _: None,
                                    exclude=busy[0]["execution_id"], follow_up=True)
    assert follow_up["busy_seats"] == 4 and whole_reads(host.calls) == []


# ------------------------------------------------------------------------------------ forks, Conductors, registry rows

def fork_records(seed, now):
    """A Manager's forks (busy, unsent and failed, old, made by recent or old calls, tombstoned), another Manager's,
    the Managers themselves and a forklift's Conductors, around a real clock."""
    import oc_claude
    rnd = random.Random(2000 + seed)
    rows = []
    for i in range(120):
        sid = str(uuid.UUID(int=rnd.getrandbits(128)))
        age = rnd.choice([30, 300, 900, 3000, oc_claude.UNSENT_GRACE - 60, oc_claude.UNSENT_GRACE + 600, 30 * 86400])
        row = {"execution_id": "cc-" + sid, "native_uuid": sid, "generation": 1, "role": "worker", "owner": "gone",
               "state": "exited", "exit_code": 0, "first_launched_at": now - age, "labels": {}}
        kind = rnd.random()
        if kind < 0.55:
            manager = rnd.choice(["cc-mgr", "cc-mgr", "cc-other"])
            row.update(forked_from=manager)
            row["labels"] = {"forked_from": manager, "kind": "fork", "fork_call": f"toolu_{i}"}
            if rnd.random() < 0.6:
                row["last_input_uuid"] = f"m{i}"
            if rnd.random() < 0.25:
                row.update(owner="host", state="ready", exit_code=None, native_session_state="running")
            elif rnd.random() < 0.2:
                row.update(state="launch_failed", exit_code=None)
        elif kind < 0.8:
            row.update(role="conductor", program="[ap:PROGRM]", labels={
                "kind": "conductor", "launched_by": rnd.choice(["cc-forka", "cc-forkb"]), "program_core": "PROGRM",
                "registry_n": rnd.randint(1, 4), "title": f"[ap:PROGRM]-{rnd.randint(1, 4):03d} · a program"})
            if rnd.random() < 0.6:
                row["last_input_uuid"] = f"m{i}"
        else:
            row.update(role="Manager", owner=rnd.choice(["host", "gone"]), native_session_state="running",
                       background_tasks={"t": {"task_type": "local_agent", "started_at": now - 100}})
        if rnd.random() < 0.08:
            row["archived"] = {"at": (now - rnd.randint(0, 3000)) * 1000, "key": "fixture", "by": "trim"}
        rows.append(row)
    return rows


@pytest.mark.parametrize("seed", range(6))
def test_fork_conductor_and_registry_checks_equal_every_record(seed, fast_questions, monkeypatch):
    import time as clock
    import oc_claude
    import oc_launch
    import oc_preflight
    import oc_seat
    from claude_headless.host import LIST_SUMMARY_OMITS
    now = clock.time()
    records = fork_records(seed, now)
    summaries = [{**{k: v for k, v in r.items() if k not in LIST_SUMMARY_OMITS}, "summary": True} for r in records]
    old, host = QuestionHost(records, questions=False, now=now), QuestionHost(records, now=now)
    ids = lambda rows: sorted(r["execution_id"] for r in rows)  # noqa: E731
    assert ids(oc_seat.live_manager_forks(host, "cc-mgr")) == ids(oc_seat.live_manager_forks(old, "cc-mgr", summaries))
    every_claim = {r["labels"]["fork_call"] for r in records if r["labels"].get("fork_call")}
    claimed = oc_seat.claimed_fork_calls(host)
    assert claimed <= every_claim and {r["labels"]["fork_call"] for r in records if r["labels"].get("fork_call")
                                       and now - r["first_launched_at"] <= oc_seat.FORK_CALL_MAX_AGE_S} <= claimed
    monkeypatch.setattr(oc_seat, "oc_sessions", lambda: [])
    window = list_view(records, {}, now=now)   # today's two-week bound, kept by item 59
    for fork in ("cc-forka", "cc-forkb"):
        found, unknown = oc_seat.launched_conductors(fork, host=host)
        assert unknown is None and sorted((c["id"], c["ignited"]) for c in found) == sorted(
            (r["execution_id"], bool(r.get("last_input_uuid"))) for r in window
            if r["labels"].get("launched_by") == fork)
        assert len(found) <= sum(1 for r in records if r["labels"].get("launched_by") == fork)
    monkeypatch.setattr(oc_claude, "connect", lambda **kwargs: host)
    import oc_socket_wait
    assert sorted(oc_seat._manager_subagents(now - 3600, None)()) == \
        sorted(oc_socket_wait.subagent_holders(records, now - 3600))
    registry = [{"number": n, "execution": {"backend": "claude", "id": r["execution_id"]}}
                for n, r in enumerate(records[::5], start=1)] + [
        {"number": 99, "execution": {"backend": "claude", "id": "cc-" + str(uuid.UUID(int=7))}}]
    found = oc_preflight.other_busy_conductors(registry, None, {}, True, {})
    monkeypatch.setattr(oc_claude, "connect", lambda **kwargs: old)
    assert found == oc_preflight.other_busy_conductors(registry, None, {}, True, {})
    _, mine, _ = oc_launch.claude_records(host, required=False, program="[ap:PROGRM]",
                                          ids=[row["execution"]["id"] for row in registry])
    _, every, _ = oc_launch.claude_records(old, required=False)
    for n in range(1, 5):
        assert oc_launch.earlier_conductor(mine, program="[ap:PROGRM]", n=n, model_id="m", variant="v")[0] == \
            oc_launch.earlier_conductor(every, program="[ap:PROGRM]", n=n, model_id="m", variant="v")[0]
        prefix = f"[ap:PROGRM]-{n:03d}"
        assert sorted(r["execution_id"] for r in mine.values() if r["labels"].get("title", "").startswith(prefix)) == \
            sorted(r["execution_id"] for r in every.values() if r["labels"].get("title", "").startswith(prefix))
    assert all(mine.get(row["execution"]["id"]) == every.get(row["execution"]["id"]) for row in registry)
    assert whole_reads(host.calls) == []


# ------------------------------------------------------------------------------------ launch preconditions

def test_check_launch_judges_nothing_without_preconditions_and_never_ignores_one_it_cannot_judge():
    from types import SimpleNamespace
    from claude_headless import catalog
    from claude_headless.catalog import launch
    bare = SimpleNamespace(catalog=None, health_parts=[])
    assert catalog.check_launch(bare, {"native_uuid": "x", "preconditions": None}) is None
    assert launch.health(bare) == {}
    for bad in ({}, {"socket_idle": ""}, {"seats_below": -1}, {"seats_below": True}, {"other": 1}):
        with pytest.raises(ValueError):
            catalog.check_launch(bare, {"preconditions": bad})
    with pytest.raises(ValueError, match="need the Catalog's cards"):
        catalog.check_launch(bare, {"preconditions": {"socket_idle": "[ap:SOCKA1]", "seats_below": 5}})
    attached = SimpleNamespace(catalog=object(), health_parts=[lambda: {"catalog": 1}])
    with pytest.raises(ValueError, match="need the Catalog's cards"):   # attached, cards not yet complete
        catalog.check_launch(attached, {"preconditions": {"seats_below": 5}})
    attached.health_parts.append(lambda: {"questions": 1, **launch.health(attached)})   # line A's part, item 52
    assert launch.health(attached) == {"launch_preconditions": 1}


def test_two_launches_racing_for_one_socket_admit_exactly_one(tmp_path):
    """The done test (item 18) on a real scratch host built from this branch, its Catalog answering from cards: two
    launches carrying socket_idle for one socket race; exactly one is admitted, the other is refused socket_busy naming
    the blocker with nothing written for it; seats_below refuses seat_cap the same way; health announces it."""
    import asyncio
    import sys as system
    from claude_headless.client import Client, HostError
    from claude_headless.host import Host
    from test_claude_headless_host import FIXTURE, auth, teardown, until

    def slow_builder(run_dir, **kwargs):   # the native process answers initialize two seconds late: busy meanwhile
        from claude_headless.host import private_file
        for name in ("settings.json", "mcp.json", "prompt.md"):
            private_file(run_dir / name, b"fixture")
        return {"argv": ["sh", "-c", f'sleep 2; exec "{system.executable}" "{FIXTURE}"'], "env": dict(os.environ),
                "safe": {"fixture": True}}

    async def scenario():
        host = Host(tmp_path / "state", tmp_path / "host.sock", launch_builder=slow_builder, auth_check=auth)
        serving = asyncio.create_task(host.serve())
        await until(lambda: host.socket_path.exists())
        client = Client(host.socket_path)
        try:
            for _ in range(300):
                health = await client.acall("health")
                if health.get("launch_preconditions"):
                    break
                await asyncio.sleep(.05)
            assert health.get("questions") == 1 and health.get("launch_preconditions") == 1
            first, second, third = (str(uuid.uuid4()) for _ in range(3))

            def launch(sid, preconditions):
                return client.acall("launch", native_uuid=sid, cwd=str(tmp_path), model="haiku", effort="low",
                                    system_prompt="fixture", role="worker", socket_handle="[ap:RACE01] a job",
                                    preconditions=preconditions)
            answers = await asyncio.gather(launch(first, {"socket_idle": "[ap:RACE01]"}),
                                           launch(second, {"socket_idle": "[ap:RACE01] the same node"}),
                                           return_exceptions=True)
            admitted = [a for a in answers if isinstance(a, dict)]
            refused = [a for a in answers if isinstance(a, HostError)]
            assert len(admitted) == 1 and len(refused) == 1, answers
            winner = admitted[0]["native_uuid"]
            loser = second if winner == first else first
            assert str(refused[0]).startswith(f"LaunchRefused: socket_busy: cc-{winner} still running on")
            assert host.store.get("sessions", loser) is None and not (host.root / loser).exists()
            with pytest.raises(HostError, match=f"LaunchRefused: seat_cap: 1 busy Claude seat\\(s\\), cap 1: cc-{winner}"):
                await client.acall("launch", native_uuid=third, cwd=str(tmp_path), model="haiku", effort="low",
                                   system_prompt="fixture", role="worker", preconditions={"seats_below": 1})
            assert host.store.get("sessions", third) is None and not (host.root / third).exists()
            await until(lambda: host.sessions[winner].record.get("state") == "ready")
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_the_host_seat_cap_leaves_conductor_forks_out(tmp_path):
    """R11, host side: seats_below counts busy seats from cards less the Conductor forks (their card's labels carry
    fork_source conductor), so a busy Conductor fork never fills the cap; any other busy worker still does."""
    import asyncio
    import sys as system
    from claude_headless.catalog import launch as catalog_launch
    from claude_headless.client import Client, HostError
    from claude_headless.host import Host
    from test_claude_headless_host import FIXTURE, auth, teardown, until

    assert catalog_launch.conductor_fork('{"labels": {"fork_source": "conductor"}}')
    assert not catalog_launch.conductor_fork('{"labels": {"fork_source": "manager"}}')
    assert not catalog_launch.conductor_fork('not json') and not catalog_launch.conductor_fork('{"labels": null}')

    def slow_builder(run_dir, **kwargs):   # the native process answers initialize two seconds late: busy meanwhile
        from claude_headless.host import private_file
        for name in ("settings.json", "mcp.json", "prompt.md"):
            private_file(run_dir / name, b"fixture")
        return {"argv": ["sh", "-c", f'sleep 2; exec "{system.executable}" "{FIXTURE}"'], "env": dict(os.environ),
                "safe": {"fixture": True}}

    async def scenario():
        host = Host(tmp_path / "state", tmp_path / "host.sock", launch_builder=slow_builder, auth_check=auth)
        serving = asyncio.create_task(host.serve())
        await until(lambda: host.socket_path.exists())
        client = Client(host.socket_path)
        try:
            for _ in range(300):
                health = await client.acall("health")
                if health.get("launch_preconditions"):
                    break
                await asyncio.sleep(.05)
            assert health.get("launch_preconditions") == 1
            fork, seat, third = (str(uuid.uuid4()) for _ in range(3))

            def launch(sid, labels=None, preconditions=None):
                return client.acall("launch", native_uuid=sid, cwd=str(tmp_path), model="haiku", effort="low",
                                    system_prompt="fixture", role="worker", labels=labels,
                                    **({"preconditions": preconditions} if preconditions else {}))
            await launch(fork, {"kind": "fork", "fork_source": "conductor"})
            assert tuple(host.store.db.execute("SELECT busy FROM cards WHERE sid = ?", (fork,)).fetchone()) == (1,)
            admitted = await launch(seat, preconditions={"seats_below": 1})   # the busy Conductor fork is not counted
            assert admitted["native_uuid"] == seat
            with pytest.raises(HostError, match=f"LaunchRefused: seat_cap: 1 busy Claude seat\\(s\\), cap 1: cc-{seat}$"):
                await launch(third, preconditions={"seats_below": 1})
            assert host.store.get("sessions", third) is None
            await until(lambda: all(host.sessions[s].record.get("state") == "ready" for s in (fork, seat)))
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_the_client_cap_leaves_conductor_forks_out_counted_and_refused_alike(offline, fast_questions, monkeypatch):
    """R2/R11, client side: busy Conductor forks are never counted toward the cap, a Conductor fork's own start is
    never refused by it and carries no seats_below precondition, and the quota (exit 6) still applies to it."""
    import oc_claude
    monkeypatch.setattr(backend, "_quota_usage", lambda *a: {"ok": False})
    monkeypatch.setattr(backend, "journal_guard_refusal", lambda *a, **k: None)
    records = [r for r in seat_records(2) if not (r.get("role") in backend.SEAT_ROLES and backend.seat_busy(r))]
    busy = lambda i, labels: {**records[i], "role": "worker", "owner": "host", "state": "ready",  # noqa: E731
                              "exit_code": None, "native_session_state": "running", "labels": labels}
    forks = [busy(i, {"kind": "fork", "fork_source": "conductor"}) for i in range(5)]
    host = QuestionHost(records[10:] + forks)
    guard = backend.quota_guard(host, role="worker", settings=SETTINGS, account=WORK, now=NOW, out=lambda _: None)
    assert guard["busy_seats"] == 0                       # five busy Conductor forks fill nothing
    seats = [busy(i, {"kind": "seat"}) for i in range(5, 10)]
    host = QuestionHost(records[10:] + forks + seats)
    with pytest.raises(backend.SeatError) as refused:      # an ordinary worker still meets the cap
        backend.quota_guard(host, role="worker", settings=SETTINGS, account=WORK, now=NOW, out=lambda _: None)
    assert refused.value.exit_code == backend.EXIT_CAP and all(f["execution_id"] not in str(refused.value) for f in forks)
    mine = {"kind": "fork", "fork_source": "conductor"}
    guard = backend.quota_guard(host, role="worker", settings=SETTINGS, account=WORK, now=NOW, out=lambda _: None,
                                labels=mine)              # a Conductor fork's own start: never refused by the cap
    assert guard["busy_seats"] == 5
    host.health["launch_preconditions"] = 1
    assert oc_claude.launch_preconditions(host, role="worker", settings=SETTINGS, socket=None, enforce_quota=True,
                                          labels=mine) is None
    assert oc_claude.launch_preconditions(host, role="worker", settings=SETTINGS, socket=None, enforce_quota=True,
                                          labels={"kind": "fork", "fork_source": "manager"}) == {"seats_below": 5}
    exhausted = {**seats[0], "last_rate_limit_at": NOW - 60, "last_rate_limit_account": dict(WORK),
                 "last_rate_limit_cursor": f"{seats[0]['native_uuid']}:999",
                 "last_rate_limit_info": {"status": "allowed", "rateLimitType": "seven_day",
                                          "unifiedWindows": {"seven_day": {"utilization": 0.99,
                                                                           "resetsAt": NOW + 3600}}}}
    host = QuestionHost(records[10:] + forks + [exhausted])
    with pytest.raises(backend.SeatError) as quota:        # the quota guard is unchanged for a Conductor fork
        backend.quota_guard(host, role="worker", settings=SETTINGS, account=WORK, now=NOW, out=lambda _: None,
                            labels=mine)
    assert quota.value.exit_code == backend.EXIT_QUOTA


class LaunchHost(QuestionHost):
    """Announces launch preconditions; its launch refuses as the core's check_launch would."""
    def __init__(self, records, refusal):
        super().__init__(records)
        self.health.update(launch_preconditions=1, account_admission=False)
        self.refusal = refusal

    def call(self, method, wait=None, **params):
        if method == "launch":
            from claude_headless.errors import SEAT_CAP, SOCKET_BUSY
            self.calls.append((method, params))
            code = SEAT_CAP if self.refusal.startswith("seat_cap") else SOCKET_BUSY
            raise backend.SeatError(f"❌ Claude host launch: LaunchRefused: {self.refusal}", backend.EXIT_ERROR,
                                    code=code)
        return super().call(method, wait=wait, **params)


@pytest.mark.parametrize("refusal", ["seat_cap", "socket_busy"])
def test_a_launch_carries_todays_checks_and_a_refusal_keeps_todays_words(refusal, offline, fast_questions, monkeypatch,
                                                                        tmp_path):
    import oc_claude
    monkeypatch.setattr(backend, "_quota_usage", lambda *a: {"ok": False})
    monkeypatch.setattr(backend, "journal_guard_refusal", lambda *a, **k: None)
    monkeypatch.setattr(oc_claude, "start_lock", lambda host: __import__("contextlib").nullcontext())
    records = seat_records(4)
    blocker = next(r for r in records if r["role"] == "worker" and backend.seat_busy(r))
    blocker["socket"] = "[ap:SOCKZ9]"
    host = LaunchHost(records, f"{refusal}: {blocker['execution_id']} still running")
    settings = {**SETTINGS, "claude_max_seats": 50}
    with pytest.raises(backend.SeatError) as refused:
        oc_claude.start(model="claude-opus-5-5", effort="high", system_prompt="s", prompt="p", role="worker",
                        cwd=str(tmp_path), socket="[ap:SOCKZ9]", host=host, settings=settings, socket_guard=True,
                        out=lambda _: None)
    launch, = [params for method, params in host.calls if method == "launch"]
    assert launch["preconditions"] == {"seats_below": 50, "socket_idle": "[ap:SOCKZ9]"}
    text = str(refused.value)
    if refusal == "seat_cap":
        busy = sum(1 for r in records if r["role"] in backend.SEAT_ROLES and backend.seat_busy(r))
        assert refused.value.exit_code == backend.EXIT_CAP
        assert text.startswith(f"❌ Claude seat cap: {busy} seat(s) already busy (cap 50); wait for one to finish")
    else:
        assert refused.value.exit_code == backend.EXIT_ERROR
        assert text.startswith("❌ refusing to start: socket [ap:SOCKZ9] already has a session that is still running:")
        assert f"   {blocker['execution_id']} · " in text and "`--force` only if you are certain." in text
    assert "(nothing started)" in text


def test_a_host_without_preconditions_gets_todays_launch(offline, monkeypatch):
    import oc_claude
    host = QuestionHost([])
    assert oc_claude.launch_preconditions(host, role="worker", settings=SETTINGS, socket="[ap:S]",
                                          enforce_quota=True) is None
    host.health["launch_preconditions"] = 1
    assert oc_claude.launch_preconditions(host, role="conductor", settings=SETTINGS, socket=None,
                                          enforce_quota=True) is None   # no cap for a Conductor, no guard ran
    assert oc_claude.launch_preconditions(host, role="helper", settings=SETTINGS, socket=None,
                                          enforce_quota=False) is None


# ------------------------------------------------------------------------------------ the Reader's refusal

def scratch_host(answers):
    """A one-packet-per-connection unix socket host answering ``answers`` in turn (the last one repeats)."""
    import shutil
    import socket as sockets
    import struct
    import tempfile
    import threading
    folder = tempfile.mkdtemp(prefix="c1rd", dir="/tmp")
    path = Path(folder) / "h.sock"
    server = sockets.socket(sockets.AF_UNIX)
    server.bind(str(path))
    server.listen(8)
    served = []

    def serve():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            with connection:
                length = struct.unpack("!Q", connection.recv(8))[0]
                data = b""
                while len(data) < length:
                    data += connection.recv(length - len(data))
                served.append(json.loads(data))
                reply = json.dumps(answers[min(len(served), len(answers)) - 1]).encode()
                connection.sendall(struct.pack("!Q", len(reply)) + reply)
    threading.Thread(target=serve, daemon=True).start()

    def close():
        server.close()
        shutil.rmtree(folder, ignore_errors=True)
    return path, served, close


def test_reader_unavailable_is_waited_out_by_a_required_read_and_unknown_to_an_observer(monkeypatch):
    monkeypatch.setattr(backend.time, "sleep", lambda s: None)
    refusal = {"ok": False, "error": "ReaderUnavailable", "message": "busy"}
    answer = {"ok": True, "result": {"records": [], "cursor": None, "has_more": False}}
    path, served, close = scratch_host([refusal, answer])
    try:
        required = backend.HostConnection(path, wait=True)
        assert required.call("list", paged=True) == answer["result"] and len(served) == 2
        observer = backend.HostConnection(path)
        path2, served2, close2 = scratch_host([refusal])
        try:
            observer = backend.HostConnection(path2)
            with pytest.raises(backend.SeatError) as unknown:
                observer.call("list", wait=False, paged=True)
            assert unknown.value.exit_code == backend.EXIT_UNKNOWN and not unknown.value.lost
            assert "Reader is unavailable" in str(unknown.value) and len(served2) == 1
        finally:
            close2()
    finally:
        close()


def test_a_cached_no_questions_health_is_read_again_and_follows_a_restart(monkeypatch):
    """Item 55: a long-lived caller connected to an older host follows a restart onto one that answers questions."""
    class Client:
        def __init__(self):
            self.health = {"protocol_version": 1, "seat_interface": 1}
            self.calls = []

        def call(self, method, **params):
            self.calls.append(method)
            return self.health

    fake = Client()
    host = backend.connect("/no-live-host/c1.sock", client=fake, wait=False)
    assert not backend.asks_questions(host) and fake.calls == ["health"]   # fresh: no second read
    fake.health = {**fake.health, "questions": 1}                         # the host restarts onto the new build
    monkeypatch.setattr(backend.time, "monotonic", lambda: host.health_at + backend.QUESTIONS_RECHECK_S)
    assert backend.asks_questions(host) and fake.calls == ["health", "health"]
    assert backend.asks_questions(host) and fake.calls == ["health", "health"]   # announced: never read again


def test_the_socket_run_number_never_waits_or_refuses_on_an_unreadable_history(monkeypatch, capsys):
    import oc_seat

    def unreadable(socket, **kwargs):
        raise backend.SeatError("❌ Claude host inventory: ReaderUnavailable: busy", backend.EXIT_NO_HOST)

    monkeypatch.setattr(oc_seat, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_seat.oc_claude, "sessions_on_socket", unreadable)
    number = oc_seat.SocketRunNumber("[ap:SOCKA1]", spawn=lambda work: work())
    assert number.stamp("[ap:SOCKA1] · a title") == "[ap:SOCKA1] · a title"
    assert "launching unnumbered" in capsys.readouterr().out
    pending = oc_seat.SocketRunNumber("[ap:SOCKA1]", spawn=lambda work: None)   # still being read: never waited on
    assert pending.stamp("t") == "t"


def test_an_unreadable_host_is_a_seat_error_never_an_empty_quota(offline):
    class Gone(QuestionHost):
        def call(self, method, **params):
            raise backend.SeatError("❌ no Claude host at /x (FileNotFoundError)", backend.EXIT_NO_HOST)

    with pytest.raises(backend.SeatError):
        backend.quota_rows(Gone([]))
    with pytest.raises(backend.SeatError):
        backend.quota_rows(Gone([], questions=False))
