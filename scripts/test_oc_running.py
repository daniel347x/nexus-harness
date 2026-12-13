"""Offline contracts for the lightweight boom; no live sessions or Workflowy writes."""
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
from engine.meta.rules import RunningOwners
import oc_client as C
import oc_running as R
import oc_view as V
import oc_view_now
from engine.meta.rules import ViewEntries


def S(name: str) -> str:
    """The canonical OpenCode session id for one logical test name (a bare id is not a session id)."""
    return name if name.startswith(("ses_", "cc-", "agy-")) else f"ses_{name}"


def session(sid, title="task", parent=None, md=None, agent="sol", directory="/somewhere"):
    return {"id": sid, "title": title, "parentID": parent, "metadata": md, "agent": agent,
            "model": {"providerID": "openai", "id": "sol", "variant": "high"},
            "location": {"directory": directory}}


def facts(*sids, quick=False, name="Example"):
    return {"validated": True, "registry": list(sids), "quick": quick, "name": name}


class Ownership(unittest.TestCase):
    def test_full_and_quick_registry_native_children_and_renamed_conductor(self):
        sessions = [session(S("full"), "renamed", agent="conductor"), session(S("child"), parent=S("full")),
                    session(S("nested"), parent=S("child")),
                    session(S("quick"), "[ap:QUICK1]-001 · Job", agent="conductor")]
        roots = {"[ap:FULL01]": facts(S("full")), "[ap:QUICK1]": facts(S("quick"), quick=True)}
        owners = RunningOwners(sessions, roots)
        self.assertEqual(owners.owner(S("nested")).identity, "[ap:FULL01]")
        self.assertIn("Program [ap:QUICK1]", owners.label(owners.owner(S("quick"))))
        self.assertEqual(owners.owner(S("full")).evidence, "registry")

    def test_manager_native_lead_and_top_level_helper_with_null_program(self):
        sessions = [session(S("manager"), "Manager-Session-169", agent="manager", md={"manager_session": "169"}),
                    session(S("lead"), "Investigate boom", parent=S("manager"), agent="manager-quick"),
                    session(S("helper"), md={"kind": "helper", "program": None, "socket": "[ap:SOCKET]",
                                             "parent_seat": S("lead")})]
        o = RunningOwners(sessions)
        self.assertEqual(o.owner(S("helper")).identity, S("manager"))
        self.assertEqual(o.label(o.owner(S("helper"))), "Manager-Session-169")
        self.assertEqual(o.candidates([S("helper")]), [])

    def test_gpt_manager_agent_is_a_manager_conversation_without_a_manager_title(self):
        sessions = [session(S("g"), "Untitled conversation", agent="manager-gpt"), session(S("lead"), parent=S("g"))]
        o = RunningOwners(sessions)
        self.assertTrue(o.is_manager_conversation(S("g")))
        self.assertEqual(o.owner(S("lead")).identity, S("g"))

    def test_manager_direct_fresh_and_fork_and_program_fork_precedence(self):
        sessions = [session(S("m"), "Manager-Session-169", agent="manager"),
                    session(S("fresh"), "▸ quick worker", md={"quick": True, "socket": "[ap:JOB123]",
                                                              "manager_session": "169"}),
                    session(S("fork"), "Manager-Session-169 ▸ quick fork", agent="manager",
                            md={"quick": True, "forked_from": S("m")}),
                    session(S("program"), md={"quick": True, "program": "[ap:QUICK1]",
                                              "forked_from": S("m")})]
        o = RunningOwners(sessions)
        self.assertEqual(o.owner(S("fresh")).kind, "manager-label")
        self.assertEqual(o.owner(S("fork")).identity, S("m"))
        self.assertEqual(o.owner(S("program")).kind, "program")
        self.assertEqual(o.owner(S("program")).problem, "")
        self.assertNotIn("[ap:JOB123]", o.candidates([S("fresh"), S("fork")]))

    def test_a_conductor_fork_is_neither_a_conductor_nor_a_manager_and_belongs_to_its_program(self):
        """A Conductor's native fork keeps the agent `conductor` (contract [ap:CCKOJZ] §9.4, U2): session_role reads its
        `kind: fork` label first; is_manager_session refuses it by its program/fork stamps whatever its agent; it is
        owned by its program, and its `▸` title stays out of CONDUCTOR_RE."""
        fork_md = {"kind": "fork", "fork_source": "conductor", "forked_from": S("c"), "conductor_sid": S("c"),
                   "conductor_id": S("c"), "conductor_n": 7, "program": "[ap:PROG01]", "program_core": "PROG01"}
        title = "[ap:PROG01]-007 ▸ 🍴 Conductor fork · [ap:RET001], [ap:RET002]"
        base = session(S("c"), "[ap:PROG01]-007 · Real name", agent="conductor",
                       md={"kind": "conductor", "program": "[ap:PROG01]", "conductor_n": 7})
        fork = session(S("f"), title, agent="conductor", md=fork_md)
        view = ViewEntries([base, fork])
        self.assertEqual(R.session_role(view, S("f"), fork), "fork")
        self.assertEqual(R.session_role(view, S("c"), base), "conductor")
        self.assertFalse(R.is_manager_session(fork))
        for agent in R.MANAGER_AGENTS:                                   # its stamps refuse it, not only its agent
            self.assertFalse(R.is_manager_session({**fork, "agent": agent}))
            self.assertFalse(R.is_manager_session({**fork, "agent": agent, "metadata": {"kind": "fork"}}))
        self.assertIsNone(R.CONDUCTOR_RE.match(title))
        owners = RunningOwners([base, fork])
        owner = owners.owner(S("f"))
        self.assertEqual((owner.kind, owner.identity, owner.problem), ("program", "[ap:PROG01]", ""))
        self.assertEqual(owners.program_names, {"[ap:PROG01]": "Real name"})

    def test_seat_helper_native_descendant_and_legacy_conductor_link(self):
        sessions = [session(S("c"), "[ap:PROG01]-002 · Work", agent="conductor",
                            md={"kind": "conductor", "program": "[ap:PROG01]", "conductor_n": 2}),
                    session(S("seat"), md={"program": "PROG01", "kind": "seat", "conductor_sid": S("c")}),
                    session(S("helper"), md={"kind": "helper", "parent_seat": S("seat")}),
                    session(S("nested"), parent=S("helper")), session(S("legacy"), md={"conductor": S("c")})]
        o = RunningOwners(sessions)
        self.assertTrue(all(o.owner(s["id"]).identity == "[ap:PROG01]" for s in sessions))
        self.assertIn("unverified", o.label(o.owner(S("nested"))))

    def test_unknown_directory_socket_and_arbitrary_title_ap_are_not_programs(self):
        sessions = [session(S("a"), "Read [ap:PROG01]", md={"socket": "[ap:SOCKET]"}, directory="/home/daniel347x"),
                    session(S("b"), "[ap:SOCKET] Task", directory="/manager-sessions"),
                    session(S("c"), "renamed conductor", agent="conductor")]
        o = RunningOwners(sessions)
        self.assertTrue(all(o.owner(s["id"]).kind == "unknown" for s in sessions))
        self.assertEqual(o.candidates([S("a"), S("b"), S("c")]), [])

    def test_cycles_orphans_bad_metadata_and_conflicts_remain_visible(self):
        sessions = [session(S("a"), parent=S("b")), session(S("b"), md={"parent_seat": S("a")}),
                    session(S("orphan"), parent=S("gone")), session(S("bad"), md=[1]),
                    session(S("badfields"), md={"parent_seat": [], "conductor_sid": {}, "program": {}}),
                    session(S("conflict"), "[ap:TITLE1]-001", md={"program": "OTHER1"})]
        roots = {"[ap:PROG01]": facts(S("conflict"))}
        o = RunningOwners(sessions, roots)
        self.assertIn("cycle", o.owner(S("a")).problem)
        self.assertIn("absent", o.owner(S("orphan")).problem)
        self.assertIn("malformed", o.owner(S("bad")).problem)
        self.assertEqual(o.owner(S("conflict")).identity, "[ap:PROG01]")
        self.assertIn("registry/metadata conflict", o.owner(S("conflict")).problem)
        out = R.render_running({s["id"]: {"type": "running"} for s in sessions}, sessions, roots)
        self.assertIn("6 active sessions", out)
        self.assertEqual(sum(line.startswith("  ") for line in out.splitlines()), 6)

    def test_conflicting_parents_and_duplicate_registry_do_not_guess(self):
        sessions = [session(S("a"), "Manager-Session-169", agent="manager", md={"manager_session": "169"}),
                    session(S("b"), "[ap:PROG01]-001", md={"program": "[ap:PROG01]", "kind": "conductor"}),
                    session(S("child"), parent=S("a"), md={"parent_seat": S("b")}), session(S("bound"))]
        o = RunningOwners(sessions, {"[ap:PROG01]": facts(S("bound")), "[ap:OTHER1]": facts(S("bound"))})
        self.assertEqual(o.owner(S("child")).kind, "unknown")
        self.assertIn("conflict", o.owner(S("child")).problem)
        self.assertEqual(o.owner(S("bound")).kind, "unknown")
        self.assertIn("conflicting registry", o.owner(S("bound")).problem)

    def test_idle_seat_metadata_can_identify_renamed_active_conductor_candidate(self):
        sessions = [session(S("c"), "Renamed", agent="conductor"),
                    session(S("idle"), md={"program": "PROG01", "conductor_sid": S("c")}),
                    session(S("irrelevant"), "[ap:OLD001]-001")]
        self.assertEqual(RunningOwners(sessions).candidates([S("c")]), ["[ap:PROG01]"])

    def test_title_only_heading_is_unknown_not_a_program(self):
        owners = RunningOwners([session(S("c"), "[ap:PROG01]-001 · A name")])
        self.assertEqual(owners.owner(S("c")).kind, "unknown")
        self.assertEqual(owners.label(owners.owner(S("c"))), "Unknown ownership")

    def test_verified_uuid_and_ap_alias_are_one_program_not_a_registry_conflict(self):
        uuid = "12345678-1234-1234-1234-123456789012"
        root = {**facts(S("c")), "canonical": "[ap:PROG01]"}
        sessions = [session(S("c"), "[ap:PROG01]-001 · Work"), session(S("seat"), md={"program": uuid})]
        o = RunningOwners(sessions, {uuid: root, "[ap:PROG01]": root})
        self.assertEqual(o.owner(S("seat")).identity, "[ap:PROG01]")
        self.assertEqual(o.owner(S("c")).problem, "")


