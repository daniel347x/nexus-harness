"""Immutable W2-A T1 acceptance: P1 only, from locked [ap:Z6W2VV] sections 6.1, 6.2 and 9.1.

The mailbox DDL below is inert contract fixture data, not a Mail implementation.
P1 must work before engine.msg, engine.strand, Door extensions or Room extensions
exist. Every store is opened through the real Store on the runner's ext4 tmp_path.
No missing P1 operation is replaced, skipped or treated as an expected failure.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import stat
import subprocess
import sys
import textwrap

import pytest

from engine import store as store_module
from engine.store import FILE_NAME, Store, StoreError, WriteRefused


SCRIPTS = Path(__file__).resolve().parent
MODULE_UNION = ("engine", "seats", "meta", "sb", "desk", "alloc", "mark", "msg", "strand", "dk", "prog")
MAIL_KINDS = (
    "mail.sent", "mail.delivered", "mail.withdrawn", "mail.returned", "mail.held",
    "mail.resolved", "mail.answered", "mail.handover_opened", "mail.handover_resolved",
    "review_presentation_retry",
)
STRAND_KINDS = ("strand.recorded",)

# Certified D-1's first four steps are immutable. P1 appends step 5.
D1_ENGINE_SCHEMA = (
    (
        "CREATE TABLE engine_once(key TEXT PRIMARY KEY, intent TEXT NOT NULL, intent_at REAL NOT NULL, "
        "outcome TEXT, outcome_at REAL, evidence TEXT)",
        "CREATE INDEX engine_once_pending ON engine_once(intent_at) WHERE outcome IS NULL",
    ),
    (
        "CREATE TABLE engine_heartbeat(id INTEGER PRIMARY KEY CHECK (id = 1), pass INTEGER NOT NULL, "
        "started_at REAL NOT NULL, ended_at REAL, pid INTEGER, steps TEXT, errors TEXT)",
    ),
    (
        "CREATE TABLE engine_events(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL, "
        "module TEXT NOT NULL, program TEXT, session TEXT, subject TEXT, body TEXT NOT NULL)",
        "CREATE INDEX engine_events_at ON engine_events(at)",
        "CREATE INDEX engine_events_program ON engine_events(program, at)",
    ),
    ("CREATE INDEX IF NOT EXISTS engine_once_outcome_at ON engine_once(outcome_at)",),
)

# Only the two tables Store's P1 restore consumer touches, copied from section 6.3.
# These are installed with Store.schema; registration and authorization stay real.
MAIL_FIXTURE_DDL = (
    """
    CREATE TABLE msg_messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK(kind IN
            ('steer','ask','answer','ruling','notice','wake','note','relay','batch','reminder','offer')),
        sender TEXT NOT NULL,
        sender_session TEXT,
        stamp TEXT,
        authority TEXT NOT NULL CHECK(authority IN ('dan','manager','desk','conductor','worker','system')),
        sender_actor TEXT NOT NULL,
        sender_class TEXT NOT NULL,
        author_kind TEXT NOT NULL,
        policy_kinds TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(policy_kinds)),
        delegation_ap TEXT CHECK(delegation_ap IS NULL OR delegation_ap LIKE '[ap:%]'),
        resume_grant TEXT NOT NULL DEFAULT 'none' CHECK(resume_grant IN ('none','dan_follow_up')),
        follow_up_ap TEXT CHECK(follow_up_ap IS NULL OR follow_up_ap LIKE '[ap:%]'),
        disposition TEXT CHECK(disposition IS NULL OR disposition IN ('take','decline')),
        recipient TEXT NOT NULL,
        program TEXT CHECK(program IS NULL OR program LIKE '[ap:%]'),
        "when" TEXT NOT NULL CHECK("when" IN ('now','idle','with_next')),
        not_before REAL,
        body TEXT,
        body_sha TEXT NOT NULL,
        reply_to INTEGER REFERENCES msg_messages(id),
        repeats INTEGER REFERENCES msg_messages(id),
        about TEXT,
        about_rev INTEGER,
        wake_landed INTEGER NOT NULL DEFAULT 0 CHECK(wake_landed IN (0,1)),
        no_redirect INTEGER NOT NULL DEFAULT 0 CHECK(no_redirect IN (0,1)),
        intended_session TEXT,
        intended_leg TEXT,
        state TEXT NOT NULL CHECK(state IN
            ('pending','delivering','uncertain','held','delivered','withdrawn','returned')),
        version INTEGER NOT NULL DEFAULT 1,
        created_at REAL NOT NULL,
        due_at REAL NOT NULL,
        delivered_at REAL,
        settled_at REAL,
        delivered_to TEXT,
        delivered_scope TEXT,
        delivered_tenure INTEGER,
        native_message_id TEXT,
        consumed_state TEXT CHECK(consumed_state IS NULL OR consumed_state IN ('consumed','not_consumed','unknown')),
        consumed_at REAL,
        answered_by INTEGER REFERENCES msg_messages(id),
        answered_at REAL,
        waiting_for TEXT CHECK(waiting_for IS NULL OR waiting_for IN
            ('busy','no_live_holder','unknown_coverage','not_before','resume_failed','invalid','fenced')),
        why TEXT,
        legacy INTEGER NOT NULL DEFAULT 0 CHECK(legacy IN (0,1)),
        delivered_via INTEGER REFERENCES msg_messages(id),
        CHECK(resume_grant = 'none' OR (authority = 'dan' AND follow_up_ap LIKE '[ap:%]')),
        CHECK(NOT (kind IN ('ruling','answer','notice') AND wake_landed != 0))
    )
    """,
    """
    CREATE TABLE msg_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message INTEGER NOT NULL REFERENCES msg_messages(id),
        n INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('sending','admitted','refused','uncertain','abandoned','resolved')),
        requested_by TEXT NOT NULL,
        worker_boot_id TEXT NOT NULL,
        worker_pid INTEGER NOT NULL,
        worker_start_ticks INTEGER NOT NULL,
        worker_unit TEXT NOT NULL,
        taken_at REAL NOT NULL,
        session TEXT NOT NULL,
        target_leg TEXT,
        tenure INTEGER,
        adapter TEXT NOT NULL CHECK(adapter IN ('claude','opencode','antigravity','inbox')),
        resumed INTEGER NOT NULL DEFAULT 0 CHECK(resumed IN (0,1)),
        native_message_id TEXT NOT NULL,
        body_sha TEXT NOT NULL,
        composed_body TEXT,
        carried_note_ids TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(carried_note_ids)),
        write_started_at REAL,
        next_look_at REAL,
        admitted_at REAL,
        consumed_at REAL,
        unknown_since REAL,
        refusal TEXT,
        evidence TEXT,
        resolved_as TEXT,
        resolved_by TEXT,
        resolved_why TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        UNIQUE(message, n)
    )
    """,
    "CREATE UNIQUE INDEX msg_attempts_one_sending_per_session ON msg_attempts(session) WHERE state='sending'",
    # Fixture-only audit triggers observe actual SQLite ordering, including before SIGKILL.
    "CREATE TABLE msg_p1_audit(n INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL, identity TEXT NOT NULL)",
    """
    CREATE TRIGGER msg_p1_audit_hold AFTER UPDATE ON msg_messages
    WHEN OLD.state != 'held' AND NEW.state = 'held'
    BEGIN INSERT INTO msg_p1_audit(event, identity) VALUES ('hold', NEW.key); END
    """,
    """
    CREATE TRIGGER msg_p1_audit_abandon AFTER UPDATE ON msg_attempts
    WHEN OLD.state = 'sending' AND NEW.state = 'abandoned'
    BEGIN INSERT INTO msg_p1_audit(event, identity) VALUES ('abandon', CAST(NEW.id AS TEXT)); END
    """,
    """
    CREATE TRIGGER msg_p1_audit_alert BEFORE INSERT ON msg_messages
    WHEN NEW.key LIKE 'restore-marker-corrupt:%'
    BEGIN INSERT INTO msg_p1_audit(event, identity) VALUES ('alert', NEW.key); END
    """,
)

ACTIVE_KEYS = ("fixture:pending", "fixture:delivering:empty", "fixture:delivering:evidence", "fixture:uncertain")
PRESENTATION_KEYS = tuple(
    f"fixture:review:{state}:{why}"
    for state in ("withdrawn", "returned")
    for why in ("review_owner_changed", "review_route_unavailable")
)


def _rows(store, table, order="id"):
    return [dict(row) for row in store.read(f"SELECT * FROM {table} ORDER BY {order}")]


def _require_receipt_table(store):
    names = {row["name"] for row in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "engine_restore_receipts" in names, "P1 must append the engine restore receipt schema"


def _install_mail_fixture(store):
    """Install contract rows, not future Mail behavior; P1's own module registration is required."""
    store.schema("msg.p1_fixture", [MAIL_FIXTURE_DDL])
    store.schema("engine.p1_audit", [
        """
        CREATE TRIGGER engine_p1_audit_receipt BEFORE INSERT ON engine_restore_receipts
        BEGIN INSERT INTO msg_p1_audit(event, identity) VALUES ('receipt', NEW.receipt_id); END
        """,
    ])
    cases = [
        ("fixture:pending", "pending", None, None, "busy"),
        ("fixture:delivering:empty", "delivering", None, None, None),
        ("fixture:delivering:evidence", "delivering", None, None, "not_before"),
        ("fixture:uncertain", "uncertain", None, None, "unknown_coverage"),
        ("fixture:already-held", "held", "operator_hold", None, "fenced"),
        ("fixture:delivered", "delivered", None, None, None),
        ("fixture:withdrawn", "withdrawn", "operator", None, None),
        ("fixture:returned", "returned", "no_live_holder", None, None),
        ("fixture:not-a-review", "withdrawn", "review_owner_changed", "ordinary:M-1", None),
        ("fixture:operator-review", "withdrawn", "operator", "handover:M-1", None),
        ("fixture:delivered-review", "delivered", None, "handover:M-1", None),
    ]
    cases.extend(
        (f"fixture:review:{state}:{why}", state, why, "handover:M-1", None)
        for state in ("withdrawn", "returned")
        for why in ("review_owner_changed", "review_route_unavailable")
    )
    with store.write("msg") as tx:
        for number, (key, state, why, about, waiting_for) in enumerate(cases, 1):
            body = f"Retained fixture message {number}"
            tx.execute(
                'INSERT INTO msg_messages(key, kind, sender, authority, sender_actor, sender_class, author_kind, '
                'recipient, program, "when", body, body_sha, about, state, version, created_at, due_at, '
                'settled_at, waiting_for, why, native_message_id, intended_session, intended_leg) '
                "VALUES (?, 'notice', 'engine', 'system', 'engine', 'system', 'system_notice', "
                "?, '[ap:P1TEST]', 'now', ?, ?, ?, ?, ?, 100.0, 101.0, ?, ?, ?, ?, ?, ?)",
                (
                    key, f"session:cc-00000000-0000-4000-8000-{number:012d}", body,
                    hashlib.sha256(body.encode()).hexdigest(), about, state, 10 + number,
                    150.0 if state in ("withdrawn", "returned", "delivered") else None,
                    waiting_for, why, f"fixture-native-{number}",
                    f"cc-00000000-0000-4000-8000-{number:012d}", f"fixture-line:{number}",
                ),
            )
        ids = {row["key"]: row["id"] for row in tx.execute("SELECT id, key FROM msg_messages")}
        for number, (key, state, evidence) in enumerate((
            ("fixture:delivering:empty", "sending", None),
            ("fixture:delivering:evidence", "sending", '{"prior": "Keep this exact evidence"}'),
            ("fixture:uncertain", "uncertain", '{"prior": "Uncertain attempt"}'),
            ("fixture:delivered", "admitted", '{"prior": "Admitted attempt"}'),
            ("fixture:already-held", "sending", None),
        ), 1):
            tx.execute(
                "INSERT INTO msg_attempts(message, n, state, requested_by, worker_boot_id, worker_pid, "
                "worker_start_ticks, worker_unit, taken_at, session, adapter, native_message_id, body_sha, "
                "write_started_at, evidence) VALUES (?, 1, ?, 'fixture', 'fixture-boot', ?, 123, "
                "'oc-mail-claude', 110.0, ?, 'claude', ?, ?, 111.0, ?)",
                (
                    ids[key], state, 10000 + number,
                    f"cc-10000000-0000-4000-8000-{number:012d}",
                    f"attempt-native-{number}", "a" * 64, evidence,
                ),
            )
    return _rows(store, "msg_messages"), _rows(store, "msg_attempts")


