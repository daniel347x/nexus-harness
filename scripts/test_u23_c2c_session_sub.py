"""WO-6 focused tests: oc_session.cmd_sub reports only what the declare_label/declare_socket CAS calls wrote.

Every test uses a private Store.memory() with only state_schema.ensure(store) plus the purges schema Room.session
reads; Workflowy IO is mocked.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

import pytest

import oc_session
from engine.purge import schema as purge_schema
from engine.state import schema as state_schema
from engine.store import Store


def _open_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state with one primary-key read on purges.
    purge_schema.ensure(store)
    return store


def _seed_manager_sub(store: Store, sid: str, *, label: str | None = None, socket: str | None = None) -> None:
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, parent, label, socket, program_kind, "
            "close_on_done, holds_seat, covered_seq, started_at) "
            "VALUES (?, 'opencode', 'manager_sub', 'ses_prim_219', ?, ?, 'freestanding', 0, 0, 0, 200.0)",
            (sid, label, socket),
        )


def _row(store: Store, sid: str) -> dict[str, Any]:
    return dict(store.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])


def _snapshot(store: Store) -> list[dict[str, Any]]:
    return [dict(row) for row in store.read("SELECT * FROM sessions ORDER BY id")]


class _FakeWorkflowy:
    """Minimal Workflowy stand-in: one Manager-Session-219 Dock, its container, scripted point.capture AP-IDs."""

    def __init__(self, capture_aps: list[str]) -> None:
        self.root_uuid = "root-uuid"
        self.dock_uuid = "dock-219-uuid"
        self.container_uuid = "container-uuid"
        self._capture_aps = list(capture_aps)
        self._counter = 0
        self.pages: list[dict[str, Any]] = []

    async def __aenter__(self) -> "_FakeWorkflowy":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        pass

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        if family == "anchor" and verb == "dock.peek":
            dock = params["dock_handle"]
            if dock == self.root_uuid:
                rows = [
                    {"uuid": self.container_uuid, "name": oc_session.CONTAINER_MARK},
                    {"uuid": self.dock_uuid, "name": "Manager-Session-219"},
                ]
            elif dock == self.container_uuid:
                rows = list(self.pages)
            else:
                rows = []
            return json.dumps({"success": True, "rows": rows})
        if family == "anchor" and verb == "dock.create":
            self._counter += 1
            return json.dumps(
                {"success": True, "detail": {"uuid": f"11111111-2222-3333-4444-{self._counter:012d}"}}
            )
        if family == "anchor" and verb == "point.capture":
            self._counter += 1
            ap = self._capture_aps.pop(0)
            uid = f"aaaaaaaa-bbbb-cccc-dddd-{self._counter:012d}"
            self.pages.append(
                {"uuid": uid, "name": params["name"], "note": params["content"],
                 "ap_id": ap, "completed": False, "modified_at": 0}
            )
            return json.dumps({"success": True, "detail": {"ap_id": ap, "uuid": uid}})
        raise AssertionError(f"unexpected fake Workflowy call {family}.{verb}")


def _ctx_and_args(*, letter: str) -> tuple[oc_session.Ctx, argparse.Namespace]:
    a = argparse.Namespace(
        root="root-uuid",
        primary_family="curated",
        sub_family="subcurated",
        group=None,
        container="container-uuid",
        parent="219",
        parent_dock=None,
        letter=letter,
        topic="check",
        kind=None,
        dry_run=False,
    )
    return oc_session.Ctx(a), a


def _run_sub(
    store: Store, wf: _FakeWorkflowy, monkeypatch: pytest.MonkeyPatch, *, letter: str, sid: str
) -> int:
    monkeypatch.setattr(oc_session, "_open_wf", lambda: wf)
    ctx, args = _ctx_and_args(letter=letter)
    return asyncio.run(oc_session.cmd_sub(ctx, args, store=store, environ={"OPENCODE_SESSION_ID": sid}))


def test_cmd_sub_records_label_and_socket_when_both_cas_succeed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _open_store()
    try:
        _seed_manager_sub(store, "ses_sub_1")
        wf = _FakeWorkflowy(["[ap:OLD]"])
        rc = _run_sub(store, wf, monkeypatch, letter="a", sid="ses_sub_1")
        out = capsys.readouterr().out
        assert rc == 0
        assert "recorded : label 219-a · socket [ap:OLD] on ses_sub_1" in out
        row = _row(store, "ses_sub_1")
        assert row["label"] == "219-a" and row["socket"] == "[ap:OLD]"
    finally:
        store.close()


def test_cmd_sub_second_call_never_claims_recorded_and_names_existing_stored_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _open_store()
    try:
        _seed_manager_sub(store, "ses_sub_1")
        wf = _FakeWorkflowy(["[ap:OLD]", "[ap:NEW]"])
        rc1 = _run_sub(store, wf, monkeypatch, letter="a", sid="ses_sub_1")
        out1 = capsys.readouterr().out
        assert rc1 == 0
        assert "recorded : label 219-a · socket [ap:OLD] on ses_sub_1" in out1
        assert _row(store, "ses_sub_1")["label"] == "219-a"
        assert _row(store, "ses_sub_1")["socket"] == "[ap:OLD]"
        before = _snapshot(store)

        rc2 = _run_sub(store, wf, monkeypatch, letter="b", sid="ses_sub_1")
        out2 = capsys.readouterr().out
        assert rc2 != 0
        assert "recorded : label 219-b" not in out2
        assert "not recorded on ses_sub_1" in out2
        assert "label 219-b not recorded" in out2
        assert "socket [ap:NEW] not recorded" in out2
        assert "existing stored: label 219-a · socket [ap:OLD]" in out2
        assert _snapshot(store) == before
    finally:
        store.close()


def test_cmd_sub_partial_label_recorded_socket_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _open_store()
    try:
        _seed_manager_sub(store, "ses_sub_2", socket="[ap:OLD]")
        wf = _FakeWorkflowy(["[ap:NEW]"])
        rc = _run_sub(store, wf, monkeypatch, letter="b", sid="ses_sub_2")
        out = capsys.readouterr().out
        assert rc != 0
        assert "recorded : label 219-b" not in out
        assert "label 219-b recorded" in out
        assert "socket [ap:NEW] not recorded" in out
        assert "existing stored: label 219-b · socket [ap:OLD]" in out
        row = _row(store, "ses_sub_2")
        assert row["label"] == "219-b" and row["socket"] == "[ap:OLD]"
    finally:
        store.close()


def test_cmd_sub_partial_label_refused_socket_recorded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _open_store()
    try:
        _seed_manager_sub(store, "ses_sub_3", label="219-z")
        wf = _FakeWorkflowy(["[ap:NEW]"])
        rc = _run_sub(store, wf, monkeypatch, letter="c", sid="ses_sub_3")
        out = capsys.readouterr().out
        assert rc != 0
        assert "recorded : label 219-c" not in out
        assert "label 219-c not recorded" in out
        assert "socket [ap:NEW] recorded" in out
        assert "existing stored: label 219-z · socket [ap:NEW]" in out
        row = _row(store, "ses_sub_3")
        assert row["label"] == "219-z" and row["socket"] == "[ap:NEW]"
    finally:
        store.close()


def test_cmd_sub_note_and_output_teach_attested_identity_without_retired_stamp(monkeypatch, capsys):
    store = _open_store()
    try:
        _seed_manager_sub(store, "ses_sub_words")
        wf = _FakeWorkflowy(["[ap:WORDS]"])
        assert _run_sub(store, wf, monkeypatch, letter="a", sid="ses_sub_words") == 0
        out = capsys.readouterr().out
        note = wf.pages[0]["note"]
        for text in (out, note):
            assert "--session" not in text
            assert "attested" in text
            assert "Room" in text
        assert "recorded : label 219-a · socket [ap:WORDS] on ses_sub_words" in out
    finally:
        store.close()