class Output(unittest.TestCase):
    def test_idle_parent_and_both_active_do_not_duplicate_or_claim_waiting(self):
        sessions = [session(S("m"), "Manager-Session-169", agent="manager", md={"manager_session": "169"}),
                    session(S("child"), parent=S("m"))]
        one = R.render_running({S("child"): {"type": "running"}}, sessions)
        self.assertIn("1 active sessions", one)
        self.assertEqual(sum(line.startswith("  ") for line in one.splitlines()), 1)
        both = R.render_running({s["id"]: {"type": "running"} for s in sessions}, sessions)
        self.assertIn("1 active sessions", both)
        self.assertIn("1 active Manager conversation(s) omitted", both)
        self.assertEqual(sum(line.startswith("  ") for line in both.splitlines()), 1)
        self.assertIn("Manager-Session-169", both)  # provenance, not a conversation row
        self.assertNotIn("waiting", both)
        self.assertNotIn("generating", both)
        self.assertIn("openai/sol#high", both)

    def test_only_positive_manager_rows_filtered_jobs_programs_unknowns_retained(self):
        sessions = [session(S("m"), "Manager-Session-169", agent="manager"),
                    session(S("lead"), "Job", parent=S("m")),
                    session(S("helper"), md={"kind": "helper", "parent_seat": S("lead")}),
                    session(S("fork"), "Manager-Session-169 ▸ quick fork", agent="manager",
                            md={"quick": True, "kind": "seat", "forked_from": S("m")}),
                    session(S("bad"), "Manager-Session-170", md=[1]),
                    session(S("orphan"), parent=S("missing")), session(S("plain")),
                    session(S("c"), "Manager-Session-171", agent="conductor", md={"program": "PROG01"})]
        out = R.render_running({s["id"]: {} for s in sessions}, sessions)
        self.assertIn("7 active sessions", out)
        self.assertEqual(sum(line.startswith("  ") for line in out.splitlines()), 7)
        self.assertIn("+1 active child/helper", out)
        self.assertIn("malformed metadata", out)
        self.assertIn("Program [ap:PROG01]", out)
        for key in ("lead", "helper", "fork", "bad", "orphan", "plain", "c"):
            self.assertTrue(any(line.startswith("  " + S(key) + " ·") for line in out.splitlines()), key)

    def test_only_active_manager_does_not_claim_server_is_empty(self):
        out = R.render_running({S("m"): {}},
                               [session(S("m"), "Manager-Session-169", agent="manager")])
        self.assertIn("No jobs running", out)
        self.assertIn("1 active Manager conversation(s) omitted", out)
        self.assertNotIn("No sessions running", out)

    def test_unique_prefixes_raw_status_backoff_and_stale_proxy(self):
        a, b = "ses_12345678aaaa", "ses_12345678bbbb"
        active = {a: {"type": "running"}, b: {"type": "retry"}, S("missing"): {"type": "running"}}
        proxy = {a: {"phase": "backoff", "attempt": 2, "max_retries": 10, "next_in_s": 4},
                 b: {"phase": "resolved", "attempt": 9}}
        out = R.render_running(active, [session(a), session(b)], proxy=proxy)
        self.assertIn("ses_12345678a", out)
        self.assertIn("ses_12345678b", out)
        self.assertIn("retry", out)
        self.assertEqual(out.count("proxy backoff"), 1)
        self.assertIn("session details unavailable", out)
        self.assertEqual(sum(line.startswith("  ") for line in out.splitlines()), 3)

    def test_no_row_limit_terminal_injection_and_live_model_wins(self):
        sessions = [session(S(f"s{i}"), "long\n\x1btask " + "x" * 200, md={"model": "old/stale", "variant": "low"})
                    for i in range(40)]
        out = R.render_running({s["id"]: {} for s in sessions}, sessions)
        self.assertEqual(sum(line.startswith("  ") for line in out.splitlines()), 40)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("old/stale", out)
        self.assertIn("openai/sol#high", out)


