"""Ledger role labels for pre-passes and their forks (usage_db_sources.role / classify_sessions, usage_db_phases)."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from usage_db_phases import family_of, stamp_phases  # noqa: E402
from usage_db_sources import classify_sessions, role  # noqa: E402
from usage_db_store import connect  # noqa: E402

PROG = "[ap:ZN65YR]"


def claude_record(uuid, title, **labels):
    return {"execution_id": f"cc-{uuid}", "native_uuid": uuid, "role": "worker", "agent": "opus55-max",
            "program": PROG, "socket": labels.pop("socket", None), "forked_from": labels.pop("forked_from", None),
            "labels": {"title": title, **labels}}


class RoleLadder(unittest.TestCase):
    def test_role_less_fork_is_a_pre_pass_fork(self):
        s = {"title": "[ap:ZN65YR]-072 ▸ fork · [ap:5EJJ7O] · WORKER · Fork · A10 · W2-U6",
             "metadata": {"kind": "fork", "forked_from": "cc-base"}}
        self.assertEqual(role(s, forked=True)[0], "pre-pass fork")

    def test_a_fork_with_a_role_keeps_it(self):
        s = {"title": "Retitled prompt author", "metadata": {"stamp_v": 1, "row": "PROMPT_AUTHOR"}}
        self.assertEqual(role(s, forked=True)[0], "prompt author")
        # Title words alone never supply a role on a fork.
        title_only = {"title": "[ap:6MU3WV]-168 ▸ seat · [ap:0DMZ6W] · PROMPT AUTHOR · U05", "metadata": {}}
        self.assertEqual(role(title_only, forked=True)[0], "pre-pass fork")

    def test_prose_worker_is_a_role(self):
        s = {"title": "Retitled prose worker", "metadata": {"kind": "fork", "stamp_v": 1, "row": "PROSE.prose"}}
        self.assertEqual(role(s, forked=True)[0], "prose worker")

    def test_pre_pass_label_wins_over_the_dispatch_role(self):
        s = {"title": "[ap:ZN65YR]-071 ▸ seat · [ap:JCAL6Y] · RECON · Pre-pass · Wave 2 specs",
             "metadata": {"kind": "seat", "pre_pass": True}}
        self.assertEqual(role(s)[0], "pre-pass / base")

    def test_a_forked_seat_with_no_role_is_a_base(self):
        s = {"title": "[ap:L6AOKV]-001 ▸ seat · 8c2fa560 · WORKER · Fork check · base", "metadata": {"kind": "seat"}}
        self.assertEqual(role(s, forked_by=2)[0], "pre-pass / base")

    def test_the_standing_agents_have_seats_of_their_own(self):
        quick = {"quick": True}
        self.assertEqual(role({"title": "▸ ⚡ quick worker · Allocator-011", "metadata": quick},
                              row="MGR_TOOL.allocator"), ("allocator", "Launch row"))
        self.assertEqual(role({"title": "▸ ⚡ quick worker · Inbox-018", "metadata": quick},
                              row="MGR_TOOL.inbox"), ("inbox agent", "Launch row"))
        # Unstamped title-only names no longer classify standing agents: launch row decides alone.
        self.assertEqual(role({"title": "Inbox-017", "metadata": quick})[0], "quick worker")
        self.assertEqual(role({"title": "▸ ⚡ quick worker · Allocator-001", "metadata": quick},
                              row="MGR_TOOL.watch")[0], "quick worker")
        # Retitled standing agents still classify from their launch row.
        self.assertEqual(role({"title": "Renamed", "metadata": quick}, row="MGR_TOOL.inbox")[0], "inbox agent")
        # A job whose task text names the allocator stays a quick worker.
        self.assertEqual(role({"title": "[ap:H2PH8R]-002 ▸ ⚡ quick worker · [ap:X21UMR] · QUICK · Allocator-011 check",
                               "metadata": quick})[0], "quick worker")

    def test_a_managers_quick_fork_stays_a_fork(self):
        s = {"title": "Manager-Session-272 ▸ ⚡ quick fork worker · x",
             "metadata": {"quick": True, "forked_from": "cc-manager"}}
        self.assertEqual(role(s, forked=True)[0], "fork / forklift")

    def test_a_managers_forklift_is_not_a_recon_for_its_task_words(self):
        s = {"title": "Manager-Session-229 ▸ 🚜 forklift · Forklift: deep recon of beacon block errors",
             "metadata": {"quick": True, "forked_from": "cc-manager"}}
        self.assertEqual(role(s, forked=True)[0], "fork / forklift")

    def test_a_quick_slot_is_not_overridden_by_task_words(self):
        s = {"title": "[ap:CWI4ZP]-001 ▸ ⚡ quick worker · [ap:HDDSMU] · QUICK · Report bloat: consolidation recon",
             "metadata": {"quick": True}}
        self.assertEqual(role(s)[0], "quick worker")

    def test_a_quick_job_without_a_slot_takes_no_role_from_free_text(self):
        s = {"title": "[ap:U7TWLE]-001 ▸ ⚡ quick worker · Toolkit: prompt-writing recon role", "metadata": {"quick": True}}
        self.assertEqual(role(s)[0], "quick worker")

    def test_typed_seat_role_and_launch_row_win_over_title_words(self):
        s = {"title": "Retitled task · resident recon A", "metadata": {"kind": "seat", "seat_role": "IMPLEMENTER"}}
        self.assertEqual(role(s)[0], "implementer")
        # Without typed seat_role or launch row, title words alone stay unknown.
        title_only = {"title": "[ap:Z362II]-008 ▸ seat · [ap:41P3BJ] · implementer · N06b's prompts · resident recon A",
                      "metadata": {"kind": "seat"}}
        self.assertEqual(role(title_only)[0], "unknown")

    def test_a_recon_stamp_is_still_recon(self):
        s = {"title": "Retitled recon", "metadata": {"quick": True, "stamp_v": 1, "row": "RECON_FALLBACK"}}
        self.assertEqual(role(s)[0], "RECON")

    def test_a_conductor_fork_is_a_slice_of_its_own_on_both_backends(self):
        title = "[ap:ZN65YR]-004 ▸ 🍴 Conductor fork · [ap:AAAAAA] [ap:BBBBBB]"
        # Claude: kind fork with a fork parent, which alone would read as a pre-pass fork.
        claude = {"title": title, "metadata": {"kind": "fork", "fork_source": "conductor", "forked_from": "cc-base"}}
        self.assertEqual(role(claude, forked=True), ("Conductor fork", "Stored Conductor fork metadata"))
        # OpenCode: a fork keeps its base's conductor agent, and the shared view may count it a Conductor.
        opencode = {"title": title, "agent": "conductor",
                    "metadata": {"kind": "fork", "fork_source": "conductor", "conductor_sid": "ses_base"}}
        self.assertEqual(role(opencode, conductor=True, forked=True)[0], "Conductor fork")
        # A Manager's fork is untouched.
        manager = {"title": "Manager-Session-272 ▸ ⚡ quick fork worker · x",
                   "metadata": {"quick": True, "forked_from": "cc-manager", "fork_source": "manager", "kind": "fork"}}
        self.assertEqual(role(manager, forked=True)[0], "fork / forklift")

    def test_no_evidence_stays_unknown(self):
        self.assertEqual(role({"title": "[ap:Q2M7XJ]-003 ▸ seat · [ap:FWXG83]", "metadata": {"kind": "seat"}})[0],
                         "unknown")

    def test_phase_readings(self):
        self.assertEqual(family_of("pre-pass / base"), "recon")
        self.assertEqual(family_of("pre-pass fork"), "author")
        self.assertEqual(family_of("RECON"), "recon")


class Classification(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        src = sqlite3.connect(root / "oc.sqlite")
        src.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, agent TEXT, model TEXT,"
                    " metadata TEXT, time_created INTEGER, time_updated INTEGER, fork_session_id TEXT,"
                    " fork_boundary TEXT)")
        src.commit()
        src.row_factory = sqlite3.Row
        self.src = src

    def tearDown(self):
        self.db.close()
        self.src.close()
        self.tmp.cleanup()

    def roles(self, records):
        classify_sessions(self.db, self.src, {r["native_uuid"]: r for r in records})
        return {sid: (seat_role, json.loads(md or "{}")) for sid, seat_role, md in
                self.db.execute("SELECT id, seat_role, metadata FROM sessions")}

    def test_claude_pre_pass_and_its_forks(self):
        base = claude_record("base", "[ap:ZN65YR]-071 ▸ seat · [ap:JCAL6Y] · RECON · Pre-pass · Wave 2 specs",
                             kind="seat", seat_role="lead", pre_pass=True, socket="[ap:JCAL6Y]")
        fork = claude_record("fork1", "[ap:ZN65YR]-072 ▸ fork · [ap:5EJJ7O] · WORKER · Fork · A10",
                             kind="fork", seat_base="cc-base", forked_from="cc-base")
        author = claude_record("fork2", "Retitled prompt author",
                               kind="fork", seat_base="cc-base", forked_from="cc-base",
                               stamp_v=1, row="PROMPT_AUTHOR", launcher="oc_seat.fork")
        got = self.roles([base, fork, author])
        self.assertEqual(got["cc-base"][0], "pre-pass / base")
        self.assertTrue(got["cc-base"][1].get("pre_pass"))
        self.assertEqual(got["cc-fork1"][0], "pre-pass fork")
        self.assertEqual(got["cc-fork1"][1].get("seat_base"), "cc-base")
        self.assertEqual(got["cc-fork2"][0], "prompt author")

    def test_unlabelled_seat_forked_by_seats_is_a_base_but_not_by_quick_forks(self):
        seat = claude_record("seat", "[ap:L6AOKV]-001 ▸ seat · 8c2fa560 · WORKER · Fork check", kind="seat")
        child = claude_record("child", "[ap:L6AOKV]-001 ▸ fork · ab231eaf · WORKER · Fork 2",
                              kind="fork", forked_from="cc-seat")
        lone = claude_record("lone", "[ap:L6AOKV]-001 ▸ seat · 11111111 · WORKER · alone", kind="seat")
        quick_child = claude_record("qchild", "x ▸ ⚡ quick fork worker · y", quick=True, forked_from="cc-lone")
        got = self.roles([seat, child, lone, quick_child])
        self.assertEqual(got["cc-seat"][0], "pre-pass / base")
        self.assertEqual(got["cc-child"][0], "pre-pass fork")
        self.assertEqual(got["cc-lone"][0], "unknown")

    def test_claude_conductor_fork_beside_its_base(self):
        base = {"execution_id": "cc-cbase", "native_uuid": "cbase", "role": "conductor", "agent": "conductor",
                "program": PROG, "labels": {"title": "[ap:ZN65YR]-004 · Unified archiving", "kind": "conductor",
                                            "registry_n": 4, "program_core": "ZN65YR"}}
        fork = claude_record("cfork", "[ap:ZN65YR]-004 ▸ 🍴 Conductor fork · [ap:AAAAAA] [ap:BBBBBB]",
                             kind="fork", fork_source="conductor", forked_from="cc-cbase", fork_point="call",
                             fork_call="toolu_x", program="[ap:ZN65YR]", program_core="ZN65YR", conductor_n=4,
                             conductor_id="cc-cbase", returns="[ap:AAAAAA] [ap:BBBBBB]")
        note = claude_record("cnote", "[ap:ZN65YR]-004 ▸ 🍴 Conductor fork · note", kind="fork",
                             fork_source="conductor", forked_from="cc-cbase", conductor_n=4,
                             conductor_id="cc-cbase", returns="")
        got = self.roles([base, fork, note])
        self.assertEqual(got["cc-cbase"][0], "Conductor")
        self.assertEqual(got["cc-cfork"][0], "Conductor fork")
        self.assertEqual(got["cc-cfork"][1].get("fork_source"), "conductor")
        self.assertEqual(got["cc-cnote"][0], "Conductor fork")

    def test_opencode_conductor_fork_beside_its_base(self):
        rows = [("ses_cbase", "[ap:ZN65YR]-004 · Unified archiving",
                 {"kind": "conductor", "program": PROG, "conductor_n": 4}, None),
                ("ses_cfork", "[ap:ZN65YR]-004 ▸ 🍴 Conductor fork · [ap:AAAAAA]",
                 {"kind": "fork", "fork_source": "conductor", "forked_from": "ses_cbase", "program": PROG,
                  "program_core": "ZN65YR", "conductor_n": 4, "conductor_id": "ses_cbase",
                  "conductor_sid": "ses_cbase", "returns": "[ap:AAAAAA]"}, "ses_cbase")]
        for sid, title, md, fork_of in rows:
            self.src.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (sid, None, title, "conductor", json.dumps({"providerID": "openai", "id": "gpt"}),
                              json.dumps(md), 1, 2, fork_of, None))
        self.src.commit()
        got = self.roles([])
        self.assertEqual(got["ses_cbase"][0], "Conductor")
        self.assertEqual(got["ses_cfork"][0], "Conductor fork")


if __name__ == "__main__":
    unittest.main()


# Relay series additions: existing test bodies above remain unchanged.
def test_relay_header_role_reaches_the_ledger_for_all_three_seats():
    import oc_seat
    import oc_stamp
    roles = [
        ("STEP_DOWN_IMPLEMENTER", "STEP DOWN IMPLEMENTER", "implementer", "IMPL.primary"),
        ("STEP_UP_IMPLEMENTER", "STEP UP IMPLEMENTER", "step up implementer", "IMPL.step_up"),
        ("IMPLEMENTER", "IMPLEMENTER", "implementer", "IMPL.primary"),
    ]
    actual = []
    for header, slot, ledger_role, row in roles:
        note = f"```yaml\nsession_role: {header}\nseries_leg:\n  pieces: [P1]\n```\n"
        assert oc_seat.title_role("⏳ Unit · S1 Leg 1", note) == slot
        assert oc_stamp.role_row(slot) == row
        actual.append(role({"title": "Retitled worker", "metadata": {"quick": True, "stamp_v": 1, "row": row}},
                           row=row)[0])
    assert actual == [r[2] for r in roles]


@pytest.mark.parametrize("identifier,ledger_role,row", [
    ("SERIES_AUTHOR", "spec author", "SPEC_AUTHOR.write"),
    ("TEST_AUTHOR", "test author", "IMPL.acceptance_tests"),
    ("READINESS_READER", "readiness reader", "AUDIT_SPEC.readiness"),
    ("PIECE_CHECKER", "piece checker", "AUDIT_IMPL.piece_check"),
])
def test_relay_front_end_role_reaches_the_ledger(identifier, ledger_role, row):
    import oc_seat
    import oc_stamp
    import oc_telemetry
    slot = identifier.replace("_", " ")
    assert oc_seat.title_role("Relay work", f"session_role: {identifier}\n") == slot
    assert oc_telemetry.role_of_label(slot) == slot
    assert oc_stamp.role_row(slot) == row
    assert role({"title": "Retitled", "metadata": {"quick": True, "stamp_v": 1, "row": row}}, row=row)[0] == ledger_role


def test_series_author_uses_the_dispatch_role_before_its_header_or_manual():
    import oc_seat
    note = "session_role: SERIES_AUTHOR\ndispatch:\n  role: SERIES_AUTHOR\n  role_manual: '[ap:COQHBV]'\n"
    assert oc_seat.title_role("Prompt · Unit", note) == "SERIES AUTHOR"
    assert oc_seat.title_role("Prompt · Unit", note.replace("  role: SERIES_AUTHOR", "  role: SPEC_AUTHOR")) == "SPEC AUTHOR"


@pytest.mark.parametrize("legacy,row,version,expected", [
    ("quick worker", "IMPL", 1, "implementer"),
    ("fork / forklift", "IMPL.repair", 1, "implementer"),
    ("step up implementer", "IMPL.step_up", 1, "implementer"),
    ("quick worker", "HELPER.Implementer", 1, None),
    ("implementer", "AUDIT_IMPL", 1, None),
    ("findings auditor", "AUDIT_IMPL", 1, "auditor"),
    ("implementer", "IMPL.unknown", 1, None),
    ("implementer", None, 1, None),
    ("implementer", None, None, "implementer"),
    ("some title with implementer in it", None, None, None),
])
def test_implementer_family_uses_valid_launch_rows_before_legacy_role(legacy, row, version, expected):
    assert family_of(legacy, row, version) == expected


def test_stamped_quick_worker_gets_implementer_phases_in_the_ledger(tmp_path, monkeypatch):
    import oc_telemetry as telemetry

    monkeypatch.setattr(telemetry, "CACHE_DIR", tmp_path / "cache")
    sid = "ses_phase_fixture"
    worktree = tmp_path / "checkout"
    worktree.mkdir()
    (worktree / ".git").mkdir()
    source = tmp_path / "opencode.sqlite"
    with sqlite3.connect(source) as native:
        native.execute("CREATE TABLE session_v2 (id, title, agent, metadata, parent_id, time_created, "
                       "time_updated, directory)")
        native.execute("CREATE TABLE session_message (session_id, seq, id, type, time_created, time_updated, data)")
        native.execute("INSERT INTO session_v2 VALUES (?, 'quick worker', 'agent', '{}', NULL, 0, 0, ?)",
                       (sid, str(worktree)))
        events = [
            ("read", {"path": "docs/guide.md"}),
            ("read", {"path": "src/module.py"}),
            ("patch", {"patchText": "*** Update File: docs/guide.md"}),
            ("read", {"path": "src/module.py"}),
        ]
        for i, (name, inputs) in enumerate(events, 1):
            data = {"content": [{"type": "tool", "name": name, "state": {
                "input": inputs, "content": [{"text": "Read file\ncontents"}]}}]}
            native.execute("INSERT INTO session_message VALUES (?, ?, ?, 'assistant', ?, ?, ?)",
                           (sid, i, f"m{i}", i, i, json.dumps(data)))
    with connect(tmp_path / "ledger.sqlite") as ledger:
        ledger.execute("INSERT INTO sessions(id, backend, seat_role, stamp_v, stamp_row) "
                       "VALUES (?, 'opencode', 'quick worker', 1, 'IMPL.repair')", (sid,))
        ledger.executemany("INSERT INTO calls(id, session_id, timestamp) VALUES (?, ?, ?)",
                           [(f"opencode:m{i}", sid, i) for i in range(1, 5)])
        assert stamp_phases(ledger, opencode_db=source, host_db=tmp_path / "no-host")["calls_updated"] == 4
        assert [tuple(row) for row in ledger.execute("SELECT phase_n, activity FROM calls ORDER BY timestamp")] == [
            (1, "doc read"), (2, "source read"), (3, "edit"), (3, "source read"),
        ]
        assert ledger.execute("SELECT seat_role FROM sessions").fetchone()[0] == "quick worker"
        assert stamp_phases(ledger, opencode_db=source, host_db=tmp_path / "no-host")["calls_updated"] == 0


def test_wall_clock_optimizer_reaches_the_ledger_and_its_row():
    """The wall-clock optimizer's socket writes session_role: WALLCLOCK_OPTIMIZER; its seat reads as its own ledger
    role (a sidecar, the test analyst's successor), and that role reads as its stamp row ANALYST.wallclock."""
    import oc_seat
    import oc_stamp
    import usage_db_lines
    slot = oc_seat.title_role("⚡ QUICK · WALL-CLOCK OPTIMIZER · since 05:00 UTC · quick-opus55-xhigh",
                              "session_role: WALLCLOCK_OPTIMIZER\n")
    assert slot == "WALLCLOCK OPTIMIZER"
    assert {oc_stamp.role_row(w) for w in ("wall-clock optimizer", slot, "WALLCLOCK_OPTIMIZER")} == {"ANALYST.wallclock"}
    assert role({"title": "Retitled pass", "metadata": {"quick": True}}, row="ANALYST.wallclock")[0] == "wall-clock optimizer"
    assert oc_stamp.work_kind(None, "wall-clock optimizer") == ("sidecar", "seat role")
