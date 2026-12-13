"""Offline contracts for `view --running --json` and the running pool column; no live server or model call."""
import asyncio
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_running as R
import oc_running_accounts as A
import oc_view as V
from engine.meta.rules import ViewEntries

CC = "cc-11111111-1111-4111-8111-111111111111"
AGY = "agy-11111111-1111-4111-8111-111111111111"


def S(name: str) -> str:
    """The canonical OpenCode session id for one logical test name (a bare id is not a session id)."""
    return name if name.startswith(("ses_", "cc-", "agy-")) else f"ses_{name}"


def session(sid, title="task", parent=None, md=None, **room):
    """One presenter row: Room's typed facts under `_room`, with the display identity beside it."""
    facts = {"id": sid, **{key: value for key, value in room.items() if value is not None}}
    return {"id": sid, "title": title, "parentID": parent, "metadata": md, "_room": facts,
            "agent": facts.get("agent"), "model": facts.get("model")}


def pool(sid, model_provider, chatgpt=None, labels=None):
    return A.session_pool(session(S(sid), provider=model_provider, model={"id": "m"}), chatgpt, labels)


class Pools(unittest.TestCase):
    def test_plan_families_bare_providers_and_unknowns(self):
        labels = {"kimi": "main", "zai": "main", "grok": "main"}
        self.assertEqual(pool("s1", "kimi-code-plan-global", labels=labels), ("kimi:main", False))
        self.assertEqual(pool("s2", "zai-coding-plan", labels=labels), ("zai:main", False))
        self.assertEqual(pool("s3", "xai", labels=labels), ("grok:main", False))
        self.assertEqual(pool("s4", "openrouter", labels=labels), ("openrouter", False))
        self.assertEqual(pool("s5", "opencode-go", labels=labels), ("go", False))
        # An unmapped provider, and a plan family whose registry label is unknown, stay null.
        self.assertEqual(pool("s6", "google", labels=labels), (None, False))
        self.assertEqual(pool("s7", "zai-coding-plan", labels={}), (None, False))
        self.assertEqual(pool("s8", None, labels=labels), (None, False))

    def test_chatgpt_follows_the_active_account_even_when_the_label_is_unknown(self):
        self.assertEqual(pool("s9", "openai", chatgpt="work"), ("chatgpt:work", True))
        self.assertEqual(pool("s10", "openai", chatgpt=None), (None, True))

    def test_claude_and_neon_logins_are_the_supplied_room_account_only(self):
        """No host record, no selector fallback: the Room-projected account label is the whole custody."""
        import oc_claude_view
        with patch.object(oc_claude_view, "host_record",
                          side_effect=AssertionError("a host record lookup is forbidden")), \
             patch.object(oc_claude_view, "inventory",
                          side_effect=AssertionError("a host inventory read is forbidden")):
            self.assertEqual(A.session_pool(session(CC, backend="claude", account={"label": "personal"},
                                                    model={"providerID": "anthropic"})),
                             ("claude:personal", False))
            self.assertEqual(A.session_pool(session(CC, backend="claude", model={"providerID": "anthropic"})),
                             (None, False))
            self.assertEqual(A.session_pool(session(AGY, backend="antigravity", account={"label": "ultra"})),
                             ("neon:ultra", False))
            self.assertEqual(A.session_pool(session(AGY, backend="antigravity")), (None, False))
            # The `_room` block alone carries the same custody when no display field repeats it.
            nested = {"id": CC, "_room": {"account": {"label": "work"}, "provider": "anthropic"}}
            self.assertEqual(A.session_pool(nested), ("claude:work", False))

    def test_opencode_anthropic_session_is_never_a_guessed_max_login(self):
        self.assertEqual(pool("ses_x", "anthropic"), (None, False))

    def test_string_model_prefix_counts_as_provider(self):
        row = session(S("s"), model="openrouter/deepseek/v4")
        self.assertEqual(A.session_pool(row), ("openrouter", False))

    def test_metadata_model_is_the_fallback(self):
        row = session(S("s"), md={"model": {"providerID": "zai-coding-plan", "id": "glm"}})
        self.assertEqual(A.session_pool(row, None, {"zai": "main"}), ("zai:main", False))