class Lean(unittest.TestCase):
    def rows(self, lines):
        return [line.split(" · ")[0].strip() for line in lines[1:]]

    def test_shared_program_header_grammar_registry_metadata_title(self):
        title = RunningOwners([session(S("c"), "[ap:PROG01]-001 · A name", agent="conductor")])
        self.assertEqual(title.owner(S("c")).kind, "unknown")
        self.assertEqual(title.label(title.owner(S("c"))), "Unknown ownership")
        meta = RunningOwners([session(S("seat"), md={"program": "PROG01"})])
        self.assertEqual(meta.label(meta.owner(S("seat"))),
                         "Program [ap:PROG01] · name unavailable (metadata ownership; name unverified)")
        verified = RunningOwners([session(S("c"), "[ap:PROG01]-001 · A name", agent="conductor")],
                                 {"[ap:PROG01]": facts(S("c"), name="Real name")})
        self.assertEqual(verified.label(verified.owner(S("c"))), "Program [ap:PROG01] · Real name (registry verified)")

    def test_running_recent_and_named_share_one_program_header(self):
        sessions = [session(S("c"), "[ap:PROG01]-001 · A name", agent="conductor")]
        roots = {"[ap:PROG01]": facts(S("c"), name="Real name")}
        label = ViewEntries(sessions, roots).recent[0].label
        self.assertEqual(label, "Program [ap:PROG01] · Real name (registry verified)")
        self.assertIn(label, R.render_running({S("c"): {"type": "running"}}, sessions, roots))

    def test_render_running_groups_independent_manager_jobs_separately(self):
        sessions = [session(S("m"), "Manager-Session-169", agent="manager", md={"manager_session": "169"}),
                    session(S("j1"), "Job one", parent=S("m"), agent="manager-quick"),
                    session(S("j2"), "Job two", parent=S("m"), agent="manager-quick")]
        out = R.render_running({s["id"]: {"type": "running"} for s in sessions}, sessions)
        self.assertIn("2 active sessions", out)
        self.assertIn("1 active Manager conversation(s) omitted", out)
        self.assertTrue(any(line == "Quick job · Job one · under Manager-Session-169" for line in out.splitlines()))
        self.assertTrue(any(line == "Quick job · Job two · under Manager-Session-169" for line in out.splitlines()))
        self.assertNotIn(" · conversation", out)
        self.assertEqual(sum(line.startswith("  ") for line in out.splitlines()), 2)
        self.assertTrue(all(" running " in line for line in out.splitlines() if line.startswith("  ")))

    def test_running_short_ids_extend_across_the_whole_inventory(self):
        active, idle = "ses_12345678aaaa", "ses_12345678bbbb"
        out = R.render_running({active: {"type": "running"}}, [session(active), session(idle)])
        self.assertIn("  ses_12345678a ·", out)

    def test_running_with_inventory_absent_keeps_rows_with_unknown_headers(self):
        out = R.render_running({S("a"): {}, S("b"): {}}, [])
        self.assertIn("2 active sessions", out)
        self.assertEqual(sum(line.startswith("  ") for line in out.splitlines()), 2)
        self.assertEqual(sum(line.startswith("Session ") for line in out.splitlines()), 2)
        self.assertIn("ownership UNKNOWN", out)

    def test_active_warm_is_retained_but_not_a_recent_job(self):
        rows = [session(S("c"), "[ap:PROG01]-001", agent="conductor",
                        md={"program": "PROG01", "kind": "conductor"}),
                session(S("warm"), md={"program": "PROG01", "kind": "warm"})]
        out = R.render_running({S("c"): {}, S("warm"): {}}, rows)
        self.assertIn("2 active sessions", out)
        self.assertIn(f"  {S('warm')} ·", out)
        view = ViewEntries(rows)
        self.assertEqual([s["id"] for s in view.job_recent[0].members], [S("c")])
        self.assertIn(f"  {S('warm')} ·", R.render_running({S("warm"): {}}, rows[1:]))

    def test_lean_entry_recent_live_else_current_conductor_plus_two_workers(self):
        sessions = [session(S("c1"), "[ap:PROG01]-001 · A name", agent="conductor",
                            md={"program": "PROG01", "kind": "conductor", "conductor_n": 1}),
                    session(S("c2"), "[ap:PROG01]-002 · A name", agent="conductor",
                            md={"program": "PROG01", "kind": "conductor", "conductor_n": 2}),
                    *[session(S(f"w{i}"), parent=S("c2")) for i in range(4)]]
        newest = session(S("wx"), parent=S("c1"))
        newest["time"] = {"updated": 99}
        sessions.append(newest)
        view = ViewEntries(sessions)
        program = view.groups[("program", "[ap:PROG01]")]
        self.assertTrue(R.render_lean_entry(view, program, True, {})[0].startswith("Program [ap:PROG01]"))
        # No live session: the current conductor plus the entry's newest up to two workers
        # program-wide (wx sits under the older conductor c1).
        self.assertEqual(self.rows(R.render_lean_entry(view, program, True, {})), [S("c2"), S("wx"), S("w0")])
        self.assertEqual(self.rows(R.render_lean_entry(view, program, True, {S("w3"): "busy"})), [S("w3")])
        self.assertEqual(self.rows(R.render_lean_entry(
            view, program, True, {S("c2"): "busy", S("w0"): "busy", S("w3"): "busy"})),
            [S("c2"), S("w0"), S("w3")])
        running = R.render_lean_entry(view, program, True, {S("c2"): "running", S("w3"): "running"}, active_only=True)
        self.assertEqual(self.rows(running), [S("c2"), S("w3")])
        self.assertIn(" running ", running[1])
        unknown = R.render_lean_entry(view, program, False, {})
        self.assertEqual(self.rows(unknown), [S("c2"), S("wx"), S("w0")])
        self.assertIn(" UNKNOWN ", unknown[1])


