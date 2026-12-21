"""Unit 2 checkpoint 2c-hooks tests for X19 + CH-CUT (SW-1 one-hour seat cutoff) and seat_cutoff_seconds().

Private temporary / in-memory SQLite stores only.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import types
from typing import Any

import pytest

import seat_roles
from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.purge import schema as purge_schema
from engine.state import StateRefused, schema as state_schema, sessions
from engine.store import Store


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _reg_mod(monkeypatch: pytest.MonkeyPatch, name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)


def _setup_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str) -> None:
    ns_link = tmp_path / f"ns_{unit}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit}"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)


def _write_ownership(tmp_path: Path, *, fillers_toml: str, actors_toml: str, name: str = "own.toml") -> Path:
    path = tmp_path / name
    if fillers_toml.lstrip().startswith("[["):
        text = "message_key_families = []\n\n" + fillers_toml + "\n" + actors_toml
    else:
        text = fillers_toml + "\nmessage_key_families = []\n\n" + actors_toml
    path.write_text(text, encoding="utf-8")
    return path


_SEAT_ROLES_HEADER = (
    "schema_version = 1\n\n"
    "[roles]\n"
    'all = ["manager", "conductor", "worker", "helper", "base", "standing"]\n'
    'launchable_by_script = ["conductor", "worker", "helper", "base"]\n'
    'concurrency_capped = ["worker", "helper", "base"]\n'
    'manager_only = ["manager"]\n'
    'manager_conversations = ["manager"]\n\n'
    "[fork_exclusions]\n"
    'excluded_from_cap_fork_sources = ["conductor"]\n\n'
)


def _write_seat_roles(tmp_path: Path, body: str, name: str = "seat_roles.toml") -> Path:
    p = tmp_path / name
    p.write_text(_SEAT_ROLES_HEADER + body, encoding="utf-8")
    return p


def test_seat_cutoff_seconds_validation(tmp_path: Path) -> None:
    """seat_cutoff_seconds() reads [seat_cutoff].cutoff_s >= 3600 fail-closed with zero code default."""
    # Tracked production config/seat_roles.toml has cutoff_s = 3600.
    assert seat_roles.seat_cutoff_seconds() == 3600

    valid = _write_seat_roles(tmp_path, "[seat_cutoff]\ncutoff_s = 7200\n", name="valid.toml")
    assert seat_roles.seat_cutoff_seconds(path=valid) == 7200

    for label, content in (
        ("missing_section", ""),
        ("missing_key", "[seat_cutoff]\n"),
        ("below_3600", "[seat_cutoff]\ncutoff_s = 3599\n"),
        ("zero", "[seat_cutoff]\ncutoff_s = 0\n"),
        ("bool_true", "[seat_cutoff]\ncutoff_s = true\n"),
        ("string", '[seat_cutoff]\ncutoff_s = "3600"\n'),
        ("float", "[seat_cutoff]\ncutoff_s = 3600.0\n"),
    ):
        bad = _write_seat_roles(tmp_path, content, name=f"bad_{label}.toml")
        with pytest.raises(seat_roles.InvalidSeatRolesConfig):
            seat_roles.seat_cutoff_seconds(path=bad)


def test_request_close_seat_cutoff_cohort_a_x19_and_refusals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[ap:40QKKD] rev 5 §1.1 B/§2.1/§3.1/§3.3 A/§4.1/§5.5: CH-CUT evaluator moved to sessions.seat_cutoff_due; Cohort A replacement commits via job:oc-lifecycle seating with X22."""
    x19_calls: list[dict[str, Any]] = []
    x22_calls: list[str] = []
    checkin_state: dict[str, float | None] = {"last_checkin_at": None}

    def _x19(tx: Any, *, session_id: str, seat: str, now: float, cutoff_s: int) -> None:
        x19_calls.append({"session_id": session_id, "seat": seat, "now": now, "cutoff_s": cutoff_s})
        lc = checkin_state["last_checkin_at"]
        if lc is not None and (now - lc) < cutoff_s:
            raise StateRefused("cutoff_not_elapsed", f"last_checkin_at within {cutoff_s}s")

    mod_name = "_test_2ch_x19_f5"
    # [ap:40QKKD] rev 5 §1.1 B/§5.5: X6 deleted with request_close; act-stop invokes F5 X22.
    _reg_mod(
        monkeypatch,
        mod_name,
        {"make_f5": lambda ctx: {"X19": _x19, "X22": lambda tx, **kw: x22_calls.append(kw["session"])}},
    )
    # [ap:40QKKD] rev 5 §3.1/§3.3 A: job:oc-lifecycle owns seat_cutoff_replace (replacing deleted job:oc-seat-cutoff).
    actors_full = (
        '[[non_session_actors]]\n'
        'id = "job:oc-lifecycle"\n'
        'kind = "job"\n'
        'unit = "oc-lifecycle.service"\n'
        'acts = ["own_failure", "lifecycle_stop", "seat_cutoff_replace"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-engine-daily"\n'
        'kind = "job"\n'
        'unit = "oc-engine-daily.service"\n'
        'acts = ["own_failure", "close"]\n'
    )
    cfg_no_f5 = _write_ownership(tmp_path, fillers_toml="extension_fillers = []\n", actors_toml=actors_full, name="nof5.toml")
    cfg_f5 = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\n'
            'interfaces = ["X19", "X22"]\nstore_modules = []\n\n'
            '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\n'
            'interfaces = ["X14"]\nstore_modules = []\n'
        ),
        actors_toml=actors_full,
        name="withf5.toml",
    )
    cfg_stop_only = _write_ownership(
        tmp_path,
        fillers_toml="extension_fillers = []\n",
        actors_toml=(
            '[[non_session_actors]]\n'
            'id = "job:oc-lifecycle"\n'
            'kind = "job"\n'
            'unit = "oc-lifecycle.service"\n'
            'acts = ["own_failure", "lifecycle_stop"]\n'
        ),
        name="stoponly.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f5)
    _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")

    store = Store.memory()
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.purge is read by sessions.seat and sessions.mark_stopped.
    purge_schema.ensure(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, seat_number, holds_seat, covered_seq, close_on_done, stopped_at, started_at, live_state, binding_sha256) "
                "VALUES ('ses_inbox', 'claude', 'inbox', 1, 'role:inbox', 1, 1, 5, 0, NULL, 100.0, 'running', ?)",
                (_sha256("inb"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, seat_number, holds_seat, covered_seq, close_on_done, started_at, live_state, binding_sha256) "
                "VALUES ('ses_inbox_next', 'claude', 'inbox', 1, NULL, NULL, 0, 0, 0, 5900.0, 'running', ?)",
                (_sha256("inb2"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, seat_number, holds_seat, covered_seq, close_on_done, started_at, live_state, binding_sha256) "
                "VALUES ('ses_primary', 'claude', 'manager', 1, 'role:primary', 1, 1, 0, 0, 100.0, 'running', ?)",
                (_sha256("pri"),),
            )
            # [ap:40QKKD] rev 5 §2.1: retired close_requested_* replaced by live_state='stopped'.
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, started_at, live_state, stop_act_generation, binding_sha256) "
                "VALUES ('ses_stopped', 'claude', 'inbox', 1, 'role:inbox', 0, 0, 0, 100.0, 'stopped', 1, ?)",
                (_sha256("stp"),),
            )

            # [ap:40QKKD] rev 5 §3.1/§3.3: unconfigured [seat_cutoff] in seat_roles.toml fails closed.
            bad_roles = _write_seat_roles(tmp_path, "", name="nocut.toml")
            with monkeypatch.context() as mp:
                mp.setattr(seat_roles, "SEAT_ROLES_PATH", bad_roles)
                with pytest.raises(seat_roles.InvalidSeatRolesConfig, match="seat_cutoff"):
                    sessions.seat_cutoff_due(tx, "ses_inbox", 5000.0)

            # [ap:40QKKD] rev 5 §3.3: absent row refuses no_session_row; stopped or non-cohort target returns False.
            with pytest.raises(StateRefused) as exc:
                sessions.seat_cutoff_due(tx, "ses_missing", 5000.0)
            assert exc.value.code == "no_session_row"
            assert sessions.seat_cutoff_due(tx, "ses_stopped", 5000.0) is False
            assert sessions.seat_cutoff_due(tx, "ses_primary", 5000.0) is False

            # Warm passing does NOT block, and warm passed does not count -> not due (False).
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_at, passed_seq) "
                "VALUES ('warm-p', 'steer', 'job:oc-base-warm', 'role:inbox', 'w', 'now', 'queue', 100.0, 'passing', 1, 'ses_inbox', NULL, NULL)"
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_at, passed_seq) "
                "VALUES ('warm-done', 'steer', 'job:oc-base-warm', 'role:inbox', 'w', 'now', 'queue', 100.0, 'passed', 1, 'ses_inbox', 100.0, 6)"
            )
            assert sessions.seat_cutoff_due(tx, "ses_inbox", 5000.0) is False

            # Clear the warm passing slot (unique partial index allows 1 passing row per session), then insert real passing.
            tx.execute("UPDATE messages SET state = 'returned' WHERE key = 'warm-p'")
            # Non-warm passing in flight -> not due (False).
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to) "
                "VALUES ('real-passing', 'steer', 'ses_primary', 'role:inbox', 'm', 'now', 'steer', 110.0, 'passing', 1, 'ses_inbox')"
            )
            assert sessions.seat_cutoff_due(tx, "ses_inbox", 5000.0) is False

            # Transition to uncovered passed at t=1000.0 (passed_seq=7 > covered_seq=5).
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_at = 1000.0, passed_seq = 7 WHERE key = 'real-passing'"
            )

            # Within 3600s of oldest.passed_at -> False.
            assert sessions.seat_cutoff_due(tx, "ses_inbox", 4599.0) is False

            # Oldest passed_at > 3600s ago, but stopped_at within 3600s -> False.
            tx.execute("UPDATE sessions SET stopped_at = 2000.0 WHERE id = 'ses_inbox'")
            assert sessions.seat_cutoff_due(tx, "ses_inbox", 5500.0) is False

            # Cohort A past cutoff without F5 X19 -> required_piece_missing:F5.
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_no_f5)
            with pytest.raises(StateRefused) as exc:
                sessions.seat_cutoff_due(tx, "ses_inbox", 6000.0)
            assert exc.value.code == "required_piece_missing:F5"
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f5)

            # Both oldest.passed_at (1000) and stopped_at (2000) >= 3600s ago at now=6000, but X19 last_checkin_at within 3600s -> cutoff_not_elapsed.
            checkin_state["last_checkin_at"] = 3000.0
            with pytest.raises(StateRefused) as exc:
                sessions.seat_cutoff_due(tx, "ses_inbox", 6000.0)
            assert exc.value.code == "cutoff_not_elapsed"
            assert x19_calls[-1] == {"session_id": "ses_inbox", "seat": "role:inbox", "now": 6000.0, "cutoff_s": 3600}

            # All three >= 3600s ago -> seat_cutoff_due returns True.
            checkin_state["last_checkin_at"] = 2300.0
            assert sessions.seat_cutoff_due(tx, "ses_inbox", 6000.0) is True

            # [ap:40QKKD] rev 5 §3.1/§3.3 A/§4.3: Cohort A replacement runs via attested_recovery on job:oc-lifecycle.
            first_in = {
                "key": "seat-cutoff-replace:ses_inbox_next",
                "kind": "steer",
                "sender": "job:oc-lifecycle",
                "body": "Replacing stuck inbox holder.",
                "delivery": "steer",
            }
            # 'close'-only job unit (job:oc-engine-daily) refused no_authority.
            _setup_cgroup(tmp_path, monkeypatch, "oc-engine-daily")
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx,
                    seat="role:inbox",
                    session="ses_inbox_next",
                    expect_holder="ses_inbox",
                    first_input=first_in,
                    attested_recovery=True,
                    handoff_close_outgoing=True,
                    env={},
                    now=6000.0,
                )
            assert exc.value.code == "no_authority"

            # job:oc-lifecycle missing seat_cutoff_replace refused act_not_listed.
            _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_stop_only)
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx,
                    seat="role:inbox",
                    session="ses_inbox_next",
                    expect_holder="ses_inbox",
                    first_input=first_in,
                    attested_recovery=True,
                    handoff_close_outgoing=True,
                    env={},
                    now=6000.0,
                )
            assert exc.value.code == "act_not_listed"

            # Without handoff_close_outgoing=True, seat_cutoff_replace refuses no_authority.
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f5)
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx,
                    seat="role:inbox",
                    session="ses_inbox_next",
                    expect_holder="ses_inbox",
                    first_input=first_in,
                    attested_recovery=True,
                    handoff_close_outgoing=False,
                    env={},
                    now=6000.0,
                )
            assert exc.value.code == "no_authority"

            # Authorized job:oc-lifecycle replacement seats ses_inbox_next, act-stops ses_inbox, and invokes X22.
            res = sessions.seat(
                tx,
                seat="role:inbox",
                session="ses_inbox_next",
                expect_holder="ses_inbox",
                first_input=first_in,
                attested_recovery=True,
                handoff_close_outgoing=True,
                env={},
                now=6000.0,
            )
            assert res["seat_number"] == 2
            assert res["previous"] == "ses_inbox"
            row_inb = tx.execute(
                "SELECT holds_seat, live_state, stop_act_generation FROM sessions WHERE id = 'ses_inbox'"
            ).fetchone()
            assert row_inb["holds_seat"] == 0
            assert row_inb["live_state"] == "stopped"
            assert row_inb["stop_act_generation"] == 1
            assert "ses_inbox" in x22_calls
    finally:
        store.close()


