"""Armed-wait retention beside fork retention: explicit claims, one sender, no enrollment."""
from copy import deepcopy
from pathlib import Path

import pytest

import oc_backend
import oc_base_warm as warm
import oc_claude
from test_oc_base_warm import BASE, FORK, USAGE, record, sender

B = BASE
NEW = "cc-00000000-0000-4000-8000-000000000003"
ONLY = "cc-00000000-0000-4000-8000-000000000004"


class Native:
    """One controlled native boundary: state and receipt calls for whichever base is asked."""

    def __init__(self):
        self.socket_path = Path("/fixture/wait-host.sock")
        self.health = {"send_only_if_idle": 1}
        self.records = {}
        self.receipt = None
        self.calls = []

    def call(self, method, **kwargs):
        self.calls.append((method, kwargs))
        if method == "state":
            return deepcopy(self.records[kwargs["execution_id"]])
        if method == "receipt":
            return self.receipt
        raise AssertionError(method)


def wait_retained(tmp_path, host, eid, wait_id="w1", now=100,
                  program="[ap:WAITP]", owner="conductor:[ap:WAITP]"):
    return warm.retain_wait(eid, root=tmp_path, host=host, wait_id=wait_id,
                            program=program, owner=owner, now=now)


def check(tmp_path, host, eid, now, stopped=lambda _: None):
    return warm.tick_one(eid, root=tmp_path, host=host, now=now, stopped=stopped, out=lambda _: None)


def sends(sender, eid):
    return [entry for entry in sender[0] if entry[0] == eid]


def settle(host, eid, at):
    host.receipt = {"completed": True}
    host.records[eid]["last_completed_model_call"] = {"measured_at": at, "usage": dict(USAGE)}


def test_wait_and_fork_retention_are_independent(tmp_path, sender):
    host = Native()
    host.records[B] = record()
    host.records[ONLY] = record(execution_id=ONLY)

    # Fork retention first; two wait claims join the same sender.
    warm.arm(B, root=tmp_path, host=host, now=100, program="[ap:FORKP]", owner="fork owner")
    wait_retained(tmp_path, host, B, wait_id="w1")
    wait_retained(tmp_path, host, B, wait_id="w2")
    before = warm._read(tmp_path / (warm._key(B) + ".json"))
    repeated = wait_retained(tmp_path, host, B, wait_id="w1")  # A repeated retain is idempotent.
    row = warm._read(tmp_path / (warm._key(B) + ".json"))
    assert set(row["waits"]) == {"w1", "w2"} and repeated == row == before
    assert row["waits"]["w1"]["armed_at"] == 100 and row["waits"]["w1"]["program"] == "[ap:WAITP]"
    assert row["waits"]["w1"]["owner"] == "conductor:[ap:WAITP]"

    # Real fork use renews only its fork-use horizon; the claims are untouched.
    renewed = warm.arm(B, root=tmp_path, host=host, now=500, automatic=True, fork=FORK)
    assert renewed["expires_at"] == 500 + warm.MAX_AGE and set(renewed["waits"]) == {"w1", "w2"}

    # Overlapping claims: one ping on the base's own clock, and pings never renew the horizon.
    check(tmp_path, host, B, 3100)
    assert len(sends(sender, B)) == 1
    settle(host, B, 3101)
    after = check(tmp_path, host, B, 3200)
    assert "pending" not in after and after["last_ping"]["usage"] == USAGE
    assert after["expires_at"] == 500 + warm.MAX_AGE

    # Releasing one of several watches leaves the others and the base eligible.
    warm.release_wait(B, root=tmp_path, wait_id="w1", now=3300)
    check(tmp_path, host, B, 6101)
    assert len(sends(sender, B)) == 2

    # Releasing the last wait must not shut off the independently fork-retained base.
    last = warm.release_wait(B, root=tmp_path, wait_id="w2", now=6200)
    assert last["active"] and last["expires_at"] == 500 + warm.MAX_AGE
    settle(host, B, 6101)
    check(tmp_path, host, B, 9101)
    assert len(sends(sender, B)) == 3

    # Without claims the original fork-use lifecycle stops it again.
    stopped = check(tmp_path, host, B, 500 + warm.MAX_AGE + 1)
    assert not stopped["active"] and stopped["reason"] == "maximum age reached"

    # A live claim keeps a base eligible past an exhausted fork-use horizon ...
    warm.arm(ONLY, root=tmp_path, host=host, now=100, max_age=600)
    wait_retained(tmp_path, host, ONLY, wait_id="w1", now=150)
    kept = check(tmp_path, host, ONLY, 3100)
    assert kept["active"] and len(sends(sender, ONLY)) == 1
    # ... and once the claim is gone, that lifecycle stops it.
    warm.release_wait(ONLY, root=tmp_path, wait_id="w1", now=3200)
    gone = check(tmp_path, host, ONLY, 3300)
    assert not gone["active"] and gone["reason"] == "maximum age reached"

    # A wait-only record has no invented eight-hour expiry.
    host.records[NEW] = record(execution_id=NEW)
    wait_retained(tmp_path, host, NEW, wait_id="w9", now=100)
    only = warm._read(tmp_path / (warm._key(NEW) + ".json"))
    assert "expires_at" not in only and "max_age" not in only and only["active"]
    check(tmp_path, host, NEW, 100 + warm.MAX_AGE + 100)
    assert len(sends(sender, NEW)) == 1


