"""P3 r1 unit proofs: isolated runtime spawns (F1), due-look storms (F2), lossless retention cursors (F3), L1 no-op.

Every proof seeds native delivery as factual SQLite fixture rows and drives the real ``Mail`` over its own tmp_path
store. Nothing here imports a MailWorker, a prepared Door, the Room or any later piece, and no store outside the
test's private tmp_path is touched.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import subprocess

import pytest

from engine.msg import Mail
from engine.store import FILE_NAME, STORE_DIR_ENV, Store


A = "cc-aaaaaaaa-0000-4000-8000-000000000001"
B = "cc-bbbbbbbb-0000-4000-8000-000000000002"
DAY = 86400.0
BODY = "Retain this exact body"
BODY_SHA = hashlib.sha256(BODY.encode("utf-8")).hexdigest()


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@contextmanager
def _mailbox(tmp_path, *, clock=None):
    clock = clock or Clock()
    with Store.open(tmp_path / "mailbox" / FILE_NAME, create=True) as store:
        Mail.ensure(store)
        mail = Mail(store, None, clock=clock)
        yield mail, store, clock


def _send(mail, key, **changes):
    envelope = dict(
        key=key, kind="steer", sender="manager", recipient="role:allocator", body=BODY,
        authority="manager", sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
    )
    envelope.update(changes)
    return mail.send(**envelope)


def _update(store, message_id, **values):
    assignments = ", ".join(f"{column} = ?" for column in values)
    with store.write("msg") as tx:
        tx.execute(f"UPDATE msg_messages SET {assignments}, version = version + 1 WHERE id = ?",
                   (*values.values(), message_id))


def _attempt(store, message_id, *, state, adapter, next_look_at=None, n=1):
    with store.write("msg") as tx:
        tx.execute(
            "INSERT INTO msg_attempts(message, n, state, requested_by, worker_boot_id, worker_pid, "
            "worker_start_ticks, worker_unit, taken_at, session, adapter, native_message_id, body_sha, next_look_at) "
            "VALUES (?, ?, ?, 'fixture', 'fixture-boot', 99999999, 1, 'oc-mail-unit', 999.0, ?, ?, 'fixture-native', "
            "?, ?)",
            (message_id, n, state, A, adapter, BODY_SHA, next_look_at),
        )
    return _attempt_fields(store, n=n, message_id=message_id)


def _attempt_fields(store, *, message_id=None, attempt_id=None, n=None):
    if attempt_id is not None:
        row = store.read("SELECT * FROM msg_attempts WHERE id = ?", (attempt_id,))[0]
    else:
        row = store.read("SELECT * FROM msg_attempts WHERE message = ? AND n = ?", (message_id, n))[0]
    return dict(row)


def _obligation(store, message_id):
    return dict(store.read("SELECT * FROM msg_handover_obligations WHERE message = ?", (message_id,))[0])


def _steps_until_exhausted(mail, now, limit=12):
    """Follow every returned cursor strictly (never resetting it) and hand back all steps for the cap assertions."""
    steps = []
    after = None
    for _ in range(limit):
        step = mail.prune_step(now, after=after)
        steps.append(step)
        assert step.deleted <= 500, "one retention step never deletes past the act cap"
        assert step.examined <= 2000, "one retention step never examines past the examine budget"
        if step.exhausted:
            return steps
        after = step.cursor
        assert after is not None, "a non-exhausted retention step must carry a resume cursor"
    raise AssertionError("retention never converged: the cursor stopped advancing")


def _seed_messages(store, count, *, kind, settled_at, first_index=0, with_attempt=False):
    """Seed ``count`` settled rows older than the 90-day cutoff in one transaction; return their message ids."""
    ids = []
    with store.write("msg") as tx:
        for offset in range(count):
            index = first_index + offset
            at = settled_at + index * 0.001
            cursor = tx.execute(
                "INSERT INTO msg_messages(key, kind, sender, sender_actor, sender_class, author_kind, authority, "
                "recipient, \"when\", body, body_sha, state, version, created_at, due_at, settled_at) "
                "VALUES (?, ?, 'engine', 'engine', 'system', 'system_notice', 'system', 'manager', 'now', ?, ?, "
                "'withdrawn', 1, ?, ?, ?)",
                (f"seed:{kind}:{index}", kind, BODY, BODY_SHA, at, at, at),
            )
            message_id = int(cursor.lastrowid)
            ids.append(message_id)
            if with_attempt:
                tx.execute(
                    "INSERT INTO msg_attempts(message, n, state, requested_by, worker_boot_id, worker_pid, "
                    "worker_start_ticks, worker_unit, taken_at, session, adapter, native_message_id, body_sha) "
                    "VALUES (?, 1, 'resolved', 'fixture', 'fixture-boot', 99999999, 1, 'oc-mail-unit', 999.0, ?, "
                    "'claude', 'fixture-native', ?)",
                    (message_id, A, BODY_SHA),
                )
    return ids


# ------------------------------------------------------------------ F1: one runtime's spawn failure

def test_f1_one_runtime_spawn_failure_never_blocks_the_other_runtimes(tmp_path, monkeypatch):
    """``UnitExists`` for antigravity must not stop opencode's launch nor fail the keeper's pass."""
    with _mailbox(tmp_path) as (mail, store, clock):
        for adapter in ("antigravity", "opencode"):
            row = _send(mail, f"due look {adapter}")
            _update(store, row["id"], state="uncertain")
            _attempt(store, row["id"], state="uncertain", adapter=adapter, next_look_at=clock.now)

        import oc_usage_wake

        calls = []

        def fake_spawn(argv, **kwargs):
            calls.append((argv, kwargs))
            if kwargs.get("unit_name") == "oc-mail-antigravity":
                raise subprocess.CalledProcessError(1, argv, stderr=b"UnitExists")

        # Production still uses the real branch: only the process starter is replaced.
        monkeypatch.setattr(oc_usage_wake, "_SPAWN", fake_spawn)
        monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)

        step = mail.step(clock.now)

        assert [kwargs["unit_name"] for _argv, kwargs in calls] == ["oc-mail-antigravity", "oc-mail-opencode"]
        assert step["launched"] == ["antigravity", "opencode"]
        argv, launch = calls[1]
        assert argv[-2:] == ["--runtime", "opencode"] and argv[1].endswith("oc.sh")
        assert launch["start_new_session"] is True and launch["close_fds"] is True
        assert launch["stdin"] is subprocess.DEVNULL
        assert launch["env"][STORE_DIR_ENV] == str(store.path.parent)


# ------------------------------------------------------------------ F2: no due-look storms

@pytest.mark.parametrize("as_state", ["admitted", "withdrawn", "send"])
def test_f2_resolve_clears_the_due_look_and_never_launches(tmp_path, as_state):
    with _mailbox(tmp_path) as (mail, store, clock):
        row = _send(mail, f"resolved {as_state}")
        _update(store, row["id"], state="uncertain")
        attempt = _attempt(store, row["id"], state="uncertain", adapter="opencode", next_look_at=clock.now)

        mail.resolve(row["id"], as_state=as_state, by="manager", why="Resolved for the proof")

        assert _attempt_fields(store, attempt_id=attempt["id"])["next_look_at"] is None
        launches = []
        mail.spawn = lambda argv, **kwargs: launches.append(argv)
        assert mail.step(clock.now)["launched"] == []
        assert launches == []


def test_f2_restore_held_message_never_launches_a_look_worker(tmp_path):
    with _mailbox(tmp_path) as (mail, store, clock):
        held = _send(mail, "restored held")
        _update(store, held["id"], state="held")
        _attempt(store, held["id"], state="uncertain", adapter="claude", next_look_at=clock.now)
        lookable = _send(mail, "still lookable")
        _update(store, lookable["id"], state="uncertain")
        _attempt(store, lookable["id"], state="uncertain", adapter="opencode", next_look_at=clock.now)

        launches = []
        mail.spawn = lambda argv, **kwargs: launches.append(argv)
        step = mail.step(clock.now)

        # The held message is filtered out; the non-held control still launches, so the filter is not vacuous.
        assert step["launched"] == ["opencode"]
        assert [argv[-1] for argv in launches] == ["opencode"]


@pytest.mark.parametrize("state", ["held", "pending", "withdrawn"])
def test_f2_settle_to_a_resolved_attempt_clears_the_due_look(tmp_path, state):
    with _mailbox(tmp_path) as (mail, store, clock):
        row = _send(mail, f"settled {state}")
        attempt = _attempt(store, row["id"], state="sending", adapter="claude", next_look_at=clock.now)

        mail.settle(row["id"], attempt_id=attempt["id"], state=state)

        after = _attempt_fields(store, attempt_id=attempt["id"])
        assert (after["state"], after["next_look_at"]) == ("resolved", None)


def test_f2_settle_to_uncertain_keeps_its_due_look(tmp_path):
    with _mailbox(tmp_path) as (mail, store, clock):
        row = _send(mail, "still uncertain")
        attempt = _attempt(store, row["id"], state="sending", adapter="claude", next_look_at=clock.now)

        mail.settle(row["id"], attempt_id=attempt["id"], state="uncertain")

        after = _attempt_fields(store, attempt_id=attempt["id"])
        assert (after["state"], after["next_look_at"]) == ("uncertain", clock.now)


# ------------------------------------------------------------------ F3: lossless stepped retention

def test_f3_more_than_the_act_cap_clears_every_eligible_body(tmp_path):
    """> 500 eligible rows must lose 0 rows: the cursor never runs past an unacted row."""
    with _mailbox(tmp_path) as (mail, store, clock):
        now = clock.now + 31 * DAY
        assert len(_seed_messages(store, 600, kind="steer", settled_at=clock.now)) == 600

        steps = _steps_until_exhausted(mail, now)

        cleared = store.read("SELECT COUNT(*) AS total FROM msg_messages WHERE key LIKE ? AND body IS NULL",
                             ("seed:%",))[0]["total"]
        assert cleared == 600
        assert sum(step.deleted for step in steps) == 600
        assert len(steps) >= 2, "the cap must bind at least once for the proof to mean anything"


def test_f3_two_thousand_protected_rows_advance_to_the_unprotected_tail(tmp_path):
    """> 2,000 protected rows must not livelock the 90-day phase before it reaches the unprotected tail."""
    with _mailbox(tmp_path) as (mail, store, clock):
        now = clock.now + 91 * DAY
        protected = _seed_messages(store, 2050, kind="ask", settled_at=clock.now, with_attempt=True)
        unprotected = _seed_messages(store, 5, kind="steer", settled_at=clock.now, first_index=2050,
                                     with_attempt=True)

        steps = _steps_until_exhausted(mail, now)

        left = {row["message"] for row in store.read("SELECT message FROM msg_attempts")}
        assert left.isdisjoint(set(unprotected)), "the unprotected 90-day tail must be reached and pruned"
        assert left <= set(protected)
        assert store.read("SELECT COUNT(*) AS total FROM msg_attempts")[0]["total"] == 2050
        assert len(steps) >= 2


# ------------------------------------------------------------------ L1: the handover no-op guard

def test_l1_unchanged_handover_owner_never_bumps_the_obligation_version(tmp_path, monkeypatch):
    with _mailbox(tmp_path) as (mail, store, clock):
        source = _send(mail, "handover source", recipient="manager")
        _update(store, source["id"], state="delivered", delivered_to=B, delivered_scope="role:primary",
                delivered_tenure=0, delivered_at=900.0, settled_at=900.0, consumed_state="unknown")
        notice_key = f"inherit:M-{source['id']}:manager:role:primary:1:{A}"
        notice = _send(mail, notice_key, kind="notice", sender="engine", recipient="role:primary", when="now",
                       authority="system", sender_actor="engine", sender_class="system",
                       author_kind="system_notice", about=f"handover:M-{source['id']}")
        with store.write("msg") as tx:
            tx.execute(
                "INSERT INTO msg_handover_obligations(message, scope, owner_scope, owner_tenure, owner_session, "
                "notice, state, opened_at, version) VALUES (?, 'manager', 'role:primary', 1, ?, ?, 'open', ?, 1)",
                (source["id"], A, notice["id"], clock.now),
            )
        monkeypatch.setattr(mail, "_holder_tuple", lambda message: ("role:primary", 1, A))

        for _ in range(3):
            with store.write("msg") as tx:
                mail._handover_candidate(tx, source["id"], clock.now)
        assert _obligation(store, source["id"])["version"] == 1, "an unchanged owner must not write or bump version"

        monkeypatch.setattr(mail, "_holder_tuple", lambda message: ("role:primary", 2, A))
        with store.write("msg") as tx:
            mail._handover_candidate(tx, source["id"], clock.now)
        assert _obligation(store, source["id"])["version"] == 2, "a changed owner must still be written"
