"""Unit 2 checkpoint 2c-hooks tests for X18 (CH-F6-1), answer revision chains, and Room answer readers.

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
    assert store_mod.SCHEMA_CODE_VERSIONS.get("desk") == (3, "kept")

    store = Store.memory()
    state_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_asker")
            _seed_session(tx, "ses_target")
            ask, _ = messages.send_message(
                tx, kind="ask", key="ask-r7", to="ses_target", body="q?", sender="ses_asker", env={}, now=100.0
            )

            # Default production config has extension_fillers = [] -> immediate Rule 7 refusal.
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


def test_x18_bound_gate_and_supersedes_answer_id_revision_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def _x18(tx: Any, *, caller: str, root: dict[str, Any], reply_to_id: int, supersedes_answer_id: int | None) -> None:
        seen.append({
            "caller": caller,
            "root_id": root["id"],
            "reply_to_id": reply_to_id,
            "supersedes_answer_id": supersedes_answer_id,
        })
        if caller != "ses_helper":
            raise StateRefused("not_answer_holder", f"{caller} denied by F6 X18")

    mod_name = "_test_2ch_x18_f6"
    _reg_mod(monkeypatch, mod_name, {"make_f6": lambda ctx: {"X18": _x18}})
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F6"\nfactory = "{mod_name}:make_f6"\n'
            'interfaces = ["X18"]\nstore_modules = ["desk"]\n'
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
            ask2, _ = messages.send_message(
                tx, kind="ask", key="ask-chain-2", to="ses_helper", body="q2", sender="ses_asker", env={}, now=101.0
            )

            # X18 refusal blocks unauthorized caller
            with pytest.raises(StateRefused) as exc:
                messages.send_message(
                    tx, kind="answer", body="unauthorized", reply_to=ask1["id"], sender="ses_other", env={}, now=105.0
                )
            assert exc.value.code == "not_answer_holder"

            # Initial answer (rev 1)
            ans1, c1 = messages.send_message(
                tx, kind="answer", body="first answer", reply_to=ask1["id"], sender="ses_helper", env={}, now=110.0
            )
            assert c1 is True
            assert ans1["key"] == f"answer:{ask1['id']}"
            assert ans1["supersedes"] is None
            assert ans1["body"] == "first answer"
            assert seen[-1]["supersedes_answer_id"] is None

            # Revision 2 auto-prefixes "Replaces M-<prior>\n\n"
            ans2, c2 = messages.send_message(
                tx, kind="answer", body="second answer", reply_to=ask1["id"],
                supersedes_answer_id=ans1["id"], sender="ses_helper", env={}, now=120.0,
            )
            assert c2 is True
            assert ans2["key"] == f"answer:{ask1['id']}:rev2"
            assert ans2["supersedes"] == ans1["id"]
            assert ans2["body"] == f"Replaces M-{ans1['id']}\n\nsecond answer"
            assert seen[-1]["supersedes_answer_id"] == ans1["id"]

            # Revision 3 already prefixed -> no double prefix
            prefixed = f"Replaces M-{ans2['id']}\n\nthird answer"
            ans3, c3 = messages.send_message(
                tx, kind="answer", body=prefixed, reply_to=ask1["id"],
                supersedes_answer_id=ans2["id"], sender="ses_helper", env={}, now=130.0,
            )
            assert c3 is True
            assert ans3["key"] == f"answer:{ask1['id']}:rev3"
            assert ans3["supersedes"] == ans2["id"]
            assert ans3["body"] == prefixed

            # Validation and refusal checks
            with pytest.raises(StateRefused) as exc_kind:
                messages.send_message(
                    tx, kind="steer", key="st-bad", to="ses_helper", body="x",
                    supersedes_answer_id=ans1["id"], sender="ses_asker", env={}, now=131.0,
                )
            assert exc_kind.value.code == "invalid_argument"

            with pytest.raises(StateRefused) as exc_bool:
                messages.send_message(
                    tx, kind="answer", body="x", reply_to=ask1["id"],
                    supersedes_answer_id=True, sender="ses_helper", env={}, now=132.0,  # type: ignore[arg-type]
                )
            assert exc_bool.value.code == "invalid_argument"

            with pytest.raises(StateRefused) as exc_conf:
                messages.send_message(
                    tx, kind="answer", body="x", reply_to=ask1["id"],
                    supersedes=ans1["id"], supersedes_answer_id=ans3["id"], sender="ses_helper", env={}, now=133.0,
                )
            assert exc_conf.value.code == "invalid_argument"

            with pytest.raises(StateRefused) as exc_nf:
                messages.send_message(
                    tx, kind="answer", body="x", reply_to=ask1["id"],
                    supersedes_answer_id=999999, sender="ses_helper", env={}, now=134.0,
                )
            assert exc_nf.value.code == "not_found"

            # Non-answer or answer belonging to a different ask -> invalid_argument
            ans_other, _ = messages.send_message(
                tx, kind="answer", body="other", reply_to=ask2["id"], sender="ses_helper", env={}, now=135.0
            )
            for bad_prior in (ask1["id"], ans_other["id"]):
                with pytest.raises(StateRefused) as exc_bad:
                    messages.send_message(
                        tx, kind="answer", body="x", reply_to=ask1["id"],
                        supersedes_answer_id=bad_prior, sender="ses_helper", env={}, now=136.0,
                    )
                assert exc_bad.value.code == "invalid_argument"

            # Already-superseded prior answer -> answer_already_superseded
            with pytest.raises(StateRefused) as exc_sup:
                messages.send_message(
                    tx, kind="answer", body="dup rev", reply_to=ask1["id"],
                    supersedes_answer_id=ans1["id"], sender="ses_helper", env={}, now=137.0,
                )
            assert exc_sup.value.code == "answer_already_superseded"
    finally:
        store.close()


def test_x18_rule5_core_holder_check_when_desk_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In a Rule-5 core-only build ('desk' absent from SCHEMA_CODE_VERSIONS), core enforces direct/seat holder check."""
    no_desk = {k: v for k, v in store_mod.SCHEMA_CODE_VERSIONS.items() if k != "desk"}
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


