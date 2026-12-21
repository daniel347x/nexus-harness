"""Offline contracts for the Room-only running-session view (`oc_running.py` + `oc_view --running`).

No live server, Claude host, or Workflowy writes; every session and program fact comes from
Room (`Room.running_sessions()`, `Room.session(sid, live=False)`, `Room.programs(running=True)`).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_client as C  # noqa: E402
import oc_running as R  # noqa: E402
import oc_view as V  # noqa: E402


def S(name: str) -> str:
    """The canonical OpenCode session id for one logical test name."""
    return name if name.startswith(("ses_", "cc-", "agy-")) else f"ses_{name}"


def room_session(
    sid: str,
    *,
    shows: str = "running",
    engine: str = "opencode",
    role: str | None = "worker",
    program: str | None = None,
    parent: str | None = None,
    model: object = None,
    label: str | None = "task",
    socket: str | None = None,
    seat_number: int | None = None,
    login: str | None = None,
    pool: str | None = None,
    oldest_refused: object = None,
    process: str = "alive",
) -> dict:
    """One Room session row matching `Room.running_sessions()` / `Room.session()`."""
    row: dict = {
        "id": sid,
        "engine": engine,
        "shows": shows,
        "process": process,
        "role": role,
        "program": program,
        "parent": parent,
        "model": model if model is not None else {"providerID": "openai", "id": "sol", "variant": "high"},
        "label": label,
        "socket": socket,
        "seat_number": seat_number,
        "login": login,
        "pool": pool,
        "oldest_refused": oldest_refused,
    }
    return row


class FakeRoom:
    """Narrow Room test double recording running_sessions / session / programs / program calls."""

    def __init__(
        self,
        open_items,
        *,
        sessions_by_id=None,
        program_pages=None,
        program_data=None,
        open_error=None,
    ):
        self.open_items = list(open_items)
        self.sessions_by_id = dict(sessions_by_id or {})
        self.program_pages = list(program_pages or [])
        self.program_data = dict(program_data or {})
        self.open_error = open_error
        self.open_calls = 0
        self.session_calls = []
        self.program_calls = []
        self.closed = 0
        self.store = SimpleNamespace(close=self.close)

    def close(self):
        self.closed += 1

    # [ap:40QKKD] rev 5 §2.2: Room.open_sessions deleted and replaced by Room.running_sessions.
    def running_sessions(self):
        self.open_calls += 1
        if self.open_error is not None:
            return self.open_error
        return {"ok": True, "items": list(self.open_items)}

    def session(self, sid, *, live=False):
        self.session_calls.append((sid, live))
        if sid not in self.sessions_by_id:
            return {"ok": False, "error": {"code": "not_found", "message": f"missing {sid}"}}
        item = self.sessions_by_id[sid]
        if isinstance(item, dict) and item.get("error"):
            return item
        return {"ok": True, "data": item}

    def programs(self, *, running=False, limit=100, cursor=None):
        self.program_calls.append({"running": running, "limit": limit, "cursor": cursor})
        return self.program_pages.pop(0)

    def program(self, handle, *, live=False):
        self.program_calls.append({"program": handle, "live": live})
        if handle in self.program_data and isinstance(self.program_data[handle], dict) and self.program_data[handle].get("error"):
            return self.program_data[handle]
        return {"ok": True, "data": self.program_data.get(handle) or {}}


def install_room(monkeypatch, factory):
    from engine.room import Room

    monkeypatch.setattr(Room, "open", classmethod(lambda cls, path=None: factory()))


def install_open_error(monkeypatch, error):
    from engine.room import Room

    def opening(cls, path=None):
        raise error

    monkeypatch.setattr(Room, "open", classmethod(opening))


def forbid_native(monkeypatch):
    """Every removed native inventory and host reader is a loud failure if reached."""
    import oc_claude_view
    import oc_client
    import oc_view_now

    def forbidden(*args, **kwargs):
        raise AssertionError("a native running/account reader was called")

    for module, name in (
        (oc_client, "oc_get"),
        (oc_client, "oc_list"),
        (oc_client, "oc_running_shells"),
        (oc_view_now, "db_sessions"),
        (oc_view_now, "agy_inventory"),
        (oc_view_now, "room_inventory"),
        (oc_claude_view, "inventory"),
        (oc_claude_view, "host_record"),
    ):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, forbidden)


class Helpers(unittest.TestCase):
    def test_program_handle_normalizes_bracketed_and_bare_cores(self):
        self.assertEqual(R.program_handle("[ap:abc123]"), "[ap:ABC123]")
        self.assertEqual(R.program_handle("abc123"), "[ap:ABC123]")
        self.assertEqual(R.program_handle("prefix [ap:t9z3nq] suffix"), "[ap:T9Z3NQ]")
        self.assertIsNone(R.program_handle("not-a-handle"))
        self.assertIsNone(R.program_handle(None))

    def test_is_manager_session_reads_room_role_only(self):
        self.assertTrue(R.is_manager_session({"role": "manager"}))
        # No agent, title, or folder heuristics.
        self.assertFalse(R.is_manager_session({"role": "worker", "agent": "manager", "label": "Manager-Session-169"}))
        self.assertFalse(R.is_manager_session({"role": "fork", "agent": "manager"}))
        self.assertFalse(R.is_manager_session({"agent": "manager-gpt"}))
        self.assertFalse(R.is_manager_session(None))

    def test_session_role_is_strictly_recorded_or_not_recorded(self):
        self.assertEqual(R.session_role({"role": "conductor"}), "conductor")
        self.assertEqual(R.session_role({"role": "fork"}), "fork")
        self.assertEqual(R.session_role({"role": ""}), "not recorded")
        self.assertEqual(R.session_role({"agent": "conductor"}), "not recorded")
        self.assertEqual(R.session_role(None), "not recorded")

    def test_short_ids_disambiguate_shared_prefixes(self):
        a, b = "ses_12345678aaaa", "ses_12345678bbbb"
        ids = R.short_ids([a, b, "ses_unique999999"])
        self.assertEqual(ids[a], "ses_12345678a")
        self.assertEqual(ids[b], "ses_12345678b")
        self.assertEqual(ids["ses_unique999999"], "ses_unique99")

    def test_live_children_tracks_direct_active_parents_only(self):
        by_id = {
            S("p"): room_session(S("p")),
            S("c1"): room_session(S("c1"), parent=S("p")),
            S("c2"): room_session(S("c2"), parent=S("gone")),
            S("self"): room_session(S("self"), parent=S("self")),
        }
        kids = R.live_children(by_id, set(by_id))
        self.assertEqual(kids, {S("p"): {S("c1")}})


class Output(unittest.TestCase):
    def test_render_running_counts_running_vs_other_active_and_omits_managers(self):
        sessions = [
            room_session(S("m"), role="manager", label="Manager-Session-169"),
            room_session(S("r1"), shows="running", role="conductor", program="[ap:PROG01]", label="Lead"),
            room_session(
                S("w1"),
                shows="waiting on tool",
                role="worker",
                program="[ap:PROG01]",
                parent=S("r1"),
                socket="[ap:SOCK01]",
                label="Worker",
            ),
            room_session(S("s1"), shows="prompt open", role="helper", label="Standalone", oldest_refused="m1"),
        ]
        roots = {"[ap:PROG01]": {"name": "Real program"}}
        out = R.render_running(sessions, roots=roots, pools={S("r1"): "chatgpt:work", S("s1"): "not recorded"})
        self.assertIn("RUNNING · 1 running · 2 prompt-open/waiting · 2 groups", out)
        self.assertIn("1 open Manager session(s) omitted; their jobs remain eligible.", out)
        self.assertIn("Program [ap:PROG01] · Real program", out)
        self.assertIn("chatgpt:work", out)
        self.assertIn("+1 active child/helper", out)
        self.assertIn("socket [ap:SOCK01]", out)
        self.assertIn("! refused message pending", out)
        self.assertEqual(sum(line.startswith("  ") for line in out.splitlines()), 3)

    def test_only_active_manager_does_not_claim_server_is_empty(self):
        out = R.render_running([room_session(S("m"), role="manager", label="Manager-Session-169")])
        self.assertIn("No jobs running (Manager sessions omitted).", out)
        self.assertIn("1 open Manager session(s) omitted", out)
        self.assertNotIn("No sessions running.", out)

    def test_empty_running_and_notes_wording(self):
        self.assertIn("No sessions running.", R.render_running([]))
        with_notes = R.render_running([], notes=["partial source"])
        self.assertIn("No running sessions observed; unavailable sources may hide background work.", with_notes)
        self.assertIn("note: partial source", with_notes)

    def test_proxy_backoff_applies_only_to_opencode_and_whitespace_is_collapsed(self):
        a, b = "ses_12345678aaaa", "ses_12345678bbbb"
        sessions = [
            room_session(a, engine="opencode", shows="running", label="long\n\t\rtask " + "x" * 120),
            room_session(b, engine="claude", shows="running", model="anthropic/claude-opus-5-5", label="Claude"),
        ]
        proxy = {
            a: {"phase": "backoff", "attempt": 2, "max_retries": 10, "next_in_s": 4},
            b: {"phase": "backoff", "attempt": 2, "max_retries": 10, "next_in_s": 4},
        }
        out = R.render_running(sessions, proxy=proxy)
        self.assertIn("ses_12345678a", out)
        self.assertIn("ses_12345678b", out)
        self.assertEqual(out.count("proxy backoff"), 1)
        self.assertIn("openai/sol#high", out)

    def test_seat_number_fallback_when_label_absent_and_unlabelled_otherwise(self):
        sessions = [
            room_session(S("a"), label=None, seat_number=7),
            room_session(S("b"), label="", seat_number=None),
        ]
        out = R.render_running(sessions)
        self.assertIn("-007", out)
        self.assertIn("(unlabelled)", out)


class Reads:
    """Room-only collect_running and verify_running_roots checks."""

    __test__ = True

    def test_collect_running_filters_active_shows_and_resolves_parent_chain(self, monkeypatch):
        active = room_session(S("child"), shows="running", parent=S("parent"), program="[ap:PROG01]")
        waiting = room_session(S("wait"), shows="waiting (requires action)", engine="claude")
        idle = room_session(S("idle"), shows="idle")
        parent = room_session(S("parent"), shows="idle", role="conductor", parent=S("grandparent"))
        grandparent = room_session(S("grandparent"), shows="gone", role="manager")
        room = FakeRoom(
            [active, waiting, idle],
            sessions_by_id={S("parent"): parent, S("grandparent"): grandparent},
        )
        install_room(monkeypatch, lambda: room)
        forbid_native(monkeypatch)
        monkeypatch.setattr(R, "proxy_states", lambda: {"ok": True})

        data = asyncio.run(R.collect_running())
        assert "error" not in data
        assert [row["id"] for row in data["sessions"]] == sorted([S("child"), S("wait")])
        assert set(data["parents"]) == {S("parent"), S("grandparent")}
        assert room.session_calls == [(S("parent"), False), (S("grandparent"), False)]
        assert data["proxy"] == {"ok": True}
        assert data["empty"] is False
        assert data["exit"] == 0
        assert room.closed == 1

    def test_collect_running_skips_proxy_when_no_opencode_session_is_active(self, monkeypatch):
        cc = room_session("cc-11111111-1111-4111-8111-111111111111", engine="claude", shows="running")
        room = FakeRoom([cc])
        install_room(monkeypatch, lambda: room)
        forbid_native(monkeypatch)
        monkeypatch.setattr(R, "proxy_states", lambda: pytest.fail("proxy_states must not run without opencode"))

        data = asyncio.run(R.collect_running())
        assert "error" not in data
        assert data["proxy"] is None
        assert len(data["sessions"]) == 1

    def test_collect_running_unreadable_room_returns_error_not_empty(self, monkeypatch):
        install_open_error(monkeypatch, RuntimeError("no engine store at fixture"))
        forbid_native(monkeypatch)
        with pytest.raises(RuntimeError, match="no engine store"):
            asyncio.run(R.collect_running())

        room = FakeRoom([], open_error={"ok": False, "error": {"code": "store_unavailable", "message": "corrupt"}})
        install_room(monkeypatch, lambda: room)
        data = asyncio.run(R.collect_running())
        assert "not known" in data["error"] and "corrupt" in data["error"]
        assert data.get("empty") is not True
        assert room.closed == 1

    def test_collect_running_parent_not_found_tolerated_but_room_error_fails(self, monkeypatch):
        orphan = room_session(S("orphan"), shows="running", engine="claude", parent=S("missing"))
        room = FakeRoom([orphan], sessions_by_id={})
        install_room(monkeypatch, lambda: room)
        data = asyncio.run(R.collect_running())
        assert "error" not in data and data["parents"] == {}

        broken_parent = room_session(S("child"), shows="running", engine="claude", parent=S("badp"))
        room_err = FakeRoom(
            [broken_parent],
            sessions_by_id={S("badp"): {"ok": False, "error": {"code": "io_error", "message": "disk"}}},
        )
        install_room(monkeypatch, lambda: room_err)
        data_err = asyncio.run(R.collect_running())
        assert "not known" in data_err["error"] and "disk" in data_err["error"]

    def test_verify_running_roots_pages_caps_and_raises_on_room_error(self, monkeypatch):
        handles = [f"[ap:P{i:05d}]" for i in range(6)]
        room = FakeRoom(
            [],
            program_pages=[
                {"ok": True, "items": [{"id": handles[0]}, {"id": handles[1]}], "has_more": True, "next_cursor": "c1"},
                {
                    "ok": True,
                    "items": [{"id": h} for h in handles[2:]],
                    "has_more": False,
                    "next_cursor": None,
                },
            ],
            program_data={
                h: {"id": h, "title": f"Title {h}", "kind": "quick", "shows": "running", "lead": S("c")}
                for h in handles
            },
        )
        install_room(monkeypatch, lambda: room)
        facts, notes = asyncio.run(R.verify_running_roots(handles))
        assert sorted(facts) == handles[: R.ROOT_LIMIT]
        assert facts[handles[0]]["name"] == f"Title {handles[0]}"
        assert facts[handles[0]]["quick"] is True
        assert any("capped" in note for note in notes)
        assert room.closed == 1
        assert asyncio.run(R.verify_running_roots([])) == ({}, [])

        bad_room = FakeRoom([], program_pages=[{"ok": False, "error": "db locked"}])
        install_room(monkeypatch, lambda: bad_room)
        with pytest.raises(RuntimeError, match="Room.programs"):
            asyncio.run(R.verify_running_roots(["[ap:P00000]"]))

    def test_verify_programs_is_opt_in(self, monkeypatch):
        job = room_session(S("job"), shows="running", engine="claude", program="[ap:PROG01]")
        install_room(monkeypatch, lambda: FakeRoom([job]))
        forbid_native(monkeypatch)
        with patch.object(R, "verify_running_roots", new_callable=AsyncMock, return_value=({}, [])) as roots:
            asyncio.run(R.collect_running(verify_programs=False))
            roots.assert_not_awaited()
        install_room(monkeypatch, lambda: FakeRoom([job]))
        with patch.object(R, "verify_running_roots", new_callable=AsyncMock, return_value=({}, [])) as roots:
            asyncio.run(R.collect_running(verify_programs=True))
            roots.assert_awaited_once()
            assert roots.await_args.args[0] == ["[ap:PROG01]"]

    def test_running_pool_labels_and_run_running_output_and_exit_codes(self, monkeypatch):
        job = room_session(S("job"), shows="running", engine="claude", label="Working")
        install_room(monkeypatch, lambda: FakeRoom([job]))
        forbid_native(monkeypatch)
        monkeypatch.setattr(R, "running_pool_labels", lambda sessions: {S("job"): "claude:personal"})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = asyncio.run(R.run_running(no_workflowy=True))
        out = buf.getvalue()
        assert code == 0
        assert "RUNNING · 1 running · 0 prompt-open/waiting · 1 groups" in out
        assert "claude:personal" in out

        install_room(monkeypatch, lambda: FakeRoom([]))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = asyncio.run(R.run_running(no_workflowy=True))
        assert code == 0 and "No sessions running." in buf.getvalue()

        err_room = FakeRoom([], open_error={"ok": False, "error": {"code": "store_unavailable", "message": "corrupt"}})
        install_room(monkeypatch, lambda: err_room)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = asyncio.run(R.run_running(no_workflowy=True))
        out = buf.getvalue()
        assert code == 2
        assert "running sessions not known" in out
        assert "not a zero-running result" in out

    def test_global_inventory_pagination_and_deadline_preserve_oc_client(self):
        pages = [
            (200, {"data": [{"id": S(str(i))} for i in range(200)], "cursor": {"next": "next"}}),
            (200, {"data": [{"id": S("last")}], "cursor": {}}),
        ]
        with patch.object(C, "oc_raw", side_effect=pages) as raw, patch.object(C.time, "monotonic", return_value=10):
            result = C.oc_list("/api/session", timeout=4, deadline=13)
        assert len(result) == 201
        assert raw.call_args_list[0].args[1] == "/api/session?limit=200"
        assert raw.call_args_list[1].args[1] == "/api/session?cursor=next&limit=200"
        assert raw.call_args_list[0].args[3] == 3
        with patch.object(C.time, "monotonic", return_value=14), pytest.raises(TimeoutError):
            C.oc_list("/api/session", deadline=13)


class Parser(unittest.TestCase):
    def invoke(self, argv):
        seen = []

        async def run(args):
            seen.append(args)
            return 0

        async def no_pages(program, **kwargs):
            return []

        import oc_view_now

        with (
            patch.object(V, "run", run),
            patch.object(oc_view_now, "run_now", run),
            patch.object(V, "result_view_targets", no_pages),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as exit_exc,
        ):
            V.main(argv)
        return exit_exc.exception.code, seen

    def test_bare_and_running_shortcuts_and_explicit_successful_selectors(self):
        for argv in (["--running"], ["--running", "--no-modal"], ["--verify-programs"]):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 0)
            self.assertTrue(seen[0].running)
        for argv in ([], ["--no-workflowy"]):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 0)
            self.assertFalse(seen[0].running)
        for argv in (
            ["[ap:PROG01]"],
            ["--title", "Onboarding"],
            ["--sid", "ses_abc"],
            ["--recent", "5"],
            ["--r", "5"],
            ["[ap:PROG01]", "--full"],
            ["--sid", "child", "--workers", "all", "--no-workflowy"],
        ):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 0)
            self.assertFalse(seen[0].running)

    def test_running_rejects_selectors_or_detail_modal_options(self):
        for argv in (
            ["--running", "[ap:PROG01]"],
            ["--running", "--title", "x"],
            ["--running", "--sid", "x"],
            ["--running", "--recent", "1"],
            ["--full"],
            ["--running", "--lines=10"],
            ["--running", "--modal", "human"],
            ["--tags", "prog"],
            ["--workers", "all"],
        ):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 2)
            self.assertEqual(seen, [])
        for argv in (["--title", "x", "--verify-programs"], ["--verify-programs", "--no-workflowy"]):
            self.assertEqual(self.invoke(argv), (2, []))

    def test_running_branch_does_not_enter_normal_view(self):
        self.assertFalse(hasattr(V, "oc_sessions"))
        with patch.object(R, "run_running", new_callable=AsyncMock, return_value=0) as lean:
            code = asyncio.run(
                V.run(argparse.Namespace(running=True, no_workflowy=True, verify_programs=False, records=False, json=False))
            )
            self.assertEqual(code, 0)
        lean.assert_awaited_once_with(no_workflowy=True, verify_programs=False, room=None)


if __name__ == "__main__":
    unittest.main()
