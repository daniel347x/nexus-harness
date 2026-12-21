"""Unit 2 checkpoint 2c-hooks tests for CH-S (BoundFillerContext.send_ring and sessions.seat case-3 caller -> X2).

Private temporary / in-memory SQLite stores only.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import types
from typing import Any

import pytest

from engine import identity
from engine.state import StateRefused, messages, schema as state_schema, sessions
from engine.store import Store


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _reg_mod(monkeypatch: pytest.MonkeyPatch, name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)


def _write_ownership(
    tmp_path: Path,
    *,
    fillers_toml: str,
    families_toml: str = "message_key_families = []\n",
    name: str = "own.toml",
) -> Path:
    path = tmp_path / name
    actors = (
        '[[non_session_actors]]\n'
        'id = "job:oc-engine-daily"\n'
        'kind = "job"\n'
        'unit = "oc-engine-daily.service"\n'
        'acts = ["own_failure", "close"]\n'
    )
    f4_filler = (
        '[[extension_fillers]]\n'
        'piece = "F4"\n'
        'factory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\n'
        'store_modules = []\n'
    )
    roots = ""
    tables = ""
    for block in (fillers_toml, f4_filler, families_toml):
        if block.lstrip().startswith("[["):
            tables += block + "\n"
        else:
            roots += block
    path.write_text(roots + "\n" + tables + actors, encoding="utf-8")
    return path


def test_bound_filler_context_send_ring_enforcement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BoundFillerContext.send_ring enforces key-family ownership, reporting addresses, and truthful senders."""
    captured: dict[str, Any] = {}

    def _make_f5(ctx: Any) -> dict[str, Any]:
        captured["ctx"] = ctx
        return {"X5": lambda tx, **kw: None}

    mod_name = "_test_2ch_chs_f5"
    _reg_mod(monkeypatch, mod_name, {"make_f5": _make_f5})
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\n'
            'interfaces = ["X5"]\nstore_modules = []\n'
        ),
        families_toml=(
            '[[message_key_families]]\npiece = "F5"\nprefixes = ["sup:", "notice:"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    identity.load_extension_fillers()
    ctx = captured["ctx"]

    store = Store.memory()
    state_schema.ensure(store)
    from engine.purge.schema import ensure as ensure_purge
    ensure_purge(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_real', 'claude', 'worker', 1, 0, 0, 0, ?, 100.0)",
                (_sha256("real"),),
            )

            # Valid truthful senders: None (C7 transfer), 'claude-host', 'engine', listed job:*, existing session id
            for idx, (sender, to_addr) in enumerate((
                (None, "role:inbox"),
                ("claude-host", "role:inbox"),
                ("engine", "role:primary"),
                ("job:oc-engine-daily", "role:inbox"),
                ("ses_real", "role:primary"),
            )):
                row, created = ctx.send_ring(
                    tx, sender=sender, key=f"sup:ok-{idx}", to=to_addr, wake="at:9999", body=f"msg-{idx}", now=200.0 + idx
                )
                assert created is True
                assert row["kind"] == "ring"
                assert row["delivery"] == "steer"
                assert row["sender"] == sender
                assert row["to"] == to_addr

            tx.execute(
                "INSERT INTO programs(id, kind, excluded_families, lifecycle) VALUES ('[ap:PRG001]', 'full', '[]', 'open')"
            )

            # Canonical recipients accepted via engine.msg.vocab.parse_recipient (standing, program, direct session)
            for idx, canonical_to in enumerate(("ses_real", "role:desk", "role:allocator", "program:[ap:PRG001]")):
                row, created = ctx.send_ring(
                    tx, sender="engine", key=f"sup:canon-{idx}", to=canonical_to, wake="at:9999", body="ok", now=210.5 + idx * 0.1
                )
                assert created is True
                assert row["to"] == canonical_to

            # Unowned key prefix -> key_family_not_owned
            with pytest.raises(StateRefused) as exc_key:
                ctx.send_ring(tx, sender="engine", key="foreign:1", to="role:inbox", wake="at:9999", body="bad", now=210.0)
            assert exc_key.value.code == "key_family_not_owned"

            # Malformed or retired recipient address -> invalid_argument
            for bad_to in ("", "manager", "role:bogus", "program:not-ap", "has space"):
                with pytest.raises(StateRefused) as exc_to:
                    ctx.send_ring(tx, sender="engine", key="sup:bad-to", to=bad_to, wake="at:9999", body="bad", now=211.0)
                assert exc_to.value.code == "invalid_argument"

            # Forged or unknown senders -> invalid_argument
            for forged in ("dan", "manager", "operator", "job:oc-not-listed", "ses_ghost", ""):
                with pytest.raises(StateRefused) as exc_sender:
                    ctx.send_ring(tx, sender=forged, key="sup:bad-sender", to="role:inbox", wake="at:9999", body="bad", now=212.0)
                assert exc_sender.value.code == "invalid_argument"

            # Direct insert_message(kind='steer', sender=None) stays refused (NULL sender ring is bound-only)
            with pytest.raises(StateRefused) as exc_direct:
                messages.insert_message(
                    tx, key="direct-null", kind="steer", sender=None, to="role:inbox", body="nope", delivery="steer", now=213.0
                )
            assert exc_direct.value.code == "invalid_argument"
    finally:
        store.close()


def test_sessions_seat_case3_requires_attested_caller_and_passes_caller_to_x2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sessions.seat refuses case 3 with caller=None, passes caller=caller_actor into X2, and keeps case 4 caller=None."""
    x2_calls: list[dict[str, Any]] = []

    def _x2(tx: Any, *, seat: str, session: str, previous: str | None, case: int, caller: str | None, now: float) -> None:
        x2_calls.append({"seat": seat, "session": session, "previous": previous, "case": case, "caller": caller})

    mod_name = "_test_2ch_chs_x2"
    _reg_mod(monkeypatch, mod_name, {"make_f5": lambda ctx: {"X2": _x2}})
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\n'
            'interfaces = ["X2"]\nstore_modules = []\n'
        ),
        name="x2.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = Store.memory()
    state_schema.ensure(store)
    from engine.purge.schema import ensure as ensure_purge
    ensure_purge(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_mgr', 'opencode', 'manager', 1, 0, 0, 0, ?, 100.0)",
                (_sha256("mgr"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, program, role, generation, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_cond', 'opencode', '[ap:PRG3]', 'conductor', 1, 0, 0, 0, ?, 100.0)",
                (_sha256("cond"),),
            )
            tx.execute(
                "INSERT INTO programs(id, kind, excluded_families, lifecycle) VALUES ('[ap:PRG3]', 'full', '[]', 'open')"
            )

            # Case 4 (role:primary empty bootstrap): caller=None IS admitted and passed as caller=None to X2.
            sessions.seat(
                tx, seat="role:primary", session="ses_mgr", expect_holder=None, number=1,
                first_input={"key": "fi-pri", "kind": "steer", "sender": "ses_mgr", "body": "boot", "delivery": "steer"},
                caller=None, env={}, now=200.0,
            )
            assert x2_calls[-1] == {
                "seat": "role:primary",
                "session": "ses_mgr",
                "previous": None,
                "case": 4,
                "caller": None,
            }

            # Case 3 (birth_program) with caller=None and empty env -> refused no_authority, X2 NOT called!
            before_n = len(x2_calls)
            with pytest.raises(StateRefused) as exc_c3:
                sessions.seat(
                    tx, seat="program:[ap:PRG3]", session="ses_cond", expect_holder=None,
                    first_input={"key": "fi-c3-no", "kind": "steer", "sender": "ses_mgr", "body": "go", "delivery": "steer"},
                    birth_program="[ap:PRG3]", caller=None, env={}, now=205.0,
                )
            assert exc_c3.value.code == "no_authority"
            assert len(x2_calls) == before_n

            # Case 3 with attested caller='ses_mgr' -> succeeds and passes caller='ses_mgr' to X2!
            sessions.seat(
                tx, seat="program:[ap:PRG3]", session="ses_cond", expect_holder=None,
                first_input={"key": "fi-c3-ok", "kind": "steer", "sender": "ses_mgr", "body": "go", "delivery": "steer"},
                birth_program="[ap:PRG3]", caller="ses_mgr", env={}, now=210.0,
            )
            assert x2_calls[-1] == {
                "seat": "program:[ap:PRG3]",
                "session": "ses_cond",
                "previous": None,
                "case": 3,
                "caller": "ses_mgr",
            }
    finally:
        store.close()