def _valid_payload(path, *, phase="linking"):
    payload = {
        "schema_version": 1,
        "group": "N",
        "snapshot": "2026-12-09T23:41:07Z",
        "restored_at": "2026-12-10T00:17:43Z",
        "engine_db": str(path),
        "moved_aside": {"db": "A retained old database"},
        "consumed_at": None,
        # Rev 2 explicitly permits unknown additive keys.
        "schema": "backup-snapshot/1",
        "future_detail": {"reason": "Keep this additive field", "sequence": 7},
    }
    if phase != "absent":
        payload["phase"] = phase
    return payload


@dataclass
class MarkerFixture:
    path: Path
    marker_class: str
    payload: dict | None
    descriptor: int | None
    target: Path | None = None

    def fingerprint(self, path=None):
        """An already-open descriptor can witness bytes after chmod 000 without changing permissions."""
        path = self.path if path is None else Path(path)
        info = os.lstat(path)
        if stat.S_ISREG(info.st_mode):
            content = os.pread(self.descriptor, info.st_size + 1, 0)
        elif stat.S_ISLNK(info.st_mode):
            content = os.readlink(path)
        else:
            content = tuple(sorted(child.name for child in path.iterdir()))
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, stat.S_IMODE(info.st_mode), content)

    def identity(self):
        info = os.lstat(self.path)
        if self.marker_class == "valid":
            fields = "|".join(self.payload[key] for key in ("group", "snapshot", "restored_at", "engine_db"))
            return "valid:" + hashlib.sha256(fields.encode("utf-8")).hexdigest()[:24], None
        if self.marker_class == "malformed":
            raw = os.pread(self.descriptor, info.st_size + 1, 0)
            digest = hashlib.sha256(raw).hexdigest()[:24]
            receipt_id = f"corrupt:{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{digest}"
            quarantine = self.path.with_name(f"restore-marker.json.corrupt-{digest[:12]}-{info.st_ino}")
        else:
            receipt_id = f"unreadable:{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"
            quarantine = self.path.with_name(
                f"restore-marker.json.corrupt-unreadable-{info.st_dev}-{info.st_ino}"
            )
        return receipt_id, str(quarantine)