def test_request_close_seat_cutoff_cohort_b_desk_run_without_x19(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[ap:40QKKD] rev 5 §3.1/§3.3 B/§4.1/§5.5: Cohort B (role='desk-run', holds_seat=0) evaluates started_at >= cutoff_s without X19 and stops via mark_stopped (X22)."""
    x22_calls: list[str] = []
    mod_name = "_test_2ch_x19_cohort_b"
    _reg_mod(monkeypatch, mod_name, {"make_f5": lambda ctx: {"X22": lambda tx, **kw: x22_calls.append(kw["session"])}})
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\n'
            'interfaces = ["X22"]\nstore_modules = []\n'
        ),
        actors_toml=(
            '[[non_session_actors]]\n'
            'id = "job:oc-lifecycle"\n'
            'kind = "job"\n'
            'unit = "oc-lifecycle.service"\n'
            'acts = ["own_failure", "lifecycle_stop"]\n'
        ),
        name="cohort_b.toml",
    )
    cfg_no_stop = _write_ownership(
        tmp_path,
        fillers_toml="extension_fillers = []\n",
        actors_toml=(
            '[[non_session_actors]]\n'
            'id = "job:oc-lifecycle"\n'
            'kind = "job"\n'
            'unit = "oc-lifecycle.service"\n'
            'acts = ["own_failure"]\n'
        ),
        name="cohort_b_nostop.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")

    store = Store.memory()
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.purge is read by sessions.mark_stopped.
    purge_schema.ensure(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, started_at, live_state, binding_sha256) "
                "VALUES ('ses_deskrun', 'claude', 'desk-run', 1, NULL, 0, 0, 0, 1000.0, 'running', ?)",
                (_sha256("dr"),),
            )
            assert sessions.seat_cutoff_due(tx, "ses_deskrun", 4599.0) is False
            assert sessions.seat_cutoff_due(tx, "ses_deskrun", 4600.0) is True

            # Missing lifecycle_stop act refuses act_not_listed before writing.
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_no_stop)
            with pytest.raises(StateRefused) as exc:
                sessions.mark_stopped(
                    tx, session="ses_deskrun", cause="act", actor="job:oc-lifecycle", attested_actor=True, env={}, now=4600.0
                )
            assert exc.value.code == "act_not_listed"

            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
            res = sessions.mark_stopped(
                tx, session="ses_deskrun", cause="act", actor="job:oc-lifecycle", attested_actor=True, env={}, now=4600.0
            )
            assert res == {"session": "ses_deskrun", "changed": True, "status": "stopped",
                           "explicit_closed": None, "explicit_close_recorded": False}
            row_dr = tx.execute(
                "SELECT live_state, stop_act_generation FROM sessions WHERE id = 'ses_deskrun'"
            ).fetchone()
            assert row_dr["live_state"] == "stopped"
            assert row_dr["stop_act_generation"] == 1
            assert "ses_deskrun" in x22_calls
    finally:
        store.close()