def test_base_clock_not_sibling_reads(tmp_path, sender):
    host = Native()
    host.records[B] = record()
    sibling = record(execution_id=FORK)  # A recent sibling cache read on the same route.
    sibling["last_completed_model_call"]["measured_at"] = 3000
    sibling["last_completed_model_call"]["usage"]["cache_read_input_tokens"] = 310_000
    host.records[FORK] = sibling
    wait_retained(tmp_path, host, B, wait_id="w1", now=100)

    # Due on the base's own clock: the sibling's read never postpones it.
    row = check(tmp_path, host, B, 3100)
    assert len(sends(sender, B)) == 1 and row["cache_at"] == 100
    assert all(kwargs["execution_id"] == B for _, kwargs in host.calls)

    # An actual base call defers the next ping; one fixed idle-only Send, usage retained.
    settle(host, B, 3101)
    settled = check(tmp_path, host, B, 3161)
    assert "pending" not in settled and settled["last_ping"]["usage"] == USAGE
    assert settled["reason"] == "cache read is recent" and len(sends(sender, B)) == 1
    check(tmp_path, host, B, 6100)
    assert len(sends(sender, B)) == 1
    check(tmp_path, host, B, 6101)
    assert len(sends(sender, B)) == 2
    assert sends(sender, B)[1][2]["message_uuid"] != sends(sender, B)[0][2]["message_uuid"]


def test_release_handoff_program_stop_and_unknown_ping(tmp_path, sender, monkeypatch):
    host = Native()
    host.records[B] = record()
    host.records[NEW] = record(execution_id=NEW)
    wait_retained(tmp_path, host, B, wait_id="w1", now=100)

    # An explicit owner release is sticky: a later claim is recorded but never re-enters.
    warm.release(B, root=tmp_path, now=200)
    claimed = wait_retained(tmp_path, host, B, wait_id="w2", now=300)
    assert not claimed["active"] and claimed["reason"] == "released by owner"
    assert set(claimed["waits"]) == {"w1", "w2"}
    assert not check(tmp_path, host, B, 3100)["active"] and not sends(sender, B)

    # A proven hand-over: the old base loses the claims, the successor's live tenure gets them.
    warm.release_wait(B, root=tmp_path, wait_id="w1", now=400)
    warm.release_wait(B, root=tmp_path, wait_id="w2", now=402)
    old = warm._read(tmp_path / (warm._key(B) + ".json"))
    again = warm.release_wait(B, root=tmp_path, wait_id="w1", now=403)  # Idempotent release.
    assert not old.get("waits") and not old["active"] and again == old
    wait_retained(tmp_path, host, NEW, wait_id="w1", now=450)
    successor = check(tmp_path, host, NEW, 3100)
    assert successor["active"] and len(sends(sender, NEW)) == 1
    assert not sends(sender, B)  # The old id is never pinged.

    # An unknown Send outcome is queried by the same UUID, never resent, and blocks nothing.
    settle(host, NEW, 3101)
    settled = check(tmp_path, host, NEW, 3161)
    assert "pending" not in settled
    attempts = []

    def lost(*a, **kwargs):
        attempts.append(kwargs["message_uuid"])
        raise oc_backend.SeatError("reply lost", lost=True)

    monkeypatch.setattr(oc_claude, "deliver", lost)
    lost_row = check(tmp_path, host, NEW, 6101)
    assert len(attempts) == 1 and lost_row["active"]
    assert lost_row["pending"]["message_uuid"] == attempts[0]
    host.receipt = None
    unknown = check(tmp_path, host, NEW, 6200)
    assert unknown["active"] and unknown["pending"]["message_uuid"] == attempts[0]
    assert len(attempts) == 1 and host.calls[-1][0] == "receipt"
    assert host.calls[-1][1]["message_uuid"] == attempts[0]

    # A terminal program stops a wait-retained base without another send.
    terminal = check(tmp_path, host, NEW, 6300, stopped=lambda _: "program is done")
    assert not terminal["active"] and terminal["reason"] == "program is done"
    assert len(attempts) == 1 and len(sends(sender, NEW)) == 1