@contextmanager
def _marker(path, case, *, phase="linking"):
    """Create concrete marker classes, including real permission-denied and non-regular files."""
    marker_path = path.parent / "restore-marker.json"
    payload = _valid_payload(path, phase=phase)
    marker_class, target, descriptor = "valid", None, None
    if case == "valid_consumed":
        payload["consumed_at"] = "2026-12-10T00:18:00Z"
    elif case == "valid_consumed_text":
        # The contract requires a non-empty string, not timestamp parsing.
        payload["consumed_at"] = "A retained consumption marker"
    elif case in ("utf8", "json", "not_object"):
        marker_class = "malformed"
    elif case.startswith("bad:"):
        marker_class = "malformed"
        field = case.split(":", 1)[1]
        payload[field] = {
            "schema_version": 2, "group": "", "snapshot": "", "restored_at": "",
            "engine_db": "", "phase": "unfinished", "consumed_at": "",
        }[field]
    elif case.startswith("bad_type:"):
        marker_class = "malformed"
        payload[case.split(":", 1)[1]] = 7
    elif case == "missing_group":
        marker_class = "malformed"
        del payload["group"]
    elif case in ("unreadable", "directory", "symlink"):
        marker_class = "unreadable"

    raw = {
        "utf8": b"\xff\xfe\x80",
        "json": b'{"schema_version": 1,',
        "not_object": b'["A JSON array is not a marker"]',
    }.get(case, json.dumps(payload, sort_keys=True).encode("utf-8"))
    if case == "directory":
        marker_path.mkdir(mode=0o700)
    elif case == "symlink":
        target = path.parent / "marker-symlink-target.json"
        target.write_bytes(raw)
        marker_path.symlink_to(target)
    else:
        marker_path.write_bytes(raw)
        marker_path.chmod(0o600)
        descriptor = os.open(marker_path, os.O_RDONLY)
        if case == "unreadable":
            marker_path.chmod(0o000)
            # This is a real unreadable file, not a mocked read failure.
            with pytest.raises(PermissionError):
                marker_path.read_bytes()
    fixture = MarkerFixture(marker_path, marker_class, payload, descriptor, target)
    try:
        yield fixture
    finally:
        if descriptor is not None:
            os.close(descriptor)
        # Leave the runner able to remove only its own permission-denied fixture.
        for candidate in marker_path.parent.glob("restore-marker.json*"):
            if not candidate.is_symlink() and candidate.is_file():
                candidate.chmod(0o600)


def _assert_holds(store, before_messages, before_attempts, why):
    """Compare complete rows so unrelated envelopes and delivery identities cannot be lost."""
    messages = {row["key"]: row for row in _rows(store, "msg_messages")}
    ids = {row["key"]: row["id"] for row in before_messages}
    for before in before_messages:
        expected = dict(before)
        if before["key"] in ACTIVE_KEYS:
            expected.update(state="held", why=why, waiting_for=None, version=before["version"] + 1)
        elif before["key"] in PRESENTATION_KEYS:
            expected.update(state="held", why=why, settled_at=None, version=before["version"] + 1)
        assert messages[before["key"]] == expected
    attempts = {row["id"]: row for row in _rows(store, "msg_attempts")}
    abandoned_messages = {ids["fixture:delivering:empty"], ids["fixture:delivering:evidence"]}
    for before in before_attempts:
        after = attempts[before["id"]]
        expected = dict(before)
        if before["message"] in abandoned_messages:
            expected["state"] = "abandoned"
            if before["evidence"] is None:
                assert after["evidence"] is not None
                expected["evidence"] = after["evidence"]
        assert after == expected


def _assert_receipt_and_order(store, marker, receipt_id, quarantine, *, has_mail=True):
    receipts = _rows(store, "engine_restore_receipts", "receipt_id")
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["receipt_id"] == receipt_id
    assert receipt["marker_class"] == marker.marker_class
    assert receipt["status"] == ("held" if marker.marker_class == "valid" else "corrupt_quarantined")
    assert receipt["quarantined_path"] == quarantine
    assert receipt["held_messages"] == (len(ACTIVE_KEYS) if has_mail else 0)
    assert receipt["held_presentations"] == (len(PRESENTATION_KEYS) if has_mail else 0)
    assert isinstance(receipt["recorded_at"], float) and receipt["recorded_at"] > 1_000_000_000
    json.loads(receipt["details_json"])
    if not has_mail:
        return
    audit = _rows(store, "msg_p1_audit", "n")
    assert audit[-1]["event"] == "receipt" and audit[-1]["identity"] == receipt_id
    holds = [row for row in audit if row["event"] == "hold"]
    assert {row["identity"] for row in holds} == set(ACTIVE_KEYS + PRESENTATION_KEYS)
    assert len(holds) == len(ACTIVE_KEYS + PRESENTATION_KEYS)
    abandons = [row for row in audit if row["event"] == "abandon"]
    assert len(abandons) == 2
    alerts = [row for row in audit if row["event"] == "alert"]
    if marker.marker_class == "valid":
        assert alerts == []
        assert not store.read("SELECT id FROM msg_messages WHERE key LIKE 'restore-marker-corrupt:%'")
    else:
        assert len(alerts) == 1
        assert max(row["n"] for row in holds + abandons) < alerts[0]["n"] < audit[-1]["n"]
        alert_rows = [
            dict(row) for row in store.read(
                "SELECT * FROM msg_messages WHERE key=?", (f"restore-marker-corrupt:{receipt_id}",)
            )
        ]
        assert len(alert_rows) == 1
        alert = alert_rows[0]
        assert {key: alert[key] for key in (
            "kind", "when", "sender", "authority", "sender_actor", "sender_class",
            "author_kind", "recipient", "state",
        )} == {
            "kind": "notice", "when": "now", "sender": "engine", "authority": "system",
            "sender_actor": "engine", "sender_class": "system", "author_kind": "system_notice",
            "recipient": "manager", "state": "pending",
        }
        assert all(value in alert["body"] for value in (receipt_id, marker.marker_class, quarantine))


