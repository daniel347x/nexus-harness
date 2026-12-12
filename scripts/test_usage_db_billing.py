"""Billing identity in the usage ledger: each credential-dependent OpenCode call gets the account its own
step's billing-identity record names (usage_db_sources.ingest_billing, oc_subscriptions.billing_account),
never an account from another step or from today; and report --account takes the registry form."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_subscriptions  # noqa: E402
from usage_db_report import account_terms, where_clause  # noqa: E402
from usage_db_sources import ingest_billing, ingest_opencode  # noqa: E402
from usage_db_store import connect  # noqa: E402

T0 = 1_794_000_000_000  # ms, 2026-11-06T21:20Z
DAY = "2026-11-06"


def message(created, provider):
    return {"model": {"providerID": provider, "id": "m", "variant": "high"},
            "tokens": {"input": 10, "output": 40, "reasoning": 0, "cache": {"read": 500, "write": 0}},
            "time": {"created": created, "completed": created + 1000}, "finish": "stop", "content": []}


def record(at, provider, connection="credential", kind="primary", session="ses_a", **extra):
    return {"schema": 1, "observed_at_ms": at, "session_id": session, "provider": provider, "kind": kind,
            "connection": connection, **extra}


class BillingIdentity(unittest.TestCase):
    STEPS = [  # (message id, start offset ms, provider)
        ("msg_1", 0, "openai"), ("msg_2", 60_000, "openai"), ("msg_3", 120_000, "openai"),
        ("msg_4", 180_000, "xai"), ("msg_5", 240_000, "anthropic"), ("msg_6", 300_000, "openai"),
        ("msg_7", 360_000, "openrouter"), ("msg_8", 420_000, "xai"), ("msg_9", 480_000, "opencode-go"),
    ]
    RECORDS = [
        record(T0 - 5, "openai", credential_id="cred_personal", method="oauth"),
        record(T0 + 50_000, "openai", credential_id="cred_personal", method="oauth"),  # msg_2's first attempt
        record(T0 + 59_990, "openai", credential_id="cred_work", method="oauth"),      # its retry, after a switch
        record(T0 + 179_999, "xai", credential_id="cred_xai_key", method="key"),
        record(T0 + 230_000, "openai", credential_id="cred_personal"),  # before msg_5: not msg_6's step
        record(T0 + 299_999, "openai", kind="title", credential_id="cred_work"),  # auxiliary, never a step
        record(T0 + 359_999, "openrouter", connection="env", env_name="OPENROUTER_API_KEY"),
        record(T0 + 419_999, "openai", credential_id="cred_personal"),
        record(T0 + 479_999, "opencode-go", credential_id="cred_go", method="key"),
        record(T0 + 1, "openai", session="ses_other", credential_id="cred_work"),
    ]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        self.src = sqlite3.connect(root / "oc.sqlite")
        self.src.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, seq INTEGER, time_created INTEGER,"
                         " time_updated INTEGER, type TEXT, data TEXT)")
        for seq, (mid, offset, provider) in enumerate(self.STEPS):
            self.src.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                             (mid, "ses_a", seq, T0 + offset, T0 + offset, "assistant", json.dumps(message(T0 + offset, provider))))
        self.src.commit()
        self.src.row_factory = sqlite3.Row
        self.billing = root / "billing-identity"
        self.billing.mkdir()
        lines = [json.dumps(r) for r in self.RECORDS] + ['{"schema": 1, "observed_at_ms": 17']  # a line still being written
        (self.billing / f"{DAY}.jsonl").write_text("\n".join(lines) + "\n")
        self.subscriptions = root / "subscriptions.json"
        self.chatgpt = root / "chatgpt-accounts.json"
        self.write_registries()
        env = mock.patch.dict(os.environ, {"OC_SUBSCRIPTIONS": str(self.subscriptions), "OC_CHATGPT_ACCOUNTS": str(self.chatgpt)})
        env.start()
        self.addCleanup(env.stop)

    def write_registries(self, personal="cred_personal", subscriptions=None):
        homes = Path(self.tmp.name)
        self.chatgpt.write_text(json.dumps({
            "personal": {"codex_home": str(homes / "codex-personal"), "opencode_credential_id": personal},
            "work": {"codex_home": str(homes / "codex-work"), "opencode_credential_id": "cred_work"}}))
        self.subscriptions.write_text(subscriptions if subscriptions is not None else json.dumps({"schemaVersion": 1, "accounts": [
            {"provider": "grok", "label": "main", "credentials": [{"kind": "opencode", "integration": "xai", "id": "cred_grok_sub"}]},
            {"provider": "openrouter", "label": "main", "credentials": [{"kind": "opencode", "integration": "openrouter", "id": "cred_or"}]},
            {"provider": "ledger", "label": "go", "credentials": [{"kind": "ledger"}],
             "settings": {"providers": ["opencode-go"], "limits": {"*": 60},
                          "windows": [{"id": "month", "seconds": 2_592_000, "share": 1}]}},
        ]}))

    def tearDown(self):
        self.db.close()
        self.src.close()
        self.tmp.cleanup()

    def build(self):
        since, until = T0 / 1000 - 60, T0 / 1000 + 3600
        ingest_opencode(self.db, self.src, since, until)
        receipt = ingest_billing(self.db, self.billing, since, until)
        return receipt, {r[0].removeprefix("opencode:"): (r[1], r[2]) for r in self.db.execute(
            "SELECT id, billing_account, billing_evidence FROM calls")}

    def test_each_call_takes_its_own_steps_record(self):
        receipt, calls = self.build()
        self.assertEqual(calls["msg_1"][0], "personal")
        self.assertIn("cred_personal (oauth)", calls["msg_1"][1])
        self.assertIn("registry account chatgpt:personal", calls["msg_1"][1])
        # A retry re-stamps the step's start: its last attempt's credential paid.
        self.assertEqual(calls["msg_2"][0], "work")
        self.assertIn("2 request(s) in the step, an earlier attempt on another connection", calls["msg_2"][1])
        # No record inside the step's window: unknown, never the previous step's account.
        self.assertIsNone(calls["msg_3"][0])
        self.assertIn("No billing-identity record", calls["msg_3"][1])
        # A credential no registry account names is the account itself (the metered xAI key, not grok:main).
        self.assertEqual(calls["msg_4"][0], "cred_xai_key")
        self.assertIn("no subscription-registry account names it", calls["msg_4"][1])
        self.assertIsNone(calls["msg_5"][0])  # anthropic: not a credential-dependent route here
        # The anthropic step closes msg_6's window; the title request is not a step.
        self.assertIsNone(calls["msg_6"][0])
        self.assertEqual(calls["msg_7"][0], "env:OPENROUTER_API_KEY")
        self.assertIsNone(calls["msg_8"][0])
        self.assertIn("names openai, not xai", calls["msg_8"][1])
        self.assertEqual(calls["msg_9"][0], "go")
        self.assertIn("registry account ledger:go", calls["msg_9"][1])
        self.assertEqual(receipt["incomplete_lines"], 1)
        self.assertEqual(receipt["attributed"], 5)
        for account, evidence in calls.values():
            self.assertNotIn("@", evidence or "")

    def test_an_account_once_written_is_never_rewritten(self):
        self.build()
        self.write_registries(personal="cred_other")  # the binding changes later
        (self.billing / f"{DAY}.jsonl").write_text(json.dumps(record(T0 - 5, "openai", credential_id="cred_work")) + "\n")
        _, calls = self.build()  # revisits every call in the window, native and billing
        self.assertEqual(calls["msg_1"][0], "personal")
        self.assertIn("registry account chatgpt:personal", calls["msg_1"][1])  # a native revisit keeps the evidence

    def test_an_unreadable_registry_leaves_the_call_for_a_later_build(self):
        self.write_registries(subscriptions="{not json")
        _, calls = self.build()
        self.assertIsNone(calls["msg_9"][0])
        self.assertIn("registry is unreadable", calls["msg_9"][1])
        self.write_registries()
        _, calls = self.build()
        self.assertEqual(calls["msg_9"][0], "go")

    def test_no_records_folder_changes_nothing_but_evidence(self):
        self.billing = Path(self.tmp.name) / "absent"
        receipt, calls = self.build()
        self.assertEqual(receipt["unrecorded"], 8)
        self.assertTrue(all(account is None for account, _ in calls.values()))


class RegistryMapping(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "subscriptions.json"
        self.addCleanup(self.tmp.cleanup)

    def write(self, accounts):
        self.path.write_text(json.dumps({"schemaVersion": 1, "accounts": accounts}))

    def test_follow_the_active_reference_and_ledger_rules(self):
        self.write([{"provider": "grok", "label": "main", "credentials": [{"kind": "opencode", "integration": "xai", "id": None}]},
                    {"provider": "ledger", "label": "x", "credentials": [{"kind": "ledger"}],
                     "settings": {"providers": ["xai"], "limits": {"*": 1}, "windows": [{"id": "w", "seconds": 60, "share": 1}]}}])
        self.assertEqual(oc_subscriptions.billing_account("xai", "cred_any", str(self.path)), "grok:main")
        self.write([{"provider": "grok", "label": "main", "credentials": [{"kind": "opencode", "integration": "xai", "id": "cred_sub"}]},
                    {"provider": "ledger", "label": "x", "credentials": [{"kind": "ledger"}],
                     "settings": {"providers": ["xai"], "limits": {"*": 1}, "windows": [{"id": "w", "seconds": 60, "share": 1}]}}])
        self.assertEqual(oc_subscriptions.billing_account("xai", "cred_sub", str(self.path)), "grok:main")
        # An integration with its own accounts never falls through to a ledger estimate.
        self.assertIsNone(oc_subscriptions.billing_account("xai", "cred_key", str(self.path)))


class AccountFilter(unittest.TestCase):
    def test_v6_native_billing_and_opencode_revisits_share_the_upsert_seam(self):
        from usage_db_report import make_report
        from usage_db_store import migrate_v6, upsert_call, upsert_session

        with tempfile.TemporaryDirectory() as folder:
            db = connect(Path(folder) / "usage.sqlite")
            self.addCleanup(db.close)
            migrate_v6(db)
            upsert_session(db, {"id": "cc-native", "backend": "claude"})
            native = {"id": "claude:native", "session_id": "cc-native", "timestamp": 150,
                      "provider": "anthropic", "billing_account": "personal", "output": 5}
            upsert_call(db, native)
            self.assertEqual(tuple(db.execute(
                "SELECT billing_account, billing_provider, billing_account_label, billing_account_kind "
                "FROM calls WHERE id='claude:native'").fetchone()),
                ("personal", "anthropic", "personal", "multi_login"))
            self.assertEqual(make_report(db, 0, 1000, account="claude:personal")["total"]["round_trips"], 1)
            self.assertNotIn("billing_provider", native)  # normalization does not mutate the caller's row

            # Fill only missing typed fields and keep an explicitly supplied label.
            upsert_call(db, {**native, "id": "claude:prefixed", "billing_account": "claude:personal",
                             "billing_provider": "anthropic"})
            self.assertEqual(tuple(db.execute(
                "SELECT billing_account, billing_account_label, billing_account_kind "
                "FROM calls WHERE id='claude:prefixed'").fetchone()), ("personal", "personal", "multi_login"))
            upsert_call(db, {**native, "id": "claude:explicit", "billing_account_label": "office"})
            self.assertEqual(tuple(db.execute(
                "SELECT billing_account, billing_provider, billing_account_label, billing_account_kind "
                "FROM calls WHERE id='claude:explicit'").fetchone()),
                ("office", "anthropic", "office", "multi_login"))

            # ingest_opencode omits billing_account; ingest_billing's attribution must survive its next visit.
            upsert_call(db, {"id": "opencode:paid", "session_id": "ses_paid", "timestamp": 160,
                             "provider": "openai", "billing_account": "personal",
                             "billing_provider": "openai", "billing_account_label": "personal",
                             "billing_account_kind": "multi_login"})
            upsert_call(db, {"id": "opencode:paid", "session_id": "ses_paid", "timestamp": 160,
                             "provider": "openai", "output": 7})
            self.assertEqual(tuple(db.execute(
                "SELECT billing_account, billing_provider, billing_account_label, billing_account_kind "
                "FROM calls WHERE id='opencode:paid'").fetchone()),
                ("personal", "openai", "personal", "multi_login"))
            upsert_call(db, {"id": "opencode:pending", "session_id": "ses_paid", "timestamp": 170,
                             "provider": "openai"})
            self.assertEqual(tuple(db.execute(
                "SELECT billing_provider, billing_account_label, billing_account_kind "
                "FROM calls WHERE id='opencode:pending'").fetchone()), ("openai", None, None))
            upsert_call(db, {"id": "opencode:unknown", "session_id": "ses_paid", "timestamp": 180,
                             "provider": "openai", "billing_account": None})
            self.assertEqual(tuple(db.execute(
                "SELECT billing_provider, billing_account_label, billing_account_kind "
                "FROM calls WHERE id='opencode:unknown'").fetchone()), ("openai", None, "unattributed"))

    def test_registry_form_selects_provider_and_label(self):
        self.assertEqual(account_terms("chatgpt:work"),
                         [("billing_provider", "openai"), ("billing_account_label", "work")])
        self.assertEqual(account_terms("grok:main"),
                         [("billing_provider", "xai"), ("billing_account_label", "main")])
        self.assertEqual(account_terms("ledger:go"), [("billing_account_label", "go")])
        self.assertEqual(account_terms("personal"), [("billing_account_label", "personal")])
        self.assertEqual(account_terms("env:XAI_API_KEY"), [("billing_account_label", "env:XAI_API_KEY")])
        self.assertEqual(account_terms(None), [])
        clause, params = where_clause(0, 1, account="chatgpt:personal")
        self.assertEqual(clause, "timestamp>=? AND timestamp<? AND billing_provider=? AND billing_account_label=?")
        self.assertEqual(params, [0, 1, "openai", "personal"])



class ProgramFilter(unittest.TestCase):
    """--program counts a program's sessions by Meta's one rule for a ledger row (engine.meta.rules.program_of_row:
    the launch stamp first, then a real root), as posture and the allocator do (spec VXED27 §5 M12)."""

    def test_a_stamped_session_counts_under_its_stamp_whatever_its_root(self):
        from usage_db_report import make_report, program_sessions, refusals_cut, render
        with tempfile.TemporaryDirectory() as folder:
            db = connect(Path(folder) / "usage.sqlite")
            for pid in ("[ap:ROOT01]", "[ap:STAMP1]"):
                db.execute("INSERT INTO programs(id, name, kind) VALUES (?, 'P', 'program')", (pid,))
            for sid, root, stamp in (("ses_stamped", "[ap:ROOT01]", "[ap:STAMP1]"), ("ses_rooted", "[ap:STAMP1]", None),
                                     ("ses_other", "[ap:ROOT01]", None), ("ses_job", "job:x", None)):
                db.execute("INSERT INTO sessions(id, program_root, stamp_program, seat_role, first_call, last_call) "
                           "VALUES (?,?,?,?,?,?)", (sid, root, stamp, "implementer", 100.0, 200.0))
                db.execute("INSERT INTO calls(id, session_id, timestamp, input_uncached, cache_read, cache_write, output) "
                           "VALUES (?,?,?,?,?,?,?)", (f"c-{sid}", sid, 150.0, 1, 100, 10, 5))
            self.assertEqual(program_sessions(db, "[ap:STAMP1]"), ["ses_rooted", "ses_stamped"])
            self.assertEqual(program_sessions(db, "[ap:ROOT01]"), ["ses_other"])      # the stamped one is not ROOT01's
            report = make_report(db, 0, 1000, program="[ap:STAMP1]")
            self.assertEqual(report["total"]["round_trips"], 2)
            self.assertEqual(report["filters"], {"program": "[ap:STAMP1]"})         # the asked filter, never the ids
            self.assertEqual(make_report(db, 0, 1000, program="[ap:ROOT01]")["total"]["round_trips"], 1)
            self.assertEqual(refusals_cut(db, 0, 1000, program="[ap:STAMP1]")["total"], 0)
            whole = make_report(db, 0, 1000)                                       # the per-program totals: one rule
            self.assertEqual({r["program"]: r["round_trips"] for r in whole["programs"]},
                             {"[ap:STAMP1]": 2, "[ap:ROOT01]": 1, "job:x": 1})     # outside any program: its own root
            self.assertIn("| [ap:STAMP1] | 2 |", render(whole))
            # the program by role by model matrix: the same rule groups it (5b of [ap:AATW97]), one table, one answer
            self.assertEqual({r["program"]: r["round_trips"] for r in whole["matrix"]},
                             {"[ap:STAMP1]": 2, "[ap:ROOT01]": 1, "job:x": 1})
            self.assertIn("| [ap:STAMP1] | implementer |", render(whole))
            clause, params = where_clause(0, 1, sessions=["a", "b"])
            self.assertEqual((clause, params), ("timestamp>=? AND timestamp<? AND session_id IN (SELECT value FROM "
                                                "json_each(?))", [0, 1, '["a", "b"]']))


if __name__ == "__main__":
    unittest.main()
