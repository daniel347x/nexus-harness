"""Offline contracts for `view --running --json` and `oc_running_accounts.py` (D2 Room-only)."""
from __future__ import annotations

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
import oc_running as R  # noqa: E402
import oc_running_accounts as A  # noqa: E402
import oc_view as V  # noqa: E402

CC = "cc-11111111-1111-4111-8111-111111111111"
AGY = "agy-11111111-1111-4111-8111-111111111111"


def S(name: str) -> str:
    """Canonical OpenCode session id for one logical test name."""
    return name if name.startswith(("ses_", "cc-", "agy-")) else f"ses_{name}"


def session(
    sid: str,
    *,
    engine: str = "opencode",
    shows: str = "running",
    process: str = "alive",
    role: str | None = "worker",
    program: str | None = None,
    parent: str | None = None,
    socket: str | None = None,
    label: str | None = "task",
    model: object = None,
    provider: str | None = None,
    login: str | None = None,
    pool: str | None = None,
    started_at: float | None = None,
    context_tokens: int | None = None,
    context_window: int | None = None,
) -> dict:
    """One Room session row shaped like `Room.open_sessions()`."""
    row: dict = {
        "id": sid,
        "engine": engine,
        "shows": shows,
        "process": process,
        "role": role,
        "program": program,
        "parent": parent,
        "socket": socket,
        "label": label,
        "model": model,
        "provider": provider,
        "login": login,
        "pool": pool,
        "started_at": started_at,
        "context_tokens": context_tokens,
        "context_window": context_window,
    }
    return row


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
        # An unmapped provider, and a plan family whose registry label is absent, stay null.
        self.assertEqual(pool("s6", "google", labels=labels), (None, False))
        self.assertEqual(pool("s7", "zai-coding-plan", labels={}), (None, False))
        self.assertEqual(pool("s8", None, labels=labels), (None, False))

    def test_chatgpt_follows_the_active_account_even_when_the_label_is_unknown(self):
        self.assertEqual(pool("s9", "openai", chatgpt="work"), ("chatgpt:work", True))
        self.assertEqual(pool("s10", "openai", chatgpt=None), (None, True))

    def test_claude_and_neon_logins_are_the_supplied_room_login_only(self):
        """No host record, no selector fallback: Room's `login` column is the whole custody."""
        import oc_claude_view

        self.assertFalse(hasattr(oc_claude_view, "host_record"))
        self.assertFalse(hasattr(oc_claude_view, "inventory"))
        self.assertEqual(
            A.session_pool(session(CC, engine="claude", login="personal", model={"providerID": "anthropic"})),
            ("claude:personal", False),
        )
        self.assertEqual(
            A.session_pool(session(CC, engine="claude", login=None, model={"providerID": "anthropic"})),
            (None, False),
        )
        self.assertEqual(
            A.session_pool(session(AGY, engine="antigravity", login="ultra")),
            ("neon:ultra", False),
        )
        self.assertEqual(A.session_pool(session(AGY, engine="antigravity", login=None)), (None, False))

    def test_explicit_room_pool_and_string_model_prefix(self):
        self.assertEqual(A.session_pool(session(S("p"), pool="go")), ("go", False))
        self.assertEqual(A.session_pool(session(S("s"), model="openrouter/deepseek/v4")), ("openrouter", False))

    def test_opencode_anthropic_session_is_never_a_guessed_max_login(self):
        self.assertEqual(pool("ses_x", "anthropic"), (None, False))


class Context(unittest.TestCase):
    def test_plan_labels_read_registry_enabled_accounts(self):
        fake = type(
            "R",
            (),
            {
                "accounts": [
                    type("Ac", (), {"provider": "zai", "label": "main", "enabled": True})(),
                    type("Ac", (), {"provider": "kimi", "label": "second", "enabled": False})(),
                ]
            },
        )()
        with patch("oc_subscriptions.load", lambda path=None: fake):
            self.assertEqual(A.plan_labels(), {"zai": "main"})

    def test_unreadable_registry_propagates_loudly(self):
        import oc_subscriptions

        with patch.object(oc_subscriptions, "load", side_effect=oc_subscriptions.RegistryError("bad")):
            with self.assertRaises(oc_subscriptions.RegistryError):
                A.plan_labels()

    def test_chatgpt_active_label_carries_its_errors(self):
        with (
            patch("chatgpt_accounts.load_registry", lambda path=None: {}),
            patch(
                "chatgpt_accounts.opencode_active",
                lambda get=None: {"known": True, "credential_id": "c1", "credential_label": "Work acct"},
            ),
            patch(
                "chatgpt_accounts.active_binding",
                lambda registry, active: {"known": True, "credential_id": "c1", "label": "work"},
            ),
        ):
            self.assertEqual(A.chatgpt_active_label(), ("work", None))
        with (
            patch("chatgpt_accounts.load_registry", lambda path=None: {}),
            patch(
                "chatgpt_accounts.opencode_active",
                lambda get=None: {"known": False, "detail": "OpenCode unavailable"},
            ),
            patch(
                "chatgpt_accounts.active_binding",
                lambda registry, active: {"known": False, "detail": "OpenCode unavailable"},
            ),
        ):
            label, error = A.chatgpt_active_label()
            self.assertIsNone(label)
            self.assertIn("unavailable", error or "")

    def test_resolve_pool_context_carries_errors_not_exceptions(self):
        with (
            patch.object(A, "chatgpt_active_label", lambda get=None: (None, "boom")),
            patch.object(A, "plan_labels", side_effect=RuntimeError("registry broken")),
        ):
            context = A.resolve_pool_context()
            self.assertEqual(context["chatgpt_error"], "boom")
            self.assertIn("subscriptions_unreadable", context["labels_error"])
            self.assertEqual(context["plan_labels"], {})