CRASH_BEFORE_STEP2 = """
    import json
    import os
    from pathlib import Path
    import signal
    import sys
    path = Path(sys.argv[1])
    marker = path.parent / "restore-marker.json"
    receipt_id = sys.argv[2]

    def kill_at_marker_boundary(event, args):
        if event == "os.rename" and (Path(args[0]) == marker or Path(args[1]) == marker):
            # A different real connection must already see the receipt. An
            # uncommitted insert or a rename before Step 1 cannot pass this.
            with Store.reader(path) as observer:
                rows = observer.read(
                    "SELECT receipt_id FROM engine_restore_receipts WHERE receipt_id=?", (receipt_id,)
                )
                assert len(rows) == 1, "Step 2 ran before the restore receipt committed"
            print(json.dumps({"checkpoint": "The receipt committed before Step 2", "receipt_id": receipt_id}),
                  flush=True)
            os.kill(os.getpid(), signal.SIGKILL)

    # CPython audits the real rename syscall used by os.replace, including
    # imported aliases. This is a filesystem boundary, not a production hook.
    sys.addaudithook(kill_at_marker_boundary)
    from engine.store import Store

    with Store.open(path):
        raise AssertionError("Store.open returned without completing the required marker transition")
"""


def _kill_before_step2(path, receipt_id):
    env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1", OC_ENGINE_SENDS="off")
    child = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(CRASH_BEFORE_STEP2), str(path), receipt_id],
        cwd=SCRIPTS.parent, env=env, capture_output=True, text=True, timeout=60,
    )
    assert child.returncode == -signal.SIGKILL, (
        "P1 must reach the post-commit marker boundary before the deliberate SIGKILL",
        child.returncode, child.stdout, child.stderr,
    )
    checkpoint = json.loads(child.stdout)
    assert checkpoint == {
        "checkpoint": "The receipt committed before Step 2",
        "receipt_id": receipt_id,
    }