class Context(unittest.TestCase):
    def test_plan_labels_read_registry_enabled_accounts(self):
        fake = type("R", (), {"accounts": [type("Ac", (), {"provider": "zai", "label": "main", "enabled": True})(),
                                           type("Ac", (), {"provider": "kimi", "label": "second", "enabled": False})()]})()
        with patch("oc_subscriptions.load", lambda path=None: fake):
            self.assertEqual(A.plan_labels(), {"zai": "main"})

    def test_unreadable_registry_is_unknown_labels(self):
        import oc_subscriptions
        with patch.object(oc_subscriptions, "load", side_effect=oc_subscriptions.RegistryError("bad")):
            self.assertIsNone(A.plan_labels())

    def test_chatgpt_active_label_carries_its_errors(self):
        with patch("chatgpt_accounts.load_registry", lambda path=None: {}), \
             patch("chatgpt_accounts.opencode_active", lambda get=None, timeout=10:
                   {"known": True, "credential_id": "c1", "credential_label": "Work acct"}), \
             patch("chatgpt_accounts.active_binding", lambda registry, active:
                   {"known": True, "credential_id": "c1", "label": "work"}):
            self.assertEqual(A.chatgpt_active_label(), ("work", None))
        with patch("chatgpt_accounts.load_registry", lambda path=None: {}), \
             patch("chatgpt_accounts.opencode_active", lambda get=None, timeout=10:
                   {"known": False, "detail": "OpenCode unavailable"}), \
             patch("chatgpt_accounts.active_binding", lambda registry, active:
                   {"known": False, "detail": "OpenCode unavailable"}):
            label, error = A.chatgpt_active_label()
            self.assertIsNone(label)
            self.assertIn("unavailable", error or "")

    def test_resolve_pool_context_carries_errors_not_exceptions(self):
        with patch.object(A, "chatgpt_active_label", lambda get=None: (None, "boom")), \
             patch.object(A, "plan_labels", lambda path=None: None):
            context = A.resolve_pool_context()
            self.assertEqual(context["chatgpt_error"], "boom")
            self.assertIn("registry unreadable", context["labels_error"])
            self.assertEqual(context["plan_labels"], {})