class Envelope(unittest.TestCase):
    def envelope(self, sessions, *, notes=(), labels=None, chatgpt="work"):
        context = {
            "chatgpt_active": chatgpt,
            "chatgpt_error": None,
            "plan_labels": labels or {},
            "labels_error": None,
        }
        return A.build_running_json(sessions, notes=notes, context=context, now_ms=1_700_000_000_000)

    def test_managers_are_included_counted_and_flagged(self):
        manager = session(
            CC,
            engine="claude",
            role="manager",
            login="personal",
            label="Manager-Session-169",
            model={"id": "claude", "providerID": "anthropic"},
        )
        sessions = [
            manager,
            session(S("job"), role="helper", parent=CC),
            session(
                S("w"),
                role="worker",
                program="[ap:PROG01]",
                provider="zai-coding-plan",
                model={"id": "glm", "provider": "zai-coding-plan"},
            ),
        ]
        wire = self.envelope(sessions, labels={"zai": "main"})
        rows = {r["sid"]: r for r in wire["sessions"]}
        self.assertEqual(wire["managers_active"], 1)
        self.assertTrue(rows[CC]["manager"] and rows[CC]["role"] == "manager")
        self.assertEqual(rows[CC]["pool"], "claude:personal")
        self.assertEqual(rows[CC]["login"], "personal")
        self.assertEqual(rows[S("w")]["pool"], "zai:main")
        self.assertEqual(rows[S("w")]["program"], "[ap:PROG01]")
        self.assertIsNone(rows[S("job")]["pool"])
        self.assertEqual(wire["accounts"]["zai:main"], {"worker": [S("w")]})
        self.assertEqual(wire["accounts"]["claude:personal"], {"manager": [CC]})

    def test_accounts_block_groups_by_role_and_stays_sorted(self):
        sessions = [
            session(
                S(f"z{i}"),
                role="worker",
                program="[ap:PROG01]",
                provider="zai-coding-plan",
                model={"id": "glm", "provider": "zai-coding-plan"},
            )
            for i in range(3)
        ]
        wire = self.envelope(sessions, labels={"zai": "main"})
        self.assertEqual(wire["accounts"], {"zai:main": {"worker": [S("z0"), S("z1"), S("z2")]}})

    def test_room_timestamps_and_context_fields(self):
        opencode = session(
            S("w"),
            provider="openai",
            model={"id": "gpt"},
            role="helper",
            started_at=10.0,
            context_tokens=7000,
            context_window=200000,
        )
        claude = session(
            CC,
            engine="claude",
            login="work",
            model={"id": "claude", "providerID": "anthropic"},
            context_tokens=8000,
        )
        wire = self.envelope([opencode, claude])
        rows = {r["sid"]: r for r in wire["sessions"]}
        row = rows[S("w")]
        self.assertEqual(row["pool"], "chatgpt:work")
        self.assertTrue(row["follows_active"])
        self.assertEqual(row["role"], "helper")
        self.assertEqual(row["started_at"], 10_000)
        self.assertEqual(row["context_tokens"], 7000)
        self.assertEqual(row["context_window"], 200000)
        self.assertEqual(rows[CC]["context_tokens"], 8000)
        self.assertEqual(wire["status"], "ok")

    def test_unknown_sources_are_notes_and_partial_never_guesses(self):
        sessions = [session(S("g"), provider="google", model={"id": "x"})]
        wire = self.envelope(sessions, notes=("claude host unavailable; Claude sessions not known",))
        self.assertEqual(wire["status"], "partial")
        self.assertIn("claude host unavailable", " ".join(wire["notes"]))
        self.assertIsNone(wire["sessions"][0]["pool"])
        self.assertEqual(wire["accounts"], {})
        clean = self.envelope(sessions)
        self.assertEqual(clean["status"], "ok")
        self.assertEqual(clean["notes"], [])

    def test_missing_fields_stay_not_recorded_or_null(self):
        bare = {"id": S("bare")}
        wire = self.envelope([bare])
        row = wire["sessions"][0]
        self.assertEqual(row["engine"], "not recorded")
        self.assertEqual(row["role"], "not recorded")
        self.assertEqual(row["login"], "not recorded")
        self.assertEqual(row["shows"], "not known")
        self.assertIsNone(row["model"])
        self.assertIsNone(row["provider"])
        self.assertIsNone(row["pool"])
        for absent in ("started_at", "context_tokens", "context_window", "program", "parent", "socket"):
            self.assertNotIn(absent, row)

    def test_envelope_carries_selection_scalars_and_error_envelope_claims_nothing(self):
        sessions = [session(S("w"), provider="opencode-go", model={"id": "dsk", "provider": "opencode-go"})]
        wire = self.envelope(sessions, chatgpt="work")
        self.assertEqual(wire["chatgpt_active"], "work")
        self.assertEqual(wire["schemaVersion"], 1)
        self.assertEqual(wire["mode"], "running")
        self.assertEqual(wire["asOf"], 1_700_000_000_000)
        self.assertIsNone(wire["error"])

        err = A.error_envelope("running sessions not known: timeout", now_ms=5)
        self.assertEqual(err["status"], "error")
        self.assertEqual(err["sessions"], [])
        self.assertEqual(err["accounts"], {})
        self.assertEqual(err["error"], "running sessions not known: timeout")


