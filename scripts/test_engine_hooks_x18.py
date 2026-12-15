"""Unit 2 checkpoint 2c-hooks tests for X18 (CH-F6-1) and Room answer readers.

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
from engine import store as store_mod
from engine.room import Room
from engine.state import StateRefused, messages, schema as state_schema
from engine.store import Store


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _reg_mod(monkeypatch: pytest.MonkeyPatch, name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)


def _write_ownership(tmp_path: Path, *, fillers_toml: str, name: str = "own.toml") -> Path:
    path = tmp_path / name
    if fillers_toml.lstrip().startswith("[["):
        text = "message_key_families = []\n\n" + fillers_toml
    else:
        text = fillers_toml + "\nmessage_key_families = []\n"
    path.write_text(text, encoding="utf-8")
    return path


def _seed_session(tx: Any, sid: str, *, role: str = "worker", seat: str | None = None, holds: int = 0) -> None:
    tx.execute(
        "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
        "VALUES (?, 'opencode', ?, 1, ?, ?, 0, 0, ?, 100.0)",
        (sid, role, seat, holds, _sha256("sec-" + sid)),
    )


def test_x18_rule7_required_while_desk_kept_and_broken_filler_refuses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With 'desk' statically kept, missing or broken F6 X18 refuses required_piece_missing:F6 immediately."""
    assert store_mod.SCHEMA_CODE_VERSIONS.get("desk") == (4, "kept")

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_asker")
            _seed_session(tx, "ses_target")
            ask, _ = messages.send_message(
                tx, kind="ask", key="ask-r7", to="ses_target", body="q?", sender="ses_asker", env={}, now=100.0
            )

            # Explicit empty extension_fillers config -> immediate Rule 7 refusal.
            empty_cfg = _write_ownership(tmp_path, name="empty_f6.toml", fillers_toml="extension_fillers = []\n")
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", empty_cfg)
            with pytest.raises(StateRefused) as exc:
                messages.send_message(
                    tx, kind="answer", body="a", reply_to=ask["id"], sender="ses_target", env={}, now=105.0
                )
            assert exc.value.code == "required_piece_missing:F6"

            # Broken F6 factory in config -> also fails closed as required_piece_missing:F6.
            broken_cfg = _write_ownership(
                tmp_path,
                name="broken_f6.toml",
                fillers_toml=(
                    '[[extension_fillers]]\npiece = "F6"\n'
                    'factory = "_nonexistent_broken_f6_mod:make_f6"\n'
                    'interfaces = ["X18"]\nstore_modules = ["desk"]\n'
                ),
            )
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", broken_cfg)
            with pytest.raises(StateRefused) as exc2:
                messages.send_message(
                    tx, kind="answer", body="a", reply_to=ask["id"], sender="ses_target", env={}, now=106.0
                )
            assert exc2.value.code == "required_piece_missing:F6"
    finally:
        store.close()