def _finish_step2(path, marker, receipt_id, quarantine, monkeypatch):
    """Observe real fsync and replace calls; never replace the operation under test."""
    real_fsync, real_replace = os.fsync, os.replace
    events = []

    def fsync(descriptor):
        result = real_fsync(descriptor)
        info = os.fstat(descriptor)
        events.append(("sync", info.st_dev, info.st_ino, stat.S_ISDIR(info.st_mode)))
        return result

    def replace(source, destination, *args, **kwargs):
        if Path(source) == marker.path or Path(destination) == marker.path:
            with Store.reader(path) as observer:
                assert len(observer.read(
                    "SELECT receipt_id FROM engine_restore_receipts WHERE receipt_id=?", (receipt_id,)
                )) == 1, "Marker mutation must follow a committed receipt"
            if marker.marker_class == "valid":
                source_info = os.lstat(source)
                assert stat.S_IMODE(source_info.st_mode) == 0o600
                assert ("sync", source_info.st_dev, source_info.st_ino, False) in events
                staged = json.loads(Path(source).read_text(encoding="utf-8"))
                assert isinstance(staged["consumed_at"], str) and staged["consumed_at"]
            else:
                assert str(destination) == quarantine
            events.append(("replace", str(source), str(destination)))
        return real_replace(source, destination, *args, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(os, "fsync", fsync)
        patcher.setattr(os, "replace", replace)
        # An equivalent "from os import fsync/replace" in Store must receive
        # the same observation, without prescribing an import spelling.
        for name, value in tuple(vars(store_module).items()):
            if value is real_fsync:
                patcher.setattr(store_module, name, fsync)
            elif value is real_replace:
                patcher.setattr(store_module, name, replace)
        with Store.open(path) as recovered:
            _require_receipt_table(recovered)
    replacements = [index for index, event in enumerate(events) if event[0] == "replace"]
    assert len(replacements) == 1
    directory = os.stat(path.parent)
    assert ("sync", directory.st_dev, directory.st_ino, True) in events[replacements[0] + 1:]


def test_modules_and_closed_event_writer_vocabulary():
    """P1 preserves the producer union and registers precisely the locked mailbox event vocabulary."""
    assert store_module.MODULES == MODULE_UNION
    assert store_module.MSG_KINDS == MAIL_KINDS
    assert store_module.STRAND_KINDS == STRAND_KINDS
    for kind in MAIL_KINDS:
        assert kind in store_module.EVENT_KINDS
        assert store_module.WRITERS[kind] == ("msg",)
    assert store_module.WRITERS["strand.recorded"] == ("strand",)
    assert "strand.recorded" in store_module.EVENT_KINDS


def test_declared_multi_module_outbox_and_scoped_nesting(tmp_path):
    """Section 9.1's named P1 boundary: one real transaction, with narrower nested authorization."""
    path = tmp_path / "outbox" / FILE_NAME
    with Store.open(path) as store:
        for module in ("msg", "strand", "seats", "meta", "desk"):
            store.schema(f"{module}.p1_probe", [f"CREATE TABLE {module}_p1_probe(value TEXT)"])
        with Store.reader(path) as observer:
            trace = []
            store.db.set_trace_callback(trace.append)
            try:
                with store.write(("strand", "msg")) as outer:
                    assert outer.modules == frozenset(("msg", "strand"))
                    assert outer.prefixes == ("msg_", "strand_")
                    assert outer.module == "msg+strand"
                    outer.execute("INSERT INTO strand_p1_probe VALUES ('Outer strand')")
                    outer.execute("INSERT INTO msg_p1_probe VALUES ('Outer message')")
                    for foreign in ("seats", "meta", "desk", "engine"):
                        sql = (
                            "UPDATE engine_heartbeat SET pass=pass+1"
                            if foreign == "engine" else f"INSERT INTO {foreign}_p1_probe VALUES ('Undeclared')"
                        )
                        with pytest.raises(WriteRefused):
                            outer.execute(sql)
                    with pytest.raises(WriteRefused):
                        outer.execute("CREATE TABLE msgshadow_p1_probe(value TEXT)")
                    with store.write("msg") as inner:
                        assert inner is not outer
                        assert inner.modules == frozenset(("msg",))
                        assert inner.prefixes == ("msg_",)
                        assert inner.module == "msg"
                        inner.execute("INSERT INTO msg_p1_probe VALUES ('Inner message')")
                        with pytest.raises(WriteRefused):
                            inner.execute("INSERT INTO strand_p1_probe VALUES ('Inner strand')")
                        with pytest.raises(StoreError):
                            outer.execute("INSERT INTO strand_p1_probe VALUES ('Captured outer handle')")
                        with pytest.raises(StoreError):
                            with store.write(("msg", "strand")):
                                pass
                    with pytest.raises(StoreError):
                        inner.execute("INSERT INTO msg_p1_probe VALUES ('Ended child')")
                    with pytest.raises(StoreError):
                        with store.write("seats"):
                            pass
                    outer.execute("INSERT INTO strand_p1_probe VALUES ('Restored outer scope')")
                    with store.write(("msg", "strand")) as equal_child:
                        assert equal_child is not outer
                        assert equal_child.modules == outer.modules
                        equal_child.execute("SELECT COUNT(*) FROM strand_p1_probe")
                    assert observer.read("SELECT * FROM msg_p1_probe") == []
                    assert observer.read("SELECT * FROM strand_p1_probe") == []
                assert [row[0] for row in observer.read("SELECT value FROM msg_p1_probe ORDER BY rowid")] == [
                    "Outer message", "Inner message",
                ]
                assert [row[0] for row in observer.read("SELECT value FROM strand_p1_probe ORDER BY rowid")] == [
                    "Outer strand", "Restored outer scope",
                ]
            finally:
                store.db.set_trace_callback(None)
        controls = [sql.upper() for sql in trace if sql.upper().startswith(("BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT"))]
        assert controls == ["BEGIN IMMEDIATE", "COMMIT"]
        with pytest.raises(StoreError):
            outer.execute("INSERT INTO msg_p1_probe VALUES ('Ended outer')")
        with pytest.raises(RuntimeError, match="Roll back the whole outbox"):
            with store.write(("strand", "msg")) as tx:
                tx.execute("INSERT INTO strand_p1_probe VALUES ('Rolled back strand')")
                with store.write("msg") as nested:
                    nested.execute("INSERT INTO msg_p1_probe VALUES ('Rolled back message')")
                    nested.event("mail.sent", at=200.0, subject="fixture:rollback")
                raise RuntimeError("Roll back the whole outbox")
        assert not store.read("SELECT * FROM strand_p1_probe WHERE value LIKE 'Rolled back%'")
        assert not store.read("SELECT * FROM msg_p1_probe WHERE value LIKE 'Rolled back%'")
        assert not store.read("SELECT * FROM engine_events WHERE subject='fixture:rollback'")
        assert not store.db.in_transaction


@pytest.mark.parametrize("declaration", [
    ("strand", "msg"), ["strand", "msg", "strand"], {"msg", "strand"}, frozenset(("strand", "msg")),
    "iterator",
], ids=["tuple", "deduplicated list", "set", "frozen set", "non-empty iterator"])
def test_declared_modules_normalize_and_keep_read_paths_read_only(tmp_path, declaration):
    with Store.open(tmp_path / "normalization" / FILE_NAME) as store:
        store.schema("msg.p1_probe", ["CREATE TABLE msg_p1_probe(value TEXT)"])
        store.schema("strand.p1_probe", ["CREATE TABLE strand_p1_probe(value TEXT)"])
        wanted = iter(("strand", "msg", "msg")) if declaration == "iterator" else declaration
        with store.write(wanted) as outer:
            assert outer.modules == frozenset(("msg", "strand"))
            assert outer.prefixes == ("msg_", "strand_")
            assert outer.module == "msg+strand"
            with pytest.raises(ValueError, match="A caught child exception"):
                with store.write("msg") as child:
                    child.execute("INSERT INTO msg_p1_probe VALUES ('Shared outer atomicity')")
                    raise ValueError("A caught child exception")
            # Scoped nesting is not a nested transaction or a savepoint.
            assert outer.execute("SELECT COUNT(*) FROM msg_p1_probe").fetchone()[0] == 1
            outer.execute("INSERT INTO strand_p1_probe VALUES ('Outer still owns both prefixes')")
            with pytest.raises(WriteRefused):
                store.read("UPDATE msg_p1_probe SET value='A read wrote'")
            with store.read_snapshot() as snapshot:
                with pytest.raises(WriteRefused):
                    snapshot.read("DELETE FROM strand_p1_probe")
                with pytest.raises(StoreError):
                    with store.write(("msg", "strand")):
                        pass
        with Store.reader(store.path) as reader:
            with pytest.raises(WriteRefused):
                with reader.write(declaration):
                    pass
            assert reader.db.total_changes == 0
        assert store.read("SELECT COUNT(*) FROM msg_p1_probe")[0][0] == 1


def test_multi_module_ddl_and_executemany_keep_the_same_sqlite_authorizer(tmp_path):
    with Store.open(tmp_path / "all-statement-paths" / FILE_NAME) as store:
        store.schema("meta.p1_probe", ["CREATE TABLE meta_p1_probe(value TEXT)"])
        with store.write(("strand", "msg")) as outer:
            outer.execute("CREATE TABLE msg_p1_probe(value TEXT)")
            outer.execute("CREATE TABLE strand_p1_probe(value TEXT)")
            outer.executemany("INSERT INTO msg_p1_probe VALUES (?)", [("One message",), ("Another message",)])
            outer.executemany("INSERT INTO strand_p1_probe VALUES (?)", [("One strand",), ("Another strand",)])
            outer.execute("CREATE INDEX msg_p1_value ON msg_p1_probe(value)")
            outer.execute("CREATE INDEX strand_p1_value ON strand_p1_probe(value)")
            with pytest.raises(WriteRefused):
                outer.executemany("INSERT INTO meta_p1_probe VALUES (?)", [("Not declared",)])
            with pytest.raises(WriteRefused):
                outer.execute("CREATE INDEX msg_p1_foreign ON meta_p1_probe(value)")
            with store.write("msg") as child:
                with pytest.raises(WriteRefused):
                    child.executemany("INSERT INTO strand_p1_probe VALUES (?)", [("Not in this scope",)])
                with pytest.raises(WriteRefused):
                    child.execute("CREATE INDEX msg_p1_cross_scope ON strand_p1_probe(value)")
                with pytest.raises(WriteRefused):
                    child.execute("CREATE TABLE strand_p1_foreign(value TEXT)")
        assert store.read("SELECT COUNT(*) FROM msg_p1_probe")[0][0] == 2
        assert store.read("SELECT COUNT(*) FROM strand_p1_probe")[0][0] == 2
        assert store.read("SELECT COUNT(*) FROM meta_p1_probe")[0][0] == 0


def test_module_declarations_reject_contract_invalid_values_without_opening_a_transaction(tmp_path):
    with Store.open(tmp_path / "invalid-declarations" / FILE_NAME) as store:
        assert "msg" in store_module.MODULES, "P1 must register the mailbox module"
        for declaration in (b"msg", (), [], set(), frozenset(), ("msg", ""), ("msg", "unknown"),
                            ("msg", 7), ["msg", None]):
            with pytest.raises(StoreError):
                with store.write(declaration):
                    pass
            assert not store.db.in_transaction
        # Legacy single-string declarations and their module field remain unchanged.
        for module in MODULE_UNION:
            with store.write(module) as tx:
                assert tx.module == module and tx.modules == frozenset((module,))
                assert tx.prefixes == (f"{module}_",)


def test_declared_module_events_choose_the_authorized_writer_and_commit_with_the_outbox(tmp_path):
    with Store.open(tmp_path / "events" / FILE_NAME) as store:
        assert set(MAIL_KINDS + STRAND_KINDS) <= set(store_module.EVENT_KINDS)
        with store.write(("strand", "msg")) as tx:
            for index, kind in enumerate(MAIL_KINDS + STRAND_KINDS):
                writer = "strand" if kind == "strand.recorded" else "msg"
                implicit = tx.event(kind, at=200.0 + index, subject=f"implicit:{kind}", description="Kept as one row")
                explicit = tx.event(kind, at=300.0 + index, subject=f"explicit:{kind}", module=writer)
                assert implicit != explicit
                for wrong in ("seats", "engine", "strand" if writer == "msg" else "msg"):
                    with pytest.raises(WriteRefused):
                        tx.event(kind, module=wrong)
            with pytest.raises(WriteRefused):
                tx.event("seat.started")
            with pytest.raises(StoreError):
                tx.event("mail.not_a_declared_kind")
            with store.write("msg") as inner:
                with pytest.raises(WriteRefused):
                    inner.event("strand.recorded")
                inner.event("mail.sent", at=400.0, subject="nested")
        events = _rows(store, "engine_events")
        assert len(events) == 2 * len(MAIL_KINDS + STRAND_KINDS) + 1
        for event in events:
            assert event["module"] == ("strand" if event["kind"] == "strand.recorded" else "msg")
            assert "module" not in json.loads(event["body"]), "The writer is a typed column, not a body field"
        with store.write("meta") as legacy:
            legacy.event("seat.started", at=500.0)
        assert store.read("SELECT module FROM engine_events WHERE kind='seat.started'")[0][0] == "meta"


def test_event_writer_ambiguity_requires_an_explicit_allowed_module(tmp_path, monkeypatch):
    """Exercise section 6.1's intersection rule without adding any production event kind."""
    with Store.open(tmp_path / "ambiguous-writer" / FILE_NAME) as store:
        assert "mail.sent" in store_module.EVENT_KINDS
        monkeypatch.setitem(store_module.WRITERS, "mail.sent", ("msg", "strand"))
        with store.write(("strand", "msg")) as tx:
            with pytest.raises(WriteRefused):
                tx.event("mail.sent")
            tx.event("mail.sent", module="msg")
            tx.event("mail.sent", module="strand")
            with pytest.raises(WriteRefused):
                tx.event("mail.sent", module="seats")
            with store.write("msg") as child:
                child.event("mail.sent")
                with pytest.raises(WriteRefused):
                    child.event("mail.sent", module="strand")
        assert [row["module"] for row in _rows(store, "engine_events")] == ["msg", "strand", "msg"]


def test_engine_restore_receipt_schema_appends_step_five_and_migrates_additively(tmp_path):
    path = tmp_path / "schema" / FILE_NAME
    with Store.open(path) as store:
        assert store_module.ENGINE_SCHEMA[:4] == D1_ENGINE_SCHEMA
        # W2-A pinned Step 5 here; W4-E's Step 6 and W6-Engine-Typed's Steps 7-8 are appended after it, never edited.
        assert len(store_module.ENGINE_SCHEMA) >= 5
        _require_receipt_table(store)
        info = {row["name"]: dict(row) for row in store.read("PRAGMA table_info(engine_restore_receipts)")}
        assert set(info) == {
            "receipt_id", "marker_class", "status", "quarantined_path", "held_messages",
            "held_presentations", "recorded_at", "details_json",
        }
        assert info["receipt_id"]["pk"] == 1 and info["receipt_id"]["type"] == "TEXT"
        assert info["recorded_at"]["type"] == "REAL" and info["recorded_at"]["notnull"] == 1
        for name in ("marker_class", "status", "held_messages", "held_presentations", "details_json"):
            assert info[name]["notnull"] == 1
        assert info["held_messages"]["dflt_value"] == "0"
        assert info["held_presentations"]["dflt_value"] == "0"
        assert json.loads(info["details_json"]["dflt_value"].strip("'")) == {}
        with store.write("engine") as tx:
            tx.execute(
                "INSERT INTO engine_restore_receipts(receipt_id, marker_class, status, recorded_at) "
                "VALUES ('fixture:receipt', 'valid', 'held', 1796850000.0)"
            )
        row = store.read("SELECT * FROM engine_restore_receipts")[0]
        assert (row["held_messages"], row["held_presentations"], row["details_json"], row["quarantined_path"]) == (
            0, 0, "{}", None,
        )
        for column, value in (("marker_class", "other"), ("status", "other"), ("details_json", "not JSON")):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("engine") as tx:
                    tx.execute(f"UPDATE engine_restore_receipts SET {column}=?", (value,))
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("engine") as tx:
                tx.execute(
                    "INSERT INTO engine_restore_receipts(receipt_id, marker_class, status, recorded_at) "
                    "VALUES ('fixture:receipt', 'valid', 'held', 1796850001.0)"
                )
        with store.once("fixture:old-intent") as act:
            act.intend({"detail": "An existing D-1 intent must survive migration"},
                       owner_module="msg", intent_kind="send", target_key="fixture:old-intent")
        store.schema("desk.p1_existing", ["CREATE TABLE desk_p1_existing(value TEXT)"])
        with store.write("desk") as tx:
            tx.execute("INSERT INTO desk_p1_existing VALUES ('Retain this Desk row')")
        # Build an exact old-schema fixture through the Store's own metadata setup
        # path. This changes only a disposable DB, never the implementation.
        with store._own():
            store._run("DROP TABLE engine_restore_receipts")
            # An old file's engine_once predates W6's Steps 7-8 (the typed columns and their trigger), so the fixture
            # rebuilds it in its shipped Step-1 shape and keeps the row: the reopened store then appends Steps 5-8
            # exactly as it does on a real old file, instead of re-adding columns that are already there.
            store._run("ALTER TABLE engine_once RENAME TO engine_once_pre_w6")
            store._run("CREATE TABLE engine_once(key TEXT PRIMARY KEY, intent TEXT NOT NULL, intent_at REAL NOT NULL, "
                       "outcome TEXT, outcome_at REAL, evidence TEXT)")
            store._run("INSERT INTO engine_once SELECT key, intent, intent_at, outcome, outcome_at, evidence "
                       "FROM engine_once_pre_w6")
            store._run("DROP TABLE engine_once_pre_w6")       # it still owns the old index names
            store._run("CREATE INDEX engine_once_pending ON engine_once(intent_at) WHERE outcome IS NULL")
            store._run("CREATE INDEX engine_once_outcome_at ON engine_once(outcome_at)")
            store._run("UPDATE engine_schema SET version=4 WHERE name='engine'")
    with Store.open(path) as upgraded:
        _require_receipt_table(upgraded)
        assert upgraded.read("SELECT version FROM engine_schema WHERE name='engine'")[0][0] == \
            len(store_module.ENGINE_SCHEMA)
        assert upgraded.read("SELECT value FROM desk_p1_existing")[0][0] == "Retain this Desk row"
        assert [pending.key for pending in upgraded.intents_pending()] == ["fixture:old-intent"]
        assert _rows(upgraded, "engine_restore_receipts", "receipt_id") == []
    with Store.open(path) as again:
        assert again.read("SELECT version FROM engine_schema WHERE name='engine'")[0][0] == \
            len(store_module.ENGINE_SCHEMA)
        assert again.read("PRAGMA quick_check")[0][0] == "ok"


@pytest.mark.exclusive
@pytest.mark.parametrize("phase", ["absent", None, "linking", "linked"],
                         ids=["legacy absent phase", "null phase", "linking phase", "linked phase"])
def test_restore_marker_valid_hold_and_sigkill_step1_step2_idempotency(tmp_path, monkeypatch, phase):
    """The exact named section 9.1 test, including unknown keys and a real post-commit SIGKILL."""
    path = tmp_path / "valid-restore" / FILE_NAME
    with Store.open(path) as operator:
        _require_receipt_table(operator)
        before_messages, before_attempts = _install_mail_fixture(operator)
        with _marker(path, "valid", phase=phase) as marker:
            identity_before = marker.fingerprint()
            receipt_id, quarantine = marker.identity()
            _kill_before_step2(path, receipt_id)
            assert marker.fingerprint() == identity_before
            _assert_holds(operator, before_messages, before_attempts, "restore")
            _assert_receipt_and_order(operator, marker, receipt_id, quarantine)
            with Store.reader(path) as reader:
                assert reader.restore_marker_state() == "restore_pending"
            with operator.write("msg") as tx:
                tx.execute(
                    "UPDATE msg_messages SET state='pending', why=NULL, version=version+1 WHERE key='fixture:pending'"
                )
            released = _rows(operator, "msg_messages")
            attempts_after_step1 = _rows(operator, "msg_attempts")
            audit_after_step1 = _rows(operator, "msg_p1_audit", "n")
            receipt_after_step1 = _rows(operator, "engine_restore_receipts", "receipt_id")
            _finish_step2(path, marker, receipt_id, quarantine, monkeypatch)
            assert _rows(operator, "msg_messages") == released
            assert _rows(operator, "msg_attempts") == attempts_after_step1
            assert _rows(operator, "msg_p1_audit", "n") == audit_after_step1
            assert _rows(operator, "engine_restore_receipts", "receipt_id") == receipt_after_step1
            consumed = json.loads(marker.path.read_text(encoding="utf-8"))
            assert {key: value for key, value in consumed.items() if key != "consumed_at"} == {
                key: value for key, value in marker.payload.items() if key != "consumed_at"
            }
            timestamp = datetime.fromisoformat(consumed["consumed_at"].replace("Z", "+00:00"))
            assert timestamp.utcoffset() == timedelta(0)
            assert stat.S_IMODE(marker.path.stat().st_mode) == 0o600
            with Store.open(path):
                pass
            assert _rows(operator, "msg_messages") == released
            assert _rows(operator, "msg_p1_audit", "n") == audit_after_step1


@pytest.mark.exclusive
@pytest.mark.parametrize("case", ["utf8", "json", "unreadable", "directory", "symlink"],
                         ids=["malformed UTF-8", "malformed JSON", "chmod 000", "non-regular directory", "symlink"])
def test_restore_marker_malformed_and_unreadable_deterministic_quarantine(tmp_path, monkeypatch, case):
    path = tmp_path / "corrupt-restore" / FILE_NAME
    with Store.open(path) as operator:
        _require_receipt_table(operator)
        before_messages, before_attempts = _install_mail_fixture(operator)
        with _marker(path, case) as marker:
            identity_before = marker.fingerprint()
            target_before = marker.target.read_bytes() if marker.target else None
            receipt_id, quarantine = marker.identity()
            _kill_before_step2(path, receipt_id)
            assert marker.fingerprint() == identity_before
            _assert_holds(operator, before_messages, before_attempts, "restore_marker_corrupt")
            _assert_receipt_and_order(operator, marker, receipt_id, quarantine)
            with Store.reader(path) as reader:
                assert reader.restore_marker_state() == "restore_marker_corrupt"
            with operator.write("msg") as tx:
                tx.execute(
                    "UPDATE msg_messages SET state='pending', why=NULL, version=version+1 WHERE key='fixture:pending'"
                )
            released = _rows(operator, "msg_messages")
            attempts_after_step1 = _rows(operator, "msg_attempts")
            audit_after_step1 = _rows(operator, "msg_p1_audit", "n")
            receipt_after_step1 = _rows(operator, "engine_restore_receipts", "receipt_id")
            _finish_step2(path, marker, receipt_id, quarantine, monkeypatch)
            assert not os.path.lexists(marker.path)
            assert marker.fingerprint(quarantine) == identity_before
            if marker.target:
                assert marker.target.read_bytes() == target_before
            assert _rows(operator, "msg_messages") == released
            assert _rows(operator, "msg_attempts") == attempts_after_step1
            assert _rows(operator, "msg_p1_audit", "n") == audit_after_step1
            assert _rows(operator, "engine_restore_receipts", "receipt_id") == receipt_after_step1
            with Store.open(path) as live:
                assert live.read("SELECT 1")[0][0] == 1, "A corrupt marker never refuses whole-engine boot"
                assert live.restore_marker_state() is None
            assert _rows(operator, "msg_messages") == released
            assert _rows(operator, "msg_p1_audit", "n") == audit_after_step1


READER_CASES = [
    ("valid", "absent", "restore_pending"),
    ("valid", None, "restore_pending"),
    ("valid", "linking", "restore_pending"),
    ("valid", "linked", "restore_pending"),
    ("valid_consumed", "linking", None),
    ("valid_consumed_text", "linked", None),
    ("utf8", "linking", "restore_marker_corrupt"),
    ("json", "linking", "restore_marker_corrupt"),
    ("not_object", "linking", "restore_marker_corrupt"),
    ("missing_group", "linking", "restore_marker_corrupt"),
    *[(f"bad:{field}", "linking", "restore_marker_corrupt") for field in (
        "schema_version", "group", "snapshot", "restored_at", "engine_db", "phase", "consumed_at",
    )],
    *[(f"bad_type:{field}", "linking", "restore_marker_corrupt") for field in (
        "group", "snapshot", "restored_at", "engine_db", "phase", "consumed_at",
    )],
    ("unreadable", "linking", "restore_marker_corrupt"),
    ("directory", "linking", "restore_marker_corrupt"),
    ("symlink", "linking", "restore_marker_corrupt"),
]


@pytest.mark.parametrize("case,phase,expected", READER_CASES,
                         ids=[f"{case} / {phase}" for case, phase, _ in READER_CASES])
def test_store_reader_never_mutates_and_reports_fail_closed_marker(tmp_path, case, phase, expected):
    path = tmp_path / "reader" / FILE_NAME
    with Store.open(path) as existing:
        before_rows = _rows(existing, "engine_schema", "name")
        with _marker(path, case, phase=phase) as marker:
            before_marker = marker.fingerprint()
            before_files = sorted(item.name for item in path.parent.glob("restore-marker.json*"))
            before_db = hashlib.sha256(path.read_bytes()).hexdigest()
            before_version = existing.read("PRAGMA data_version")[0][0]
            with Store.reader(path) as reader:
                assert reader.restore_marker_state() == expected
                assert reader.restore_marker_state() == expected
                assert reader.db.total_changes == 0
                with pytest.raises(WriteRefused):
                    reader.read("UPDATE engine_schema SET version=version+1")
            assert existing.read("PRAGMA data_version")[0][0] == before_version
            assert _rows(existing, "engine_schema", "name") == before_rows
            assert hashlib.sha256(path.read_bytes()).hexdigest() == before_db
            assert marker.fingerprint() == before_marker
            assert sorted(item.name for item in path.parent.glob("restore-marker.json*")) == before_files


def test_reader_with_absent_marker_and_memory_open_never_consume_a_disk_marker(tmp_path, monkeypatch):
    path = tmp_path / "reader-absence" / FILE_NAME
    monkeypatch.setenv("OC_ENGINE_DIR", str(path.parent))
    with Store.open(path) as existing:
        with Store.reader(path) as reader:
            assert reader.restore_marker_state() is None
        with _marker(path, "valid") as marker:
            before = marker.fingerprint()
            with Store.memory() as memory:
                _require_receipt_table(memory)
                assert memory.path is None
            assert marker.fingerprint() == before
            assert existing.read("SELECT COUNT(*) FROM engine_restore_receipts")[0][0] == 0


def test_reader_reports_pending_restore_without_migrating_an_old_engine_schema(tmp_path):
    path = tmp_path / "old-reader" / FILE_NAME
    with Store.open(path) as operator:
        _require_receipt_table(operator)
        with operator._own():
            operator._run("DROP TABLE engine_restore_receipts")
            operator._run("UPDATE engine_schema SET version=4 WHERE name='engine'")
        with _marker(path, "valid") as marker:
            before_marker = marker.fingerprint()
            before_version = operator.read("PRAGMA data_version")[0][0]
            with Store.reader(path) as reader:
                assert reader.restore_marker_state() == "restore_pending"
                assert reader.read("SELECT version FROM engine_schema WHERE name='engine'")[0][0] == 4
                assert not reader.read("SELECT name FROM sqlite_master WHERE name='engine_restore_receipts'")
                assert reader.db.total_changes == 0
            assert operator.read("PRAGMA data_version")[0][0] == before_version
            assert marker.fingerprint() == before_marker


@pytest.mark.parametrize("case", ["valid", "utf8", "unreadable"])
def test_restore_marker_boots_without_unbuilt_mail_packages_or_tables(tmp_path, monkeypatch, case):
    """A P1-only store records zero held rows and finishes recovery without importing P3."""
    path = tmp_path / "no-mail-tables" / FILE_NAME
    with Store.open(path) as existing:
        assert not existing.read("SELECT name FROM sqlite_master WHERE name='msg_messages'")
        with _marker(path, case) as marker:
            receipt_id, quarantine = marker.identity()
            _finish_step2(path, marker, receipt_id, quarantine, monkeypatch)
            _assert_receipt_and_order(existing, marker, receipt_id, quarantine, has_mail=False)
            assert not existing.read("SELECT name FROM sqlite_master WHERE name='msg_messages'")
            if marker.marker_class == "valid":
                assert json.loads(marker.path.read_text())["consumed_at"]
            else:
                assert not os.path.lexists(marker.path) and os.path.lexists(quarantine)


@pytest.mark.parametrize("case", ["valid_consumed", "valid_consumed_text"])
def test_already_consumed_marker_is_a_complete_no_op(tmp_path, case):
    path = tmp_path / "consumed-marker" / FILE_NAME
    with Store.open(path) as operator:
        _require_receipt_table(operator)
        before_messages, before_attempts = _install_mail_fixture(operator)
        with _marker(path, case) as marker:
            before_marker = marker.fingerprint()
            before_version = operator.read("PRAGMA data_version")[0][0]
            with Store.open(path) as opened:
                assert opened.restore_marker_state() is None
            assert marker.fingerprint() == before_marker
            assert operator.read("PRAGMA data_version")[0][0] == before_version
            assert _rows(operator, "msg_messages") == before_messages
            assert _rows(operator, "msg_attempts") == before_attempts
            assert _rows(operator, "msg_p1_audit", "n") == []
            assert _rows(operator, "engine_restore_receipts", "receipt_id") == []


@pytest.mark.parametrize("case", ["valid", "utf8", "unreadable"])
def test_restore_receipt_failure_rolls_back_the_entire_hold_and_alert_transaction(tmp_path, case):
    """A real SQLite abort before receipt insertion cannot leave holds or a consumed marker behind."""
    path = tmp_path / "receipt-rollback" / FILE_NAME
    with Store.open(path) as operator:
        _require_receipt_table(operator)
        before_messages, before_attempts = _install_mail_fixture(operator)
        operator.schema("engine.p1_abort", [
            """
            CREATE TRIGGER engine_p1_abort_receipt BEFORE INSERT ON engine_restore_receipts
            BEGIN SELECT RAISE(ABORT, 'A deliberate fixture receipt failure'); END
            """,
        ])
        with _marker(path, case) as marker:
            before_marker = marker.fingerprint()
            with pytest.raises(sqlite3.IntegrityError, match="A deliberate fixture receipt failure"):
                Store.open(path)
            assert marker.fingerprint() == before_marker
            assert _rows(operator, "msg_messages") == before_messages
            assert _rows(operator, "msg_attempts") == before_attempts
            assert _rows(operator, "msg_p1_audit", "n") == []
            assert _rows(operator, "engine_restore_receipts", "receipt_id") == []
            assert not list(path.parent.glob("restore-marker.json.corrupt-*"))