class Wiring(unittest.TestCase):
    def data(self, sessions):
        return {
            "sessions": sessions,
            "parents": {},
            "roots": {},
            "proxy": None,
            "notes": [],
            "empty": not sessions,
            "exit": 0,
        }

    def test_run_running_json_prints_one_envelope_and_exits_zero(self):
        sessions = [
            session(
                S("w"),
                role="worker",
                provider="zai-coding-plan",
                model={"id": "glm", "provider": "zai-coding-plan"},
            )
        ]
        with (
            patch.object(R, "collect_running", new_callable=AsyncMock, return_value=self.data(sessions)),
            patch.object(
                A,
                "resolve_pool_context",
                lambda get=None: {
                    "chatgpt_active": "work",
                    "chatgpt_error": None,
                    "plan_labels": {"zai": "main"},
                    "labels_error": None,
                },
            ),
            contextlib.redirect_stdout(io.StringIO()) as buf,
        ):
            code = asyncio.run(R.run_running_json())
        wire = json.loads(buf.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(wire["status"], "ok")
        self.assertEqual(wire["sessions"][0]["pool"], "zai:main")
        self.assertEqual(wire["accounts"], {"zai:main": {"worker": [S("w")]}})

    def test_unreadable_active_list_is_an_error_envelope_and_exit_two(self):
        with (
            patch.object(
                R,
                "collect_running",
                new_callable=AsyncMock,
                return_value={"error": "running sessions not known: timeout"},
            ),
            contextlib.redirect_stdout(io.StringIO()) as buf,
        ):
            code = asyncio.run(R.run_running_json())
        self.assertEqual(code, 2)
        wire = json.loads(buf.getvalue())
        self.assertEqual(wire["status"], "error")
        self.assertIn("not known", wire["error"])
        self.assertEqual(wire["sessions"], [])

    def test_text_rows_carry_pool_beside_model_and_running_pool_labels_propagates_errors(self):
        sessions = [
            session(
                S("c"),
                role="conductor",
                program="[ap:PROG01]",
                model={"providerID": "openai", "id": "sol", "variant": "high"},
            ),
            session(S("w"), role="worker", program="[ap:PROG01]", parent=S("c"), provider="google"),
        ]
        out = R.render_running(sessions, pools={S("c"): "claude:personal", S("w"): "not recorded"})
        self.assertIn("openai/sol#high · claude:personal", out)
        self.assertIn("not recorded", out)

        ctx = {
            "chatgpt_active": "work",
            "chatgpt_error": None,
            "plan_labels": {"zai": "main"},
            "labels_error": None,
        }
        s_rows = [
            session(S("z"), provider="zai-coding-plan", model={"providerID": "zai-coding-plan", "id": "glm"}),
            session(S("g"), provider="google", model={"providerID": "google", "id": "x"}),
            session(S("o"), provider="openai", model={"providerID": "openai", "id": "gpt"}),
        ]
        labels = R.running_pool_labels(s_rows, context=ctx)
        self.assertEqual(labels, {S("z"): "zai:main", S("g"): "not recorded", S("o"): "chatgpt:work"})

        with patch.object(A, "resolve_pool_context", side_effect=RuntimeError("down")):
            with self.assertRaises(RuntimeError):
                R.running_pool_labels([session(S("z"))])


def test_running_json_arguments_reach_the_json_entry_point(monkeypatch):
    calls = {}

    async def fake(no_workflowy=False, verify_programs=False, *, room=None):
        calls["kwargs"] = (no_workflowy, verify_programs, room)
        return 0

    monkeypatch.setattr(R, "run_running_json", fake)
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "--running"])
    assert raised.value.code == 0
    assert calls["kwargs"] == (False, False, None)
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "--running", "--verify-programs"])
    assert raised.value.code == 0
    assert calls["kwargs"] == (False, True, None)
    with pytest.raises(SystemExit) as rejected:
        V.main(["--json", "--running", "--records"])
    assert rejected.value.code == 2