def test_no_new_timer_sender_or_opencode_enrollment(tmp_path, monkeypatch, sender):
    host = Native()
    # An OpenCode owner is reported not applicable, with no warmth claim on disk.
    opencode = "ses_dcc914f03ffeNIPGtJp1YE6AvE"
    report = wait_retained(tmp_path, host, opencode, wait_id="w1")
    assert report == {"base": opencode, "wait_id": "w1",
                      "maintenance": "not applicable: native Claude sender"}
    assert warm.release_wait(opencode, root=tmp_path, wait_id="w1") == report
    assert list(tmp_path.glob("*.json")) == []

    # No scan enrolls old sessions: the start hook ignores ordinary starts and OpenCode ids.
    monkeypatch.setenv("OC_BASE_WARM_DIR", str(tmp_path))
    warm._write(tmp_path / "config.json", {"enabled": True, "socket": str(host.socket_path)})
    warm.register_start(host, B, labels={"kind": "seat"}, program="[ap:WAITP]", owner="x")
    warm.register_start(host, opencode, labels={"pre_pass": True}, program="[ap:WAITP]", owner="x")
    assert list(tmp_path.glob("*.json")) == [tmp_path / "config.json"]

    # The existing installer and sender remain the only ones; no new CLI verb exists.
    commands = []
    units = tmp_path / "units"
    warm.install(root=tmp_path / "state", socket_path=host.socket_path, unit_dir=units,
                 run=lambda argv, **kw: commands.append(argv))
    service = (units / "oc-base-warm.service").read_text()
    assert "base_warm --root" in service and service.count("ExecStart") == 1
    assert "OnUnitActiveSec=60" in (units / "oc-base-warm.timer").read_text()
    assert commands[-1] == ["systemctl", "--user", "enable", "--now", "oc-base-warm.timer"]
    with pytest.raises(SystemExit) as refused:
        warm.main(["--root", str(tmp_path / "state"), "retain_wait", B])
    assert refused.value.code == 2

    # No process is started or resumed by a due check: state and receipt are the only host calls.
    host.records[B] = record()
    wait_retained(tmp_path, host, B, wait_id="w1", now=100)
    check(tmp_path, host, B, 3100)
    assert {method for method, _ in host.calls} <= {"state", "receipt"}
    assert warm.PROMPT == (
        "This is a cache maintenance request for this fork base, not a worker return or a new job. "
        "Do not continue any previous task, read or write any record, use tools, start work or change a wait. "
        "Reply with exactly: OK")
    assert warm.INTERVAL == 50 * 60 and warm.MAX_AGE == 8 * 60 * 60
    # The ordinary fork horizon is unchanged, and wait-only retention invents none.
    row = warm._read(tmp_path / (warm._key(B) + ".json"))
    assert "expires_at" not in row
    host.records[FORK] = record(execution_id=FORK)
    warm.arm(FORK, root=tmp_path, host=host, now=100)
    assert warm._read(tmp_path / (warm._key(FORK) + ".json"))["expires_at"] == 100 + warm.MAX_AGE


def test_released_by_owner_flag_survives_reworded_reason_and_clears_on_explicit_arm(tmp_path):
    host = Native()
    warm.arm(B, host=host, root=tmp_path, now=100)
    released = warm.release(B, root=tmp_path, now=200)
    assert released["released_by_owner"] is True
    # Rewording reason prose does not undo sticky release.
    path = tmp_path / (warm._key(B) + ".json")
    data = warm._read(path)
    data["reason"] = "custom owner release wording"
    warm._write(path, data)
    auto = warm.arm(B, host=host, root=tmp_path, now=250, automatic=True)
    assert auto["active"] is False and auto["released_by_owner"] is True
    claimed = wait_retained(tmp_path, host, B, wait_id="w9", now=260)
    assert claimed["active"] is False and claimed["released_by_owner"] is True
    # Explicit arm re-enters and clears the typed flag.
    rearmed = warm.arm(B, host=host, root=tmp_path, now=300, automatic=False)
    assert rearmed["active"] is True and rearmed["released_by_owner"] is False