def room_item(sid, *, phase="running", parent=None, program=None, model=None, provider=None,
              agent=None, account=None, context=None, kind=None, role=None, seat_role_id=None,
              socket=None, title="task", created=100.0, recency=2.0, manager_session=None,
              conductor_n=None, fork_source=None, lifetime_class=None):
    """One Room session projection (``_session_data``'s shape), the only row source collect_running may read."""
    return {"id": sid, "backend": "opencode", "program": program, "socket": socket, "parent": parent,
            "kind": kind, "role": role, "lifetime_class": lifetime_class, "state": "open", "phase": phase,
            "created": created, "recency": recency, "title": title, "model": model, "provider": provider,
            "agent": agent, "account": account, "context": context, "seat_role_id": seat_role_id,
            "manager_session": manager_session, "conductor_n": conductor_n, "fork_source": fork_source}


def room_page(items, *, coverage=None, stale=(), has_more=False, next_cursor=None, as_of=10.0,
              ok=True, error=None):
    return {"ok": ok, "items": list(items),
            "coverage": dict(coverage if coverage is not None else
                             {"store": "ok", "index": "ok", "opencode": "ok"}),
            "stale": list(stale), "has_more": has_more, "next_cursor": next_cursor,
            "as_of": as_of, "error": error}


class FakeRoom:
    """The narrow Room surface `collect_running` and `verify_running_roots` may use; every call is recorded."""

    def __init__(self, pages, *, parents=None, program_pages=None, program_data=None):
        self.pages = list(pages)
        self.parents = dict(parents or {})
        self.program_pages = list(program_pages or [])
        self.program_data = dict(program_data or {})
        self.sessions_calls = []
        self.parent_calls = []
        self.program_calls = []
        self.closed = 0
        self.store = SimpleNamespace(close=self.close)

    def close(self):
        self.closed += 1

    def sessions(self, **kwargs):
        self.sessions_calls.append(dict(kwargs))
        assert kwargs.get("running") is True, kwargs
        assert kwargs.get("limit") == 500, kwargs
        return self.pages.pop(0)

    def sessions_by_id(self, ids):
        self.parent_calls.append(list(ids))
        return {sid: self.parents[sid] for sid in ids if sid in self.parents}

    def programs(self, *, running=False, limit=100, cursor=None):
        self.program_calls.append({"running": running, "limit": limit, "cursor": cursor})
        return self.program_pages.pop(0)

    def program(self, handle, *, index_only=False):
        self.program_calls.append({"program": handle, "index_only": index_only})
        return {"ok": True, "data": self.program_data.get(handle) or {}}