class Envelope(unittest.TestCase):
    def envelope(self, active, sessions, *, notes=(), labels=None, chatgpt="work", default_label="personal"):
        inventory = ViewEntries(sessions)
        context = {"chatgpt_active": chatgpt, "chatgpt_error": None, "plan_labels": labels or {}, "labels_error": None}
        with patch.object(A, "claude_default_label", lambda: default_label):
            return A.build_running_json(inventory, active, notes=notes, context=context,
                                        now_ms=1_700_000_000_000)

    def test_managers_are_included_counted_and_flagged(self):
        manager = session(CC, "Manager-Session-169", agent="manager", backend="claude",
                          account={"label": "personal"}, model={"id": "claude", "providerID": "anthropic"})
        sessions = [manager, session(S("job"), parent=CC),
                    session(S("w"), md={"program": "PROG01"}, provider="zai-coding-plan",
                            model={"id": "glm", "provider": "zai-coding-plan"})]
        wire = self.envelope({CC: {}, S("job"): {}, S("w"): {"type": "running"}}, sessions, labels={"zai": "main"})
        rows = {r["sid"]: r for r in wire["sessions"]}
        self.assertEqual(wire["managers_active"], 1)
        self.assertTrue(rows[CC]["manager"] and rows[CC]["role"] == "manager")
        self.assertEqual(rows[CC]["pool"], "claude:personal")
        self.assertEqual(rows[S("w")]["pool"], "zai:main")
        self.assertIsNone(rows[S("job")]["pool"])
        self.assertIn("claude:personal", wire["accounts"])
        self.assertEqual(wire["accounts"]["zai:main"], {"session": [S("w")]})
        self.assertEqual(wire["accounts"]["claude:personal"], {"manager": [CC]})

    def test_accounts_block_groups_by_seat_role_and_stays_sorted(self):
        sessions = [session(S(f"z{i}"), md={"program": "PROG01"}, provider="zai-coding-plan",
                            model={"id": "glm", "provider": "zai-coding-plan"}) for i in range(3)]
        wire = self.envelope({s["id"]: {} for s in sessions}, sessions, labels={"zai": "main"})
        self.assertEqual(wire["accounts"], {"zai:main": {"session": [S("z0"), S("z1"), S("z2")]}})

    def test_room_seat_role_timestamps_and_measured_context_without_a_usage_ledger(self):
        opencode = session(S("w"), provider="openai", model={"id": "gpt"}, seat_role_id="helper",
                           agent="quick-helper", created=10.0, recency=20.0,
                           context={"state": "measured", "occupancy_tokens": 7000})
        claude = session(CC, backend="claude", account={"label": "work"},
                         model={"id": "claude", "providerID": "anthropic"},
                         context={"state": "measured", "occupancy_tokens": 8000})
        wire = self.envelope({S("w"): {}, CC: {}}, [opencode, claude])
        rows = {r["sid"]: r for r in wire["sessions"]}
        row = rows[S("w")]
        self.assertEqual(row["pool"], "chatgpt:work")
        self.assertTrue(row["follows_active"])
        self.assertEqual(row["seat_role"], "helper")          # Room's typed seat role
        self.assertEqual(row["agent"], "quick-helper")        # Room's typed agent, never a ledger value
        self.assertEqual(row["started_at"], 10_000)            # Room's created epoch ms on the wire
        self.assertEqual(row["recency"], 20.0)                 # Room's recency seconds, never a fictitious last call
        self.assertNotIn("last_call_at", row)
        self.assertNotIn("context_tokens", row)                # OpenCode has no Room context witness
        self.assertEqual(rows[CC]["context_tokens"], 8000)     # a measured non-OpenCode reading is retained
        self.assertFalse(any("usage database" in note for note in wire["notes"]))
        self.assertEqual(wire["status"], "ok")

    def test_unknown_sources_are_notes_and_partial_never_guesses(self):
        sessions = [session(S("g"), provider="google", model={"id": "x"})]
        wire = self.envelope({S("g"): {}}, sessions, notes=("claude host unavailable; Claude sessions UNKNOWN",))
        self.assertEqual(wire["status"], "partial")
        self.assertIn("claude host unavailable", " ".join(wire["notes"]))
        self.assertIsNone(wire["sessions"][0]["pool"])
        self.assertEqual(wire["accounts"], {})
        clean = self.envelope({S("g"): {}}, sessions)
        self.assertEqual(clean["status"], "ok")
        self.assertEqual(clean["notes"], [])

    def test_missing_model_provider_and_agent_stay_absent_not_enriched(self):
        bare = {"id": S("bare"), "title": "bare", "parentID": None, "metadata": None}
        wire = self.envelope({S("bare"): {}}, [bare])
        row = wire["sessions"][0]
        self.assertIsNone(row["model"])
        self.assertIsNone(row["provider"])
        self.assertIsNone(row["agent"])
        self.assertIsNone(row["pool"])
        for absent in ("started_at", "recency", "seat_role", "last_call_at", "context_tokens"):
            self.assertNotIn(absent, row)

    def test_only_active_sessions_are_projected(self):
        live = session(S("live"), provider="zai-coding-plan", model={"id": "glm"})
        idle = session(S("idle"), provider="zai-coding-plan", model={"id": "glm"})
        wire = self.envelope({S("live"): {}}, [live, idle], labels={"zai": "main"})
        self.assertEqual([row["sid"] for row in wire["sessions"]], [S("live")])
        self.assertEqual(wire["accounts"], {"zai:main": {"session": [S("live")]}})

    def test_program_owner_parent_and_minimal_unknown_rows(self):
        sessions = [session(S("c"), "[ap:PROG01]-001 · Work", agent="conductor",
                            md={"program": "[ap:PROG01]", "kind": "conductor", "conductor_n": 1}),
                    session(S("k"), parent=S("c"))]
        wire = self.envelope({S("c"): {"type": "busy"}, S("k"): {}, S("ghost"): {}}, sessions)
        rows = {r["sid"]: r for r in wire["sessions"]}
        self.assertEqual(rows[S("c")]["owner_kind"], "program")
        self.assertEqual(rows[S("c")]["owner_evidence"], "metadata")
        self.assertEqual(rows[S("c")]["role"], "conductor")
        self.assertEqual(rows[S("k")]["parent"], S("c"))
        self.assertEqual(rows[S("k")]["role"], "worker")
        minimal = rows[S("ghost")]
        self.assertEqual(minimal["status"], "active")
        self.assertIsNone(minimal["model"])
        self.assertIsNone(minimal["provider"])
        self.assertIsNone(minimal["agent"])
        self.assertIsNone(minimal["pool"])

    def test_envelope_carries_selection_scalars(self):
        sessions = [session(S("w"), provider="opencode-go", model={"id": "dsk", "provider": "opencode-go"})]
        wire = self.envelope({S("w"): {}}, sessions, default_label="work")
        self.assertEqual(wire["claude_default_for_new_work"], "work")
        self.assertEqual(wire["chatgpt_active"], "work")
        self.assertEqual(wire["schemaVersion"], 1)
        self.assertEqual(wire["mode"], "running")
        self.assertEqual(wire["asOf"], 1_700_000_000_000)
        self.assertIsNone(wire["error"])

    def test_error_envelope_claims_nothing(self):
        wire = A.error_envelope("status UNKNOWN at http://x: timeout", now_ms=5)
        self.assertEqual(wire["status"], "error")
        self.assertEqual(wire["sessions"], [])
        self.assertEqual(wire["accounts"], {})
        self.assertEqual(wire["error"], "status UNKNOWN at http://x: timeout")


