"""Offline contracts for `view --running --json` and the running pool column; no live server or model call."""
import asyncio
import contextlib
import io
import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_claude_view
import oc_client
import oc_running as R
import oc_running_accounts as A
import oc_view as V
import usage_db_store as Store
from engine.meta.rules import ViewEntries


def session(sid, title="task", parent=None, md=None, agent="sol", model="default"):
    return {"id": sid, "title": title, "parentID": parent, "metadata": md, "agent": agent,
            "model": {"providerID": "openai", "id": "sol", "variant": "high"} if model == "default" else model,
            "location": {"directory": "/somewhere"}}


def pool(sid, model_provider, lookup=None, chatgpt=None, labels=None):
    return A.session_pool(session(sid, model={"providerID": model_provider, "id": "m"}),
                          lookup or (lambda _sid: None), chatgpt, labels)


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

    def test_claude_login_is_the_host_records_word_only(self):
        lookup = {"cc-a": {"account": {"label": "personal"}}, "cc-b": {"account": {}}, "cc-c": None}
        self.assertEqual(A.session_pool({"id": "cc-a", "model": {"providerID": "anthropic", "id": "m"}},
                                        lookup.get), ("claude:personal", False))
        for sid in ("cc-b", "cc-d"):
            self.assertEqual(A.session_pool({"id": sid, "model": {"providerID": "anthropic", "id": "m"}},
                                            lookup.get), (None, False))

    def test_opencode_anthropic_session_is_never_a_guessed_max_login(self):
        self.assertEqual(pool("ses_x", "anthropic"), (None, False))

    def test_string_model_prefix_counts_as_provider(self):
        self.assertEqual(A.session_pool({"id": "s", "model": "openrouter/deepseek/v4"},
                                        lambda _s: None), ("openrouter", False))

    def test_metadata_model_is_the_fallback(self):
        s = {"id": "s", "metadata": {"model": {"providerID": "zai-coding-plan", "id": "glm"}}}
        self.assertEqual(A.session_pool(s, lambda _s: None, None, {"zai": "main"}), ("zai:main", False))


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