def test_room_active_answer_for_and_answers_for_paging_and_corrupt_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Room.active_answer_for and answers_for walk rev chains, page cleanly, and refuse branches/100-hop overflow."""
    mod_name = "_test_2ch_x18_room"
    _reg_mod(monkeypatch, mod_name, {"make_f6": lambda ctx: {"X18": lambda tx, **kw: None}})
    cfg = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F6"\nfactory = "{mod_name}:make_f6"\n'
            'interfaces = ["X18"]\nstore_modules = ["desk"]\n'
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
            a2, _ = messages.send_message(
                tx, kind="answer", body="v2", reply_to=ask_ok["id"],
                supersedes_answer_id=a1["id"], sender="ses_helper", env={}, now=120.0,
            )
            a3, _ = messages.send_message(
                tx, kind="answer", body="v3", reply_to=ask_ok["id"],
                supersedes_answer_id=a2["id"], sender="ses_helper", env={}, now=130.0,
            )

        # Empty ask
        assert room.active_answer_for(ask_empty["id"])["code"] == "not_found"
        empty_list = room.answers_for(ask_empty["id"])
        assert empty_list["ok"] is True and empty_list["items"] == [] and empty_list["has_more"] is False

        # Active answer is latest revision; answers_for pages deterministically
        active = room.active_answer_for(ask_ok["id"])
        assert active["ok"] is True and active["data"]["id"] == a3["id"]
        p1 = room.answers_for(ask_ok["id"], limit=2)
        assert p1["ok"] is True and [r["id"] for r in p1["items"]] == [a1["id"], a2["id"]] and p1["has_more"] is True
        p2 = room.answers_for(ask_ok["id"], limit=2, cursor=p1["next_cursor"])
        assert p2["ok"] is True and [r["id"] for r in p2["items"]] == [a3["id"]] and p2["has_more"] is False
        assert room.answers_for(ask_ok["id"], limit=101)["code"] == "invalid_argument"

        # Branching corruption -> corrupt_answer_chain
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, reply_to, supersedes, wake, delivery, created_at, state, claims) "
                "VALUES (?, 'answer', 'ses_helper', 'ses_asker', 'fork', ?, ?, 'now', 'steer', 140.0, 'waiting', 0)",
                (f"answer:{ask_ok['id']}:rev2b", ask_ok["id"], a1["id"]),
            )
        assert room.active_answer_for(ask_ok["id"])["code"] == "corrupt_answer_chain"
        assert room.answers_for(ask_ok["id"])["code"] == "corrupt_answer_chain"

        # 100-hop cap passes at exactly 100 hops (101 nodes), overflows at 101 hops -> corrupt_answer_chain
        with store.write("state") as tx:
            ask_long, _ = messages.send_message(
                tx, kind="ask", key="ask-100", to="ses_helper", body="long", sender="ses_asker", env={}, now=200.0
            )
            cur_id = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, reply_to, supersedes, wake, delivery, created_at, state, claims) "
                "VALUES (?, 'answer', 'ses_helper', 'ses_asker', 'r1', ?, NULL, 'now', 'steer', 201.0, 'waiting', 0)",
                (f"answer:{ask_long['id']}", ask_long["id"]),
            ).lastrowid
            for hop in range(1, 101):
                cur_id = tx.execute(
                    "INSERT INTO messages(key, kind, sender, \"to\", body, reply_to, supersedes, wake, delivery, created_at, state, claims) "
                    "VALUES (?, 'answer', 'ses_helper', 'ses_asker', ?, ?, ?, 'now', 'steer', ?, 'waiting', 0)",
                    (f"answer:{ask_long['id']}:rev{hop + 1}", f"r{hop + 1}", ask_long["id"], cur_id, 201.0 + hop),
                ).lastrowid
        ok_100 = room.active_answer_for(ask_long["id"])
        assert ok_100["ok"] is True and ok_100["data"]["id"] == cur_id

        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, reply_to, supersedes, wake, delivery, created_at, state, claims) "
                "VALUES (?, 'answer', 'ses_helper', 'ses_asker', 'r102', ?, ?, 'now', 'steer', 400.0, 'waiting', 0)",
                (f"answer:{ask_long['id']}:rev102", ask_long["id"], cur_id),
            )
        assert room.active_answer_for(ask_long["id"])["code"] == "corrupt_answer_chain"
        assert room.answers_for(ask_long["id"])["code"] == "corrupt_answer_chain"
    finally:
        store.close()