def install_room(monkeypatch, factory):
    """Point every `Room.open()` in the code under test at the fixture room (a fresh one per call)."""
    from engine.room import Room
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, path=None: factory()))


def install_open_error(monkeypatch, error):
    from engine.room import Room

    def opening(cls, path=None):
        raise error

    monkeypatch.setattr(Room, "open", classmethod(opening))


def forbid_native(monkeypatch):
    """Every removed native inventory and host reader is a loud failure if the running path reaches it."""
    import oc_claude_view
    import oc_client
    import oc_view_now

    def forbidden(*args, **kwargs):
        raise AssertionError("a native running/account reader was called")

    for module, name in ((oc_client, "oc_get"), (oc_client, "oc_list"), (oc_client, "oc_running_shells"),
                         (oc_view_now, "db_sessions"), (oc_view_now, "agy_inventory"),
                         (oc_view_now, "room_inventory"),
                         (oc_claude_view, "inventory"), (oc_claude_view, "host_record")):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, forbidden)


class Reads:
    """The one Room-only running observation: every page, exact parent IDs, unknown coverage, no native scan."""

    __test__ = True

    def test_collect_running_drains_every_running_page_and_projects_typed_room_facts(self, monkeypatch):
        first = [room_item(S(f"r{i:04d}"), phase="running") for i in range(500)]
        hot = room_item(S("last"), phase="waiting", parent=S("idle"),
                        model={"id": "glm", "provider": "zai-coding-plan", "variant": "high"},
                        provider="zai-coding-plan", agent="quick-zai", account={"label": "main"},
                        seat_role_id="implementer", created=5.0, recency=2.5,
                        context={"state": "measured", "occupancy_tokens": 42})
        parent = room_item(S("idle"), phase="done", program="[ap:PROG01]", kind="conductor",
                           conductor_n=1, manager_session="169")
        room = FakeRoom([
            room_page(first, coverage={"store": "ok", "index": "fresh", "opencode": "ok", "claude": "ok"},
                      stale=["claude: last read 90 s ago"], has_more=True, next_cursor="c1", as_of=10.0),
            room_page([hot], coverage={"store": "ok", "index": "ok", "opencode": "ok", "claude": "stale"},
                      stale=["claude: stale"], as_of=20.0),
        ], parents={S("idle"): parent})
        install_room(monkeypatch, lambda: room)
        forbid_native(monkeypatch)
        monkeypatch.setattr(R, "proxy_states", lambda: {})
        data = asyncio.run(R.collect_running())
        assert "error" not in data
        assert len(data["active"]) == 501 and len(data["sessions"]) == 502 and data["empty"] is False
        assert data["active"][S("last")] == {"type": "bg-wait"}
        assert room.sessions_calls == [{"running": True, "limit": 500, "cursor": None},
                                       {"running": True, "limit": 500, "cursor": "c1"}]
        assert room.parent_calls == [[S("idle")]]
        assert S("idle") not in data["active"]
        rows = {row["id"]: row for row in data["sessions"]}
        idle = rows[S("idle")]
        assert idle["_room"]["program"] == "[ap:PROG01]" and idle["metadata"]["kind"] == "conductor"
        assert idle["metadata"]["manager_session"] == "169" and idle["metadata"]["conductor_n"] == 1
        hot_row = rows[S("last")]
        assert hot_row["_room"]["account"] == {"label": "main"}
        assert hot_row["_room"]["seat_role_id"] == "implementer"
        assert hot_row["_room"]["provider"] == "zai-coding-plan"
        assert hot_row["metadata"]["parent_seat"] == S("idle")
        assert data["coverage"] == {"store": "ok", "index": "ok", "opencode": "ok", "claude": "stale"}
        assert data["as_of"] == 20.0
        assert data["notes"] == ["claude: last read 90 s ago", "claude: stale"]
        assert data["exit"] == 2 and data["proxy"] == {}
        assert room.closed == 1

    def test_collect_running_missing_or_repeated_cursor_is_unknown_not_a_partial_success(self, monkeypatch):
        first = room_item(S("a"))
        second = room_item(S("b"))
        cases = {
            "missing": [room_page([first], has_more=True, next_cursor=None)],
            "unchanged": [room_page([first], has_more=True, next_cursor="c1"),
                          room_page([second], has_more=True, next_cursor="c1")],
        }
        for why, pages in cases.items():
            room = FakeRoom(pages)
            install_room(monkeypatch, lambda room=room: room)
            forbid_native(monkeypatch)
            data = asyncio.run(R.collect_running())
            assert "UNKNOWN" in data["error"], why
            assert "continuation" in data["error"], why
            assert data.get("empty") is not True, why
            assert room.closed == 1, why

    def test_collect_running_unknown_store_or_index_coverage_is_an_error(self, monkeypatch):
        for source in ("store", "index"):
            coverage = {"store": "ok", "index": "ok", source: "stale"}
            room = FakeRoom([room_page([room_item(S("a"))], coverage=coverage)])
            install_room(monkeypatch, lambda room=room: room)
            forbid_native(monkeypatch)
            data = asyncio.run(R.collect_running())
            assert "UNKNOWN" in data["error"]
            assert f"{source}: stale" in data["error"]
            assert data.get("empty") is not True
            assert room.closed == 1

    def test_collect_running_unreadable_room_is_unknown_not_zero_running(self, monkeypatch):
        install_open_error(monkeypatch, RuntimeError("no engine store at fixture"))
        forbid_native(monkeypatch)
        data = asyncio.run(R.collect_running())
        assert "UNKNOWN" in data["error"] and "no engine store" in data["error"]
        assert data.get("empty") is not True
        room = FakeRoom([room_page([], ok=False, error={"code": "unknown_coverage",
                                                        "message": "the keeper's index is absent"})])
        install_room(monkeypatch, lambda: room)
        data = asyncio.run(R.collect_running())
        assert "UNKNOWN" in data["error"] and "index is absent" in data["error"]
        assert data.get("empty") is not True and room.closed == 1

    def test_the_running_path_never_calls_a_native_reader(self, monkeypatch):
        forbid_native(monkeypatch)
        room = FakeRoom([room_page([room_item(S("one"), phase="running")])])
        install_room(monkeypatch, lambda: room)
        monkeypatch.setattr(R, "proxy_states", lambda: {})
        data = asyncio.run(R.collect_running())
        assert [row["id"] for row in data["sessions"]] == [S("one")]
        assert data["active"] == {S("one"): {"type": "busy"}}

    def test_idle_parents_name_active_jobs_without_becoming_active(self, monkeypatch):
        job = room_item(S("job"), phase="running", parent=S("m"))
        manager = room_item(S("m"), phase="done", agent="manager", manager_session="169")
        room = FakeRoom([room_page([job])], parents={S("m"): manager})
        install_room(monkeypatch, lambda: room)
        forbid_native(monkeypatch)
        monkeypatch.setattr(R, "proxy_states", lambda: {})
        data = asyncio.run(R.collect_running())
        assert set(data["active"]) == {S("job")}
        assert room.parent_calls == [[S("m")]]
        owner = data["inventory"].owners.owner(S("job"))
        assert (owner.kind, owner.identity) == ("manager", S("m"))
        assert data["inventory"].owners.is_manager_conversation(S("m")) is True
        out = R.render_running(data["active"], data["sessions"], data["roots"], data["proxy"], data["notes"])
        assert "1 active sessions" in out
        assert any(line.startswith(f"  {S('job')} ·") for line in out.splitlines())

    def test_verify_running_roots_reads_running_programs_and_tenures_room_only(self, monkeypatch):
        room = FakeRoom([], program_pages=[{
            "ok": True, "items": [{"program": "[ap:PROG01]"}, {"program": "[ap:OTHER]"}],
            "has_more": False, "next_cursor": None}],
            program_data={"[ap:PROG01]": {"name": "Real", "program": "[ap:PROG01]", "kind": "quick",
                                          "tenures": [{"session": S("t1")}, {"session": None}]}})
        install_room(monkeypatch, lambda: room)
        facts, notes = asyncio.run(R.verify_running_roots(["[ap:PROG01]", "[ap:OTHER]"]))
        assert facts == {"[ap:PROG01]": {"validated": True, "name": "Real", "canonical": "[ap:PROG01]",
                                         "quick": True, "registry_rows": [], "registry": [S("t1")]}}
        assert notes == []
        assert room.program_calls[0] == {"running": True, "limit": 100, "cursor": None}
        assert {"program": "[ap:PROG01]", "index_only": True} in room.program_calls
        assert room.closed == 1

    def test_verify_running_roots_caps_and_never_guesses_an_unreadable_room(self, monkeypatch):
        handles = [f"[ap:P{i:05}]" for i in range(7)]
        room = FakeRoom([], program_pages=[{"ok": True, "items": [{"program": handle} for handle in handles],
                                            "has_more": False, "next_cursor": None}],
                        program_data={handle: {"name": handle, "program": handle, "tenures": []}
                                      for handle in handles})
        install_room(monkeypatch, lambda: room)
        facts, notes = asyncio.run(R.verify_running_roots(handles))
        assert sorted(facts) == handles[:R.ROOT_LIMIT]
        assert any("capped" in note for note in notes)
        install_open_error(monkeypatch, RuntimeError("no engine store at fixture"))
        facts, notes = asyncio.run(R.verify_running_roots(["[ap:PROG01]"]))
        assert facts == {}
        assert notes and "unverified" in notes[0]
        assert asyncio.run(R.verify_running_roots([])) == ({}, [])

    def test_verify_programs_is_opt_in_and_uses_the_room_verifier(self, monkeypatch):
        job = room_item(S("job"), phase="running", program="[ap:PROG01]")
        install_room(monkeypatch, lambda: FakeRoom([room_page([job])]))
        forbid_native(monkeypatch)
        monkeypatch.setattr(R, "proxy_states", lambda: {})
        with patch.object(R, "verify_running_roots", new_callable=AsyncMock, return_value=({}, [])) as roots:
            asyncio.run(R.collect_running(no_workflowy=True, verify_programs=True))
            roots.assert_not_awaited()                    # --no-workflowy skips the optional verification
        with patch.object(R, "verify_running_roots", new_callable=AsyncMock, return_value=({}, [])) as roots:
            asyncio.run(R.collect_running(verify_programs=False))
            roots.assert_not_awaited()                    # opt-in only
        install_room(monkeypatch, lambda: FakeRoom([room_page([job])]))
        with patch.object(R, "verify_running_roots", new_callable=AsyncMock, return_value=({}, [])) as roots:
            asyncio.run(R.collect_running(verify_programs=True))
            roots.assert_awaited_once_with(["[ap:PROG01]"])

    def test_run_running_prints_the_room_observation_and_its_exit(self, monkeypatch):
        job = room_item(S("job"), phase="running", title="Working")
        install_room(monkeypatch, lambda: FakeRoom([room_page([job])]))
        forbid_native(monkeypatch)
        monkeypatch.setattr(R, "proxy_states", lambda: {})
        monkeypatch.setattr(R, "running_pool_labels", lambda sessions: {})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = asyncio.run(R.run_running(no_workflowy=True))
        out = buf.getvalue()
        assert code == 0
        assert "1 active sessions" in out
        assert any(line.startswith(f"  {S('job')} · busy") for line in out.splitlines())
        install_room(monkeypatch, lambda: FakeRoom([room_page([])]))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = asyncio.run(R.run_running(no_workflowy=True))
        assert code == 0 and "No sessions running" in buf.getvalue()

    def test_run_running_unknown_room_is_never_a_zero_running_claim(self, monkeypatch):
        install_open_error(monkeypatch, RuntimeError("no engine store at fixture"))
        forbid_native(monkeypatch)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = asyncio.run(R.run_running(no_workflowy=True))
        out = buf.getvalue()
        assert code == 2
        assert "running sessions UNKNOWN" in out
        assert "not a zero-running result" in out

    def test_proxy_unavailable_is_optional_and_single_batch_request(self):
        with patch.object(R.urllib.request, "urlopen", side_effect=TimeoutError()) as opening:
            assert R.proxy_states()["observation"]["coverage"] == ["proxy_unavailable"]
        assert opening.call_count == 1
        assert opening.call_args.args[0].endswith("/_proxy/status")

    def test_global_inventory_pagination_and_deadline_preserve_legacy_calls(self):
        pages = [(200, {"data": [session(str(i)) for i in range(200)], "cursor": {"next": "next"}}),
                 (200, {"data": [session("last")], "cursor": {}})]
        with patch.object(C, "oc_raw", side_effect=pages) as raw, patch.object(C.time, "monotonic", return_value=10):
            result = C.oc_list("/api/session", timeout=4, deadline=13)
        assert len(result) == 201
        assert raw.call_args_list[0].args[1] == "/api/session?limit=200"
        assert raw.call_args_list[1].args[1] == "/api/session?cursor=next&limit=200"
        assert raw.call_args_list[0].args[3] == 3
        with patch.object(C.time, "monotonic", return_value=14), pytest.raises(TimeoutError):
            C.oc_list("/api/session", deadline=13)
        with patch.object(C, "oc_raw", return_value=(200, {"data": []})) as raw:
            assert C.oc_list("/api/session", timeout=120) == []
        assert raw.call_args.args[3] == 120