def test_x18_bound_gate_admits_the_holder_and_refuses_others(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def _x18(tx: Any, *, caller: str, root: dict[str, Any], reply_to_id: int) -> None:
        seen.append({
            "caller": caller,
            "root_id": root["id"],
            "reply_to_id": reply_to_id,
        })
        if caller != "ses_helper":
            raise StateRefused("not_answer_holder", f"{caller} denied by F6 X18")

    mod_name = "_test_2ch_x18_f6"
    _reg_mod(monkeypatch, mod_name, {"make_f6": lambda ctx: {"X18": _x18}})
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F6"\nfactory = "{mod_name}:make_f6"\n'
            'interfaces = ["X18"]\nstore_modules = ["desk"]\n\n'
            '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\n'
            'interfaces = ["X14"]\nstore_modules = []\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_asker")
            _seed_session(tx, "ses_helper")
            _seed_session(tx, "ses_other")

            ask1, _ = messages.send_message(
                tx, kind="ask", key="ask-chain-1", to="ses_helper", body="q1", sender="ses_asker", env={}, now=100.0
            )

            # X18 refusal blocks unauthorized caller
            with pytest.raises(StateRefused) as exc:
                messages.send_message(
                    tx, kind="answer", body="unauthorized", reply_to=ask1["id"], sender="ses_other", env={}, now=105.0
                )
            assert exc.value.code == "not_answer_holder"

            # Authorized caller writes the one answer:<root> row
            ans1, c1 = messages.send_message(
                tx, kind="answer", body="first answer", reply_to=ask1["id"], sender="ses_helper", env={}, now=110.0
            )
            assert c1 is True
            assert ans1["key"] == f"answer:{ask1['id']}"
            assert ans1["supersedes"] is None
            assert ans1["body"] == "first answer"
            assert seen[-1] == {"caller": "ses_helper", "root_id": ask1["id"], "reply_to_id": ask1["id"]}
    finally:
        store.close()


def test_x18_rule5_core_holder_check_when_desk_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In a Rule-5 core-only build ('desk' absent from SCHEMA_CODE_VERSIONS), core enforces direct/seat holder check."""
    no_desk = {k: v for k, v in store_mod.SCHEMA_CODE_VERSIONS.items() if k not in ("desk", "app")}
    monkeypatch.setattr(store_mod, "SCHEMA_CODE_VERSIONS", no_desk)
    empty_cfg = _write_ownership(tmp_path, fillers_toml="extension_fillers = []\n", name="empty.toml")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", empty_cfg)

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_asker")
            _seed_session(tx, "ses_target")
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", holds=1)
            _seed_session(tx, "ses_intruder")

            ask_direct, _ = messages.send_message(
                tx, kind="ask", key="ask-r5-direct", to="ses_target", body="q1", sender="ses_asker", env={}, now=100.0
            )
            ask_seat, _ = messages.send_message(
                tx, kind="ask", key="ask-r5-seat", to="role:primary", body="q2", sender="ses_asker", env={}, now=101.0
            )

            with pytest.raises(StateRefused) as exc:
                messages.send_message(
                    tx, kind="answer", body="no", reply_to=ask_direct["id"], sender="ses_intruder", env={}, now=102.0
                )
            assert exc.value.code == "not_answer_holder"

            with pytest.raises(StateRefused) as exc2:
                messages.send_message(
                    tx, kind="answer", body="no", reply_to=ask_seat["id"], sender="ses_intruder", env={}, now=103.0
                )
            assert exc2.value.code == "not_answer_holder"

            a1, _ = messages.send_message(
                tx, kind="answer", body="yes direct", reply_to=ask_direct["id"], sender="ses_target", env={}, now=104.0
            )
            a2, _ = messages.send_message(
                tx, kind="answer", body="yes seat", reply_to=ask_seat["id"], sender="ses_mgr", env={}, now=105.0
            )
            assert a1["body"] == "yes direct" and a2["body"] == "yes seat"
    finally:
        store.close()


def test_room_answer_readers_read_the_one_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Room.active_answer_for and answers_for return not_found/empty when unanswered and the single answer when answered."""
    mod_name = "_test_2ch_x18_room"
    _reg_mod(monkeypatch, mod_name, {"make_f6": lambda ctx: {"X18": lambda tx, **kw: None}})
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F6"\nfactory = "{mod_name}:make_f6"\n'
            'interfaces = ["X18"]\nstore_modules = ["desk"]\n\n'
            '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\n'
            'interfaces = ["X14"]\nstore_modules = []\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = Store.memory()
    state_schema.ensure(store)
    room = Room(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_asker")
            _seed_session(tx, "ses_helper")
            ask_empty, _ = messages.send_message(
                tx, kind="ask", key="ask-empty", to="ses_helper", body="q0", sender="ses_asker", env={}, now=100.0
            )
            ask_ok, _ = messages.send_message(
                tx, kind="ask", key="ask-ok", to="ses_helper", body="q1", sender="ses_asker", env={}, now=101.0
            )
            a1, _ = messages.send_message(
                tx, kind="answer", body="v1", reply_to=ask_ok["id"], sender="ses_helper", env={}, now=110.0
            )

        # Empty ask
        assert room.active_answer_for(ask_empty["id"])["code"] == "not_found"
        empty_list = room.answers_for(ask_empty["id"])
        assert empty_list["ok"] is True and empty_list["items"] == [] and empty_list["has_more"] is False

        # Answered ask returns the single answer:<root> row
        active = room.active_answer_for(ask_ok["id"])
        assert active["ok"] is True and active["data"]["id"] == a1["id"]
        listed = room.answers_for(ask_ok["id"])
        assert listed["ok"] is True and [r["id"] for r in listed["items"]] == [a1["id"]] and listed["has_more"] is False
    finally:
        store.close()