class UsageFacts(unittest.TestCase):
    def build(self, tmp_path):
        db = Store.connect(tmp_path / "usage.sqlite")
        Store.upsert_session(db, {"id": "ses_w", "seat_role": "implementer", "agent": "quick-glm", "provider": "zai-coding-plan",
                                  "first_call": 1000.0, "last_call": 2000.0})
        Store.upsert_session(db, {"id": "ses_c", "agent": "conductor-agent", "first_call": 100.0, "last_call": 150.0})
        Store.upsert_call(db, {"id": "r1", "session_id": "ses_w", "timestamp": 1500.0, "context_tokens": 9000})
        Store.upsert_call(db, {"id": "r2", "session_id": "ses_w", "timestamp": 1800.0, "context_tokens": 42000})
        db.commit()
        db.close()
        return str(tmp_path / "usage.sqlite")

    def test_fields_come_only_where_the_database_has_them(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            db = self.build(Path(tmp))
            facts, note, degraded = A.usage_facts({"ses_w", "ses_c"}, db=db)
            self.assertIsNone(note)
            self.assertFalse(degraded)
            self.assertEqual(facts["ses_w"], {"seat_role": "implementer", "agent": "quick-glm",
                                              "started_at": 1000.0, "last_call_at": 2000.0, "context_tokens": 42000})
            self.assertEqual(facts["ses_c"], {"agent": "conductor-agent", "started_at": 100.0, "last_call_at": 150.0})
            self.assertNotIn("seat_role", facts["ses_c"])
            facts, note, degraded = A.usage_facts({"ses_absent"}, db=db)
            self.assertEqual(facts, {})
            self.assertFalse(degraded)
            self.assertIn("no rows for the running sessions", note)

    def test_missing_database_is_a_note_never_manufactured_fields(self):
        facts, note, degraded = A.usage_facts({"ses_w"}, db="/nonexistent/usage.sqlite")
        self.assertEqual(facts, {})
        self.assertTrue(degraded)
        self.assertIn("usage database unavailable", note)
        self.assertEqual(A.usage_facts(set())[:2], ({}, None))

    def test_query_failure_is_a_note(self):
        with patch.object(A.sqlite3, "connect", side_effect=sqlite3.OperationalError("locked")):
            facts, note, degraded = A.usage_facts({"ses_w"})
            self.assertEqual(facts, {})
            self.assertTrue(degraded)
            self.assertIn("unavailable", note)


class Envelope(unittest.TestCase):
    def envelope(self, active, sessions, *, notes=(), labels=None, chatgpt="work", db=None, records=None):
        oc_claude_view._records.clear()
        oc_claude_view._records.update(records or {})
        inventory = ViewEntries(sessions)
        context = {"chatgpt_active": chatgpt, "chatgpt_error": None, "plan_labels": labels or {}, "labels_error": None}
        return A.build_running_json(inventory, active, notes=notes, context=context, db=db, now_ms=1_700_000_000_000)

    def test_managers_are_included_counted_and_flagged(self):
        manager = session("m", "Manager-Session-169", agent="manager")
        manager["backend"] = "claude"                     # session_of always marks the host's sessions
        sessions = [manager, session("job", parent="m", model=None),
                    session("w", md={"program": "PROG01"}, model={"providerID": "zai-coding-plan", "id": "glm"})]
        wire = self.envelope({"m": {}, "job": {}, "w": {"type": "running"}}, sessions,
                             labels={"zai": "main"},
                             records={"m": {"account": {"label": "personal"}}})
        rows = {r["sid"]: r for r in wire["sessions"]}
        self.assertEqual(wire["managers_active"], 1)
        self.assertTrue(rows["m"]["manager"] and rows["m"]["role"] == "manager")
        self.assertEqual(rows["m"]["pool"], "claude:personal")
        self.assertEqual(rows["w"]["pool"], "zai:main")
        self.assertIsNone(rows["job"]["pool"])
        self.assertIn("claude:personal", wire["accounts"])
        self.assertEqual(wire["accounts"]["zai:main"], {"session": ["w"]})
        self.assertEqual(wire["accounts"]["claude:personal"], {"manager": ["m"]})

    def test_accounts_block_groups_by_seat_role_and_stays_sorted(self):
        sessions = [session(f"z{i}", md={"program": "PROG01"}, model={"providerID": "zai-coding-plan", "id": "glm"})
                    for i in range(3)]
        wire = self.envelope({s["id"]: {} for s in sessions}, sessions, labels={"zai": "main"})
        self.assertEqual(wire["accounts"], {"zai:main": {"session": ["z0", "z1", "z2"]}})

    def test_usage_fields_and_seat_role_preference(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            store = Store.connect(Path(tmp) / "u.sqlite")
            Store.upsert_session(store, {"id": "w", "seat_role": "helper", "agent": "db-agent",
                                         "first_call": 10.0, "last_call": 20.0})
            Store.upsert_call(store, {"id": "r", "session_id": "w", "timestamp": 15.0, "context_tokens": 7000})
            store.commit()
            store.close()
            sessions = [session("w", md={"seat_role": "quick-helper"},
                                model={"providerID": "openai", "id": "gpt"})]
            wire = self.envelope({"w": {}}, sessions, db=str(Path(tmp) / "u.sqlite"))
            row = wire["sessions"][0]
            self.assertEqual(row["pool"], "chatgpt:work")
            self.assertTrue(row["follows_active"])
            self.assertEqual(row["seat_role"], "quick-helper")   # the session's own word wins over the database's
            self.assertEqual(row["agent"], "sol")                # the live session's agent, not the database's
            self.assertEqual(row["started_at"], 10_000)          # epoch ms on the wire
            self.assertEqual(row["last_call_at"], 20_000)
            self.assertEqual(row["context_tokens"], 7000)
            self.assertFalse(any("usage database" in note for note in wire["notes"]))

    def test_unknown_sources_are_notes_and_partial_never_guesses(self):
        sessions = [session("g", model={"providerID": "google", "id": "x"})]
        wire = self.envelope({"g": {}}, sessions, notes=("claude host unavailable; Claude sessions UNKNOWN",))
        self.assertEqual(wire["status"], "partial")
        self.assertIn("claude host unavailable", " ".join(wire["notes"]))
        self.assertIsNone(wire["sessions"][0]["pool"])
        self.assertEqual(wire["accounts"], {})
        clean = self.envelope({"g": {}}, sessions)
        self.assertEqual(clean["status"], "ok")
        self.assertTrue(any("no rows for the running sessions" in note for note in clean["notes"]))

    def test_unreadable_usage_database_degrades_the_envelope(self):
        sessions = [session("g", model={"providerID": "google", "id": "x"})]
        wire = self.envelope({"g": {}}, sessions, db="/nonexistent/usage.sqlite")
        self.assertEqual(wire["status"], "partial")
        self.assertTrue(any("usage database unavailable" in note for note in wire["notes"]))

    def test_program_owner_parent_and_minimal_unknown_rows(self):
        sessions = [session("c", "[ap:PROG01]-001 · Work", agent="conductor",
                            md={"program": "[ap:PROG01]", "kind": "conductor", "conductor_n": 1}),
                    session("k", parent="c")]
        wire = self.envelope({"c": {"type": "busy"}, "k": {}, "ghost": {}}, sessions)
        rows = {r["sid"]: r for r in wire["sessions"]}
        self.assertEqual(rows["c"]["owner_kind"], "program")
        self.assertEqual(rows["c"]["owner_evidence"], "metadata")
        self.assertEqual(rows["c"]["role"], "conductor")
        self.assertEqual(rows["k"]["parent"], "c")
        self.assertEqual(rows["k"]["role"], "worker")
        minimal = rows["ghost"]
        self.assertEqual(minimal["status"], "active")
        self.assertIsNone(minimal["model"])
        self.assertIsNone(minimal["pool"])

    def test_envelope_carries_selection_scalars(self):
        sessions = [session("w", model={"providerID": "opencode-go", "id": "dsk"})]
        with patch.object(A, "claude_default_label", lambda: "work"):
            wire = self.envelope({"w": {}}, sessions)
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
        sessions = [session("w", model={"providerID": "zai-coding-plan", "id": "glm"})]
        with patch.object(R, "collect_running", new_callable=AsyncMock, return_value=self.data(sessions)), \
             patch.object(A, "resolve_pool_context",
                          lambda get=None: {"chatgpt_active": "work", "chatgpt_error": None,
                                            "plan_labels": {"zai": "main"}, "labels_error": None}), \
             patch.object(A, "usage_facts", lambda sids, db=None: ({}, None, False)), \
             patch.object(A, "claude_default_label", lambda: "personal"), \
             contextlib.redirect_stdout(io.StringIO()) as buf:
            code = asyncio.run(R.run_running_json())
        wire = json.loads(buf.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(wire["status"], "ok")
        self.assertEqual(wire["sessions"][0]["pool"], "zai:main")
        self.assertEqual(wire["accounts"], {"zai:main": {"session": ["w"]}})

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
        sessions = [session("c", "[ap:PROG01]-001", agent="conductor",
                            md={"program": "[ap:PROG01]", "kind": "conductor", "conductor_n": 1}),
                    session("w", parent="c", model={"providerID": "google", "id": "x"})]
        out = R.render_running({s["id"]: {"type": "running"} for s in sessions}, sessions,
                               pools={"c": "claude:personal", "w": "pool ?"})
        self.assertIn("openai/sol#high · claude:personal", out)
        self.assertIn("pool ?", out)
        plain = R.render_running({s["id"]: {"type": "running"} for s in sessions}, sessions)
        self.assertNotIn("pool ?", plain)
        view = ViewEntries(sessions)
        self.assertNotIn("claude:personal", "\n".join(R.render_lean_entry(view, view.groups[("program", "[ap:PROG01]")],
                                                                         True, {})))

    def test_running_pool_labels_compose_the_display_column(self):
        sessions = [session("z", model={"providerID": "zai-coding-plan", "id": "glm"}),
                    session("g", model={"providerID": "google", "id": "x"}),
                    session("o", model={"providerID": "openai", "id": "gpt"})]
        with patch.object(A, "chatgpt_active_label", lambda get=None: ("work", None)), \
             patch.object(A, "plan_labels", lambda path=None: {"zai": "main"}):
            labels = R.running_pool_labels(sessions)
        self.assertEqual(labels, {"z": "zai:main", "g": "pool ?", "o": "chatgpt:work"})

    def test_running_pool_labels_survive_a_failed_derivation(self):
        with patch.object(A, "chatgpt_active_label", side_effect=RuntimeError("down")), \
             patch.object(A, "plan_labels", side_effect=RuntimeError("down")):
            self.assertEqual(R.running_pool_labels([session("z")]), {})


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


@pytest.fixture
def shell_running_world(monkeypatch):
    """Keep the real collector and both projections, with only their external sources replaced."""
    import oc_meta
    import oc_view_now
    from test_oc_running import running_meta_opener
    sessions = [session("ses_wait", "[ap:PROG01]-189 · Work", agent="conductor")]
    monkeypatch.setattr(oc_meta, "open_meta", running_meta_opener({}, sessions))
    monkeypatch.setattr(R, "oc_get", lambda path, timeout: {})
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda: {"ses_wait": [{"id": "sh_wait"}]})
    monkeypatch.setattr(oc_view_now, "db_sessions", lambda *a: list(sessions))
    monkeypatch.setattr(oc_claude_view, "inventory", lambda: {"ok": True, "sessions": [], "status": {}, "note": ""})
    monkeypatch.setattr(oc_view_now, "agy_inventory",
                        lambda **k: {"status": "ok", "sessions": [], "status_map": {}, "note": ""})
    monkeypatch.setattr(R, "proxy_states", lambda: {})
    monkeypatch.setattr(R, "running_pool_labels", lambda sessions: {})
    monkeypatch.setattr(A, "resolve_pool_context", lambda: {"chatgpt_active": "work", "plan_labels": {}})
    monkeypatch.setattr(A, "usage_facts", lambda sids, db=None: ({}, None, False))
    monkeypatch.setattr(A, "claude_default_label", lambda: "personal")
    return sessions


@pytest.mark.parametrize("machine", [False, True])
def test_idle_opencode_shell_owner_is_listed_as_running_bg_wait(shell_running_world, monkeypatch, capsys, machine):
    calls = []
    monkeypatch.setattr(oc_client, "oc_running_shells",
                        lambda: calls.append("shells") or {"ses_wait": [{"id": "sh_wait"}]})
    run = R.run_running_json if machine else R.run_running
    assert asyncio.run(run()) == 0
    out = capsys.readouterr().out
    if machine:
        wire = json.loads(out)
        assert wire["status"] == "ok" and wire["sessions"][0]["sid"] == "ses_wait"
        assert wire["sessions"][0]["status"] == "bg-wait"
    else:
        assert "1 active sessions" in out and "ses_wait ·" in out and "bg-wait" in out
    assert calls == ["shells"]


def test_running_own_shell_does_not_overwrite_an_active_turn(shell_running_world, monkeypatch):
    import oc_meta
    from test_oc_running import running_meta_opener
    monkeypatch.setattr(R, "oc_get", lambda path, timeout: {"ses_wait": {"type": "retry"}})
    monkeypatch.setattr(oc_meta, "open_meta", running_meta_opener(
        {"ses_wait": {"type": "retry"}}, shell_running_world))
    data = asyncio.run(R.collect_running())
    assert data["active"] == {"ses_wait": {"type": "recovering"}}


@pytest.mark.parametrize("machine", [False, True])
def test_running_unreadable_shell_registry_is_a_note_not_an_empty_success(shell_running_world, monkeypatch, capsys, machine):
    def unavailable():
        raise TimeoutError("fixture shell registry timeout")
    monkeypatch.setattr(oc_client, "oc_running_shells", unavailable)
    run = R.run_running_json if machine else R.run_running
    assert asyncio.run(run()) == 2
    out = capsys.readouterr().out
    if machine:
        wire = json.loads(out)
        assert wire["status"] == "partial" and wire["sessions"] == []
        assert any("shell registry unreadable" in note and "UNKNOWN" in note for note in wire["notes"])
    else:
        assert "shell registry unreadable" in out and "UNKNOWN" in out
        assert "No sessions running." not in out and "No running sessions observed" in out
    assert "bg-wait" not in out