class Wiring(unittest.TestCase):
    def data(self, sessions):
        return {"active": {s["id"]: {"type": "running"} for s in sessions}, "sessions": sessions,
                "inventory": ViewEntries(sessions), "roots": {}, "proxy": None, "notes": [],
                "empty": not sessions, "exit": 0}

    def test_run_running_json_prints_one_envelope_and_exits_zero(self):
        sessions = [session(S("w"), provider="zai-coding-plan", model={"id": "glm", "provider": "zai-coding-plan"})]
        with patch.object(R, "collect_running", new_callable=AsyncMock, return_value=self.data(sessions)), \
             patch.object(A, "resolve_pool_context",
                          lambda get=None: {"chatgpt_active": "work", "chatgpt_error": None,
                                            "plan_labels": {"zai": "main"}, "labels_error": None}), \
             patch.object(A, "claude_default_label", lambda: "personal"), \
             contextlib.redirect_stdout(io.StringIO()) as buf:
            code = asyncio.run(R.run_running_json())
        wire = json.loads(buf.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(wire["status"], "ok")
        self.assertEqual(wire["sessions"][0]["pool"], "zai:main")
        self.assertEqual(wire["accounts"], {"zai:main": {"session": [S("w")]}})

    def test_unreadable_active_list_is_an_error_envelope_and_exit_two(self):
        with patch.object(R, "collect_running", new_callable=AsyncMock,
                          return_value={"error": "status UNKNOWN at x: timeout"}), \
             contextlib.redirect_stdout(io.StringIO()) as buf:
            code = asyncio.run(R.run_running_json())
        self.assertEqual(code, 2)
        wire = json.loads(buf.getvalue())
        self.assertEqual(wire["status"], "error")
        self.assertIn("UNKNOWN", wire["error"])
        self.assertEqual(wire["sessions"], [])

    def test_text_rows_carry_the_pool_beside_the_model_and_recent_stays_without(self):
        sessions = [session(S("c"), "[ap:PROG01]-001", agent="conductor",
                            md={"program": "[ap:PROG01]", "kind": "conductor", "conductor_n": 1},
                            model={"providerID": "openai", "id": "sol", "variant": "high"}),
                    session(S("w"), parent=S("c"), provider="google", model={"providerID": "google", "id": "x"})]
        out = R.render_running({s["id"]: {"type": "running"} for s in sessions}, sessions,
                               pools={S("c"): "claude:personal", S("w"): "pool ?"})
        self.assertIn("openai/sol#high · claude:personal", out)
        self.assertIn("pool ?", out)
        plain = R.render_running({s["id"]: {"type": "running"} for s in sessions}, sessions)
        self.assertNotIn("pool ?", plain)
        view = ViewEntries(sessions)
        self.assertNotIn("claude:personal", "\n".join(R.render_lean_entry(view, view.groups[("program", "[ap:PROG01]")],
                                                                         True, {})))

    def test_running_pool_labels_compose_the_display_column(self):
        sessions = [session(S("z"), provider="zai-coding-plan", model={"providerID": "zai-coding-plan", "id": "glm"}),
                    session(S("g"), provider="google", model={"providerID": "google", "id": "x"}),
                    session(S("o"), provider="openai", model={"providerID": "openai", "id": "gpt"})]
        with patch.object(A, "chatgpt_active_label", lambda get=None: ("work", None)), \
             patch.object(A, "plan_labels", lambda path=None: {"zai": "main"}):
            labels = R.running_pool_labels(sessions)
        self.assertEqual(labels, {S("z"): "zai:main", S("g"): "pool ?", S("o"): "chatgpt:work"})

    def test_running_pool_labels_survive_a_failed_derivation(self):
        with patch.object(A, "chatgpt_active_label", side_effect=RuntimeError("down")), \
             patch.object(A, "plan_labels", side_effect=RuntimeError("down")):
            self.assertEqual(R.running_pool_labels([session(S("z"))]), {})


def test_running_json_arguments_reach_the_json_entry_point(monkeypatch):
    calls = {}

    async def fake(no_workflowy=False, verify_programs=False):
        calls["kwargs"] = (no_workflowy, verify_programs)
        return 0

    monkeypatch.setattr(R, "run_running_json", fake)
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "--running"])
    assert raised.value.code == 0
    assert calls["kwargs"] == (False, False)
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "--running", "--verify-programs"])
    assert raised.value.code == 0
    assert calls["kwargs"] == (False, True)
    with pytest.raises(SystemExit) as rejected:
        V.main(["--json", "--running", "--records"])
    assert rejected.value.code == 2
