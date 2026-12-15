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
    'manager_only = ["manager"]\n\n'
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
    x19_calls: list[dict[str, Any]] = []
    x6_calls: list[str] = []
    checkin_state: dict[str, float | None] = {"last_checkin_at": None}

    def _x19(tx: Any, *, session_id: str, seat: str, now: float, cutoff_s: int) -> None:
        x19_calls.append({"session_id": session_id, "seat": seat, "now": now, "cutoff_s": cutoff_s})
        lc = checkin_state["last_checkin_at"]
        if lc is not None and (now - lc) < cutoff_s:
            raise StateRefused("cutoff_not_elapsed", f"last_checkin_at within {cutoff_s}s")

    mod_name = "_test_2ch_x19_f5"
    _reg_mod(
        monkeypatch,
        mod_name,
        {"make_f5": lambda ctx: {"X19": _x19, "X6": lambda tx, **kw: x6_calls.append(kw["session"])}},
    )
    actors_full = (
        '[[non_session_actors]]\n'
        'id = "job:oc-seat-cutoff"\n'
        'kind = "job"\n'
        'unit = "oc-seat-cutoff.service"\n'
        'acts = ["own_failure", "seat_cutoff_close"]\n\n'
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
            'interfaces = ["X19", "X6"]\nstore_modules = []\n'
        ),
        actors_toml=actors_full,
        name="withf5.toml",
    )
    cfg_close_only = _write_ownership(
        tmp_path,
        fillers_toml="extension_fillers = []\n",
        actors_toml=(
            '[[non_session_actors]]\n'
            'id = "job:oc-seat-cutoff"\n'
            'kind = "job"\n'
            'unit = "oc-seat-cutoff.service"\n'
            'acts = ["own_failure", "close"]\n'
        ),
        name="closeonly.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f5)
    _setup_cgroup(tmp_path, monkeypatch, "oc-seat-cutoff")

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, stopped_at, started_at, binding_sha256) "
                "VALUES ('ses_inbox', 'claude', 'inbox', 1, 'role:inbox', 1, 5, 0, NULL, 100.0, ?)",
                (_sha256("inb"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, started_at, binding_sha256) "
                "VALUES ('ses_primary', 'claude', 'manager', 1, 'role:primary', 1, 0, 0, 100.0, ?)",
                (_sha256("pri"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, started_at, close_requested_at, close_requested_by, binding_sha256) "
                "VALUES ('ses_closed', 'claude', 'inbox', 1, 'role:inbox', 0, 0, 0, 100.0, 200.0, 'ses_primary', ?)",
                (_sha256("cls"),),
            )

            # Invalid parameter combinations
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=False, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "invalid_argument"
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(
                    tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, failed_start_by_host=True, env={}, now=5000.0
                )
            assert exc.value.code == "invalid_argument"
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(
                    tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, expect_seat="role:inbox", env={}, now=5000.0
                )
            assert exc.value.code == "invalid_argument"

            # 'close' caller unit (job:oc-engine-daily) refused no_authority
            _setup_cgroup(tmp_path, monkeypatch, "oc-engine-daily")
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "no_authority"

            # job:oc-seat-cutoff with only 'close' (missing 'seat_cutoff_close') refused act_not_listed
            _setup_cgroup(tmp_path, monkeypatch, "oc-seat-cutoff")
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_close_only)
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "act_not_listed"

            # Unconfigured seat_roles.toml -> seat_cutoff_unconfigured
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f5)
            bad_roles = _write_seat_roles(tmp_path, "", name="nocut.toml")
            with monkeypatch.context() as mp:
                mp.setattr(seat_roles, "SEAT_ROLES_PATH", bad_roles)
                with pytest.raises(StateRefused) as exc:
                    sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
                assert exc.value.code == "seat_cutoff_unconfigured"

            # Absent / already closed / non-cohort targets
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_missing", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "no_session_row"
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_closed", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "already_closed"
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_primary", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "not_in_cutoff_cohort"

            # Cohort A without F5 X19 -> required_piece_missing:F5
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_no_f5)
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "required_piece_missing:F5"
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f5)

            # Warm passing does NOT block, but no uncovered non-warm passed -> no_uncovered_work
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_at, passed_seq) "
                "VALUES ('warm-p', 'steer', 'job:oc-base-warm', 'role:inbox', 'w', 'now', 'queue', 100.0, 'passing', 1, 'ses_inbox', NULL, NULL)"
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_at, passed_seq) "
                "VALUES ('warm-done', 'steer', 'job:oc-base-warm', 'role:inbox', 'w', 'now', 'queue', 100.0, 'passed', 1, 'ses_inbox', 100.0, 6)"
            )
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "no_uncovered_work"

            # Clear the warm passing slot (unique partial index allows 1 passing row per session), then insert real passing.
            tx.execute("UPDATE messages SET state = 'returned' WHERE key = 'warm-p'")
            # Non-warm passing in flight -> passing_claim_in_flight
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to) "
                "VALUES ('real-passing', 'steer', 'ses_primary', 'role:inbox', 'm', 'now', 'steer', 110.0, 'passing', 1, 'ses_inbox')"
            )
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=5000.0)
            assert exc.value.code == "passing_claim_in_flight"

            # Transition to uncovered passed at t=1000.0 (passed_seq=7 > covered_seq=5)
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_at = 1000.0, passed_seq = 7 WHERE key = 'real-passing'"
            )

            # Within 3600s of oldest.passed_at -> cutoff_not_elapsed
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=4599.0)
            assert exc.value.code == "cutoff_not_elapsed"

            # Oldest passed_at > 3600s ago, but stopped_at within 3600s -> cutoff_not_elapsed
            tx.execute("UPDATE sessions SET stopped_at = 2000.0 WHERE id = 'ses_inbox'")
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=5500.0)
            assert exc.value.code == "cutoff_not_elapsed"

            # Both oldest.passed_at (1000) and stopped_at (2000) >= 3600s ago at now=6000, but X19 last_checkin_at within 3600s -> cutoff_not_elapsed
            checkin_state["last_checkin_at"] = 3000.0
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=6000.0)
            assert exc.value.code == "cutoff_not_elapsed"
            assert x19_calls[-1] == {"session_id": "ses_inbox", "seat": "role:inbox", "now": 6000.0, "cutoff_s": 3600}

            # All three >= 3600s ago -> commits close_requested_by = 'job:oc-seat-cutoff' and invokes X6!
            checkin_state["last_checkin_at"] = 2300.0
            res = sessions.request_close(tx, session="ses_inbox", attested_actor=True, seat_cutoff=True, env={}, now=6000.0)
            assert res == {"close_requested_at": 6000.0, "changed": True}
            row_inb = tx.execute(
                "SELECT close_requested_at, close_requested_by FROM sessions WHERE id = 'ses_inbox'"
            ).fetchone()
            assert row_inb["close_requested_at"] == 6000.0
            assert row_inb["close_requested_by"] == "job:oc-seat-cutoff"
            assert "ses_inbox" in x6_calls
    finally:
        store.close()