class Parser(unittest.TestCase):
    def invoke(self, argv):
        seen = []
        async def run(args):
            seen.append(args)
            return 0
        async def no_pages(program, **kwargs):
            return []                                    # the fork-page probe is not this parser's subject
        import oc_view_now
        with patch.object(V, "run", run), patch.object(oc_view_now, "run_now", run), \
                patch.object(V, "result_view_targets", no_pages), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit:
            V.main(argv)
        return exit.exception.code, seen

    def test_bare_and_running_shortcuts_and_explicit_successful_selectors(self):
        for argv in (["--running"], ["--running", "--no-modal"], ["--verify-programs"]):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 0)
            self.assertTrue(seen[0].running)
        for argv in ([], ["--no-workflowy"]):  # bare is the NOW view (oc_view_now.run_now), not --running
            code, seen = self.invoke(argv)
            self.assertEqual(code, 0)
            self.assertFalse(seen[0].running)
        for argv in (["[ap:PROG01]"], ["--title", "Onboarding"], ["--sid", "ses_abc"], ["--recent", "5"], ["--r", "5"],
                     ["[ap:PROG01]", "--full"], ["--sid", "child", "--workers", "all", "--no-workflowy"]):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 0)
            self.assertFalse(seen[0].running)

    def test_running_rejects_selectors_or_detail_modal_options(self):
        for argv in (["--running", "[ap:PROG01]"], ["--running", "--title", "x"], ["--running", "--sid", "x"],
                     ["--running", "--recent", "1"], ["--full"], ["--running", "--lines=10"],
                     ["--running", "--modal", "human"], ["--tags", "prog"], ["--workers", "all"]):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 2)
            self.assertEqual(seen, [])
        # --verify-programs requires running mode (a non-running selector is used so the program-page probe
        # outside this guard is not what answers).
        for argv in (["--title", "x", "--verify-programs"], ["--verify-programs", "--no-workflowy"]):
            self.assertEqual(self.invoke(argv), (2, []))

    def test_running_branch_does_not_enter_normal_view(self):
        with patch.object(R, "run_running", new_callable=AsyncMock, return_value=0) as lean, \
             patch.object(V, "oc_sessions", side_effect=AssertionError("normal view entered")):
            self.assertEqual(asyncio.run(V.run(argparse.Namespace(running=True, no_workflowy=True, verify_programs=False))), 0)
        lean.assert_awaited_once_with(no_workflowy=True, verify_programs=False)


if __name__ == "__main__":
    unittest.main()