def test_request_close_seat_cutoff_cohort_b_desk_run_without_x19(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cohort B (role='desk-run', holds_seat=0) evaluates started_at >= cutoff_s without requiring or calling X19."""
    x6_calls: list[str] = []
    mod_name = "_test_2ch_x19_cohort_b"
    _reg_mod(monkeypatch, mod_name, {"make_f2": lambda ctx: {"X6": lambda tx, **kw: x6_calls.append(kw["session"])}})
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\n'
            'interfaces = ["X6"]\nstore_modules = []\n'
        ),
        actors_toml=(
            '[[non_session_actors]]\n'
            'id = "job:oc-seat-cutoff"\n'
            'kind = "job"\n'
            'unit = "oc-seat-cutoff.service"\n'
            'acts = ["own_failure", "seat_cutoff_close"]\n'
        ),
        name="cohort_b.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    _setup_cgroup(tmp_path, monkeypatch, "oc-seat-cutoff")

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, started_at, binding_sha256) "
                "VALUES ('ses_deskrun', 'claude', 'desk-run', 1, NULL, 0, 0, 0, 1000.0, ?)",
                (_sha256("dr"),),
            )
            with pytest.raises(StateRefused) as exc:
                sessions.request_close(tx, session="ses_deskrun", attested_actor=True, seat_cutoff=True, env={}, now=4599.0)
            assert exc.value.code == "cutoff_not_elapsed"

            res = sessions.request_close(tx, session="ses_deskrun", attested_actor=True, seat_cutoff=True, env={}, now=4600.0)
            assert res == {"close_requested_at": 4600.0, "changed": True}
            row_dr = tx.execute(
                "SELECT close_requested_at, close_requested_by FROM sessions WHERE id = 'ses_deskrun'"
            ).fetchone()
            assert row_dr["close_requested_by"] == "job:oc-seat-cutoff"
            assert "ses_deskrun" in x6_calls
    finally:
        store.close()
