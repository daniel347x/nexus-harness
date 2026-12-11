"""W4-A Chain 1 Track A regression (WO-5, non-T): legacy archive pointers and the hardened holder/parity checks.

The immutable ``test_w4a_backfill_mirror.py`` owns the contract; this file proves the two W4-A closure defects it
does not pin: the legacy unquoted YAML flow-list and ``{handle: …}`` archive pointers of ``sessions_archive`` and
``earlier`` decode instead of silently dropping history, malformed pointers fail closed with zero writes, a populated
``view.conductor`` wins over a resumable session, and ``verify_parity`` rejects state drift, a mismatched open holder
and a stray open holder. Every world is the immutable harness's real Store, Seats, Meta and synthetic Workflowy.
"""
from __future__ import annotations

import pytest
import yaml

from engine.seats.tenures_backfill import apply_backfill, plan_backfill, verify_parity
from test_w4a_seats_tenures_schema import (
    BRIEFS, C, O, P, REPORT, SCOPE, legacy_row, root_note, world,
)

ARCH_HEAD = "[ap:OLDC01]"
ARCH_EARLIER = "[ap:OLDE01]"
CURRENT = "ses_w4a_c1_current_0003"


def sessions_block(rows) -> str:
    """A YAML sequence of session rows, indented as a mapping value."""
    if not rows:
        return "  []\n"
    return "".join("  " + line + "\n" for line in yaml.safe_dump(list(rows), sort_keys=False).splitlines())


def legacy_root_note(rows, archive_line: str) -> str:
    """A root note whose program_interface carries the sessions_archive line verbatim (its legacy form kept)."""
    return ("Unrelated prose stays whole.\n```yaml\n"
            "program_interface:\n"
            "  schema_version: 1\n"
            "  seed: {kind: job, skyview: '[ap:SKY001]'}\n"
            "  state: null\n"
            "  seal: null\n"
            "  sessions:\n"
            + sessions_block(rows)
            + f"  sessions_archive: {archive_line}\n"
            "  sessions_archive_version: 2\n"
            "```\n")


def legacy_archive_note(rows, *, part=1, earlier_line: str | None = None) -> str:
    """One archive part note; ``earlier`` is emitted verbatim so a legacy form reaches the loader untouched."""
    head = "conductor_sessions_archive:\n"
    head += "  schema_version: 1\n" if part == 1 else "  schema_version: 2\n"
    head += f"  program: '{P}'\n"
    if part > 1:
        head += f"  part: {part}\n"
        if earlier_line is not None:
            head += f"  earlier: {earlier_line}\n"
    return "```yaml\n" + head + "  sessions:\n" + sessions_block(rows) + "```\n"


def seed_history(w, archive_line: str, earlier_line: str):
    """Two real-format archive parts (rows 1 and 2) and a root with the live row 3 plus one unbound reservation."""
    histories = [
        legacy_row(1, C, state="stopped", report=REPORT, briefs="[ap:OLD001]", human_present=True),
        legacy_row(2, O, state="stopped", report="[ap:C10002]"),
    ]
    w.wf.notes[ARCH_EARLIER] = legacy_archive_note(histories[:1])
    w.wf.notes[ARCH_HEAD] = legacy_archive_note(histories[1:], part=2, earlier_line=earlier_line)
    current = legacy_row(3, CURRENT, report="[ap:C10003]", briefs=BRIEFS)
    w.wf.notes[P] = legacy_root_note([current, legacy_row(4, None, state="registered")], archive_line)
    w.wf.names.update({ARCH_HEAD: "Conductor sessions archive",
                       ARCH_EARLIER: "Conductor sessions archive · part 1"})
    w.wf.frozen.update((ARCH_HEAD, ARCH_EARLIER))
    w.wf.allow_archive_reads = True
    for sid in (C, O, CURRENT):
        w.session(sid)
    return current


@pytest.mark.parametrize("archive_line, earlier_line", [
    ('"[ap:OLDC01]"', "[[ap:OLDE01]]"),
    ("[ap:OLDC01]", "[ap:OLDE01]"),
    ('{handle: "[ap:OLDC01]"}', '[{handle: "[ap:OLDE01]"}]'),
])
def test_wo5_legacy_archive_pointer_forms_list_and_mapping(tmp_path, monkeypatch, archive_line, earlier_line):
    """F7: string, one-element flow-list and {handle: …} pointers import the whole chain and verify in parity."""
    root = tmp_path / "world"
    root.mkdir()
    with world(root, monkeypatch) as w:
        current = seed_history(w, archive_line, earlier_line)
        plan = plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P],
                             config_path=root / "absent.json")
        assert [row["number"] for row in plan.rows] == [1, 2, 3]
        assert [row["state"] for row in plan.rows] == ["ended", "ended", "open"]
        assert len(plan.skipped_unbound) == 1
        assert w.store.read("SELECT COUNT(*) FROM seats_tenures")[0][0] == 0, "Planning is read-only"
        assert {ARCH_HEAD, ARCH_EARLIER} <= set(w.wf.reads), "Every archive part must be read"
        result = apply_backfill(w.store, w.roles, plan)
        assert result.ok and not result.errors and result.inserted == 3
        stored = [row for row in w.rows() if row["scope"] == SCOPE]
        assert [row["number"] for row in stored] == [1, 2, 3]
        assert [row["state"] for row in stored] == ["ended", "ended", "open"]
        assert stored[-1]["session"] == current["execution"]["id"]
        assert w.wf.writes == [], "Backfill never rewrites historical Workflowy"
        parity = verify_parity(w.store, w.roles, w.meta, w.wf, plan=plan)
        assert parity == {"ok": True, "mismatches": [], "checked": 3}, parity


@pytest.mark.parametrize("archive_line, earlier_line", [
    ('{broken: "not a handle"}', "[ap:OLDE01]"),
    ("[123]", "[ap:OLDE01]"),
    ('["a", "b"]', "[ap:OLDE01]"),
    ("[ap:OLDC01]", "[{broken: 1}]"),
    ("[ap:OLDC01]", "[123]"),
])
def test_wo5_malformed_archive_and_earlier_pointers_fail_closed(tmp_path, monkeypatch,
                                                               archive_line, earlier_line):
    """F7: a malformed non-null pointer raises loudly before a single SQLite or Workflowy write."""
    root = tmp_path / "world"
    root.mkdir()
    with world(root, monkeypatch) as w:
        seed_history(w, archive_line, earlier_line)
        with pytest.raises(ValueError, match="archive pointer"):
            plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P],
                          config_path=root / "absent.json")
        assert w.store.read("SELECT COUNT(*) FROM seats_tenures")[0][0] == 0
        assert w.wf.writes == []


def test_wo5_open_holder_respects_populated_view_conductor(tmp_path, monkeypatch):
    """F8: the authority's open Conductor wins over a resumable newest row; populated history never reopens."""
    first = tmp_path / "conductor"
    first.mkdir()
    with world(first, monkeypatch) as w:
        w.session(C)
        w.session(O)
        w.wf.notes[P] = root_note([legacy_row(1, C), legacy_row(2, O)])
        w.bind(C, expect=0)
        view = w.meta.program(P, index_only=True)
        assert view.conductor is not None, "the fixture must populate view.conductor"
        assert (view.conductor["number"], view.conductor["session"]) == (1, C), view.conductor
        plan = plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P],
                             config_path=first / "absent.json")
        assert [(row["number"], row["state"]) for row in plan.rows] == [(1, "ended"), (2, "ended")]

    second = tmp_path / "populated"
    second.mkdir()
    with world(second, monkeypatch) as w:
        w.session(C)
        w.session(O)
        w.wf.notes[P] = root_note([legacy_row(1, C), legacy_row(2, O)])
        with w.store.write("seats") as tx:
            tx.execute(
                "INSERT INTO seats_tenures(scope, role, number, title, session, backend, state, ending) "
                "VALUES (?, 'conductor', 1, 'Conductor -001', ?, 'claude', 'ended', 'unknown_backfill')",
                (SCOPE, C))
        assert w.meta.program(P, index_only=True).conductor is None
        plan = plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P],
                             config_path=second / "absent.json")
        assert [(row["number"], row["state"]) for row in plan.rows] == [(1, "ended"), (2, "ended")]


def test_wo5_verify_parity_rejects_state_drift_and_stray_or_mismatched_holder(tmp_path, monkeypatch):
    """F8: planned/ended state drift, a newer or renamed holder, and an unplanned open holder are all refused."""
    state = tmp_path / "state"
    state.mkdir()
    with world(state, monkeypatch) as w:
        w.session(C)
        w.session(O, state="unknown")
        w.wf.notes[P] = root_note([legacy_row(1, C), legacy_row(2, O)])
        plan = plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P],
                             config_path=state / "absent.json")
        assert [row["state"] for row in plan.rows] == ["ended", "ended"]
        apply_backfill(w.store, w.roles, plan)
        with w.store.write("seats") as tx:
            tx.execute("UPDATE seats_tenures SET state='open', ending=NULL WHERE scope=? AND number=2", (SCOPE,))
        parity = verify_parity(w.store, w.roles, w.meta, w.wf, plan=plan)
        assert parity["ok"] is False
        assert any("state:" in item for item in parity["mismatches"]), parity["mismatches"]

    holder = tmp_path / "holder"
    holder.mkdir()
    with world(holder, monkeypatch) as w:
        w.session(C)
        w.session(O)
        w.wf.notes[P] = root_note([legacy_row(1, C)])
        plan = plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P],
                             config_path=holder / "absent.json")
        assert [row["state"] for row in plan.rows] == ["open"]
        apply_backfill(w.store, w.roles, plan)
        w.bind(O, expect=1, number=2)          # a newer holder takes over: -002 (O) replaces -001 (C)
        parity = verify_parity(w.store, w.roles, w.meta, w.wf, plan=plan)
        assert parity["ok"] is False
        assert any("does not match holder" in item for item in parity["mismatches"]), parity["mismatches"]

    same = tmp_path / "same"
    same.mkdir()
    with world(same, monkeypatch) as w:
        w.session(C)
        w.session(O)
        w.wf.notes[P] = root_note([legacy_row(1, C)])
        plan = plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P],
                             config_path=same / "absent.json")
        apply_backfill(w.store, w.roles, plan)
        with w.store.write("seats") as tx:     # the same number under another session: the holder check refuses it
            tx.execute("UPDATE seats_tenures SET session=? WHERE scope=? AND number=1", (O, SCOPE))
        parity = verify_parity(w.store, w.roles, w.meta, w.wf, plan=plan)
        assert parity["ok"] is False
        assert any("does not match holder" in item for item in parity["mismatches"]), parity["mismatches"]

    stray = tmp_path / "stray"
    stray.mkdir()
    with world(stray, monkeypatch) as w:
        w.session(C)
        w.session(O, state="unknown")
        w.wf.notes[P] = root_note([legacy_row(1, C), legacy_row(2, O)])
        plan = plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P],
                             config_path=stray / "absent.json")
        assert [row["state"] for row in plan.rows] == ["ended", "ended"]
        apply_backfill(w.store, w.roles, plan)
        w.bind(C, expect=0, number=3)          # nobody is planned open, yet -003 holds the program
        parity = verify_parity(w.store, w.roles, w.meta, w.wf, plan=plan)
        assert parity["ok"] is False
        assert any("unexpected open holder" in item for item in parity["mismatches"]), parity["mismatches"]


def test_backfill_ignores_unrelated_malformed_fence_and_refuses_corrupt_target_fence(tmp_path, monkeypatch):
    """Keyed YAML extraction ignores unrelated malformed fences (e.g. archived quick_state) while failing closed
    when the program_interface or conductor_sessions_archive fence itself is corrupt."""
    malformed_extra = (
        "\n```yaml\n"
        "policy:\n"
        "  profile: quick\n"
        "quick_state:\n"
        "  support:\n"
        "    - {role: test-runner, state: done (verdict: needs a fix leg)}\n"
        "```\n"
    )

    ok_dir = tmp_path / "unrelated_malformed"
    ok_dir.mkdir()
    with world(ok_dir, monkeypatch) as w:
        w.session(C)
        w.session(O)
        w.wf.notes[ARCH_EARLIER] = legacy_archive_note([legacy_row(1, C, state="stopped", report=REPORT)]) + malformed_extra
        w.wf.notes[P] = legacy_root_note([legacy_row(2, O, report="[ap:C10002]")], f'"{ARCH_EARLIER}"') + malformed_extra
        w.wf.names[ARCH_EARLIER] = "Conductor sessions archive"
        w.wf.allow_archive_reads = True

        plan = plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P], config_path=ok_dir / "absent.json")
        assert [(row["number"], row["session"]) for row in plan.rows] == [(1, C), (2, O)]
        result = apply_backfill(w.store, w.roles, plan)
        assert result.ok and result.inserted == 2
        parity = verify_parity(w.store, w.roles, w.meta, w.wf, plan=plan)
        assert parity == {"ok": True, "mismatches": [], "checked": 2}, parity

    corrupt_root = tmp_path / "corrupt_interface"
    corrupt_root.mkdir()
    with world(corrupt_root, monkeypatch) as w:
        w.wf.notes[P] = (
            "```yaml\n"
            "program_interface:\n"
            "  sessions:\n"
            "    - {number: 1, state: done (verdict: broken)}\n"
            "```\n"
        )
        with pytest.raises(ValueError, match="corrupt program_interface YAML"):
            plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P], config_path=corrupt_root / "absent.json")
        assert w.store.read("SELECT COUNT(*) FROM seats_tenures")[0][0] == 0

    corrupt_arch = tmp_path / "corrupt_archive"
    corrupt_arch.mkdir()
    with world(corrupt_arch, monkeypatch) as w:
        w.session(O)
        w.wf.notes[ARCH_EARLIER] = (
            "```yaml\n"
            "conductor_sessions_archive:\n"
            "  sessions: [not closed\n"
            "```\n"
        )
        w.wf.notes[P] = legacy_root_note([legacy_row(2, O, report="[ap:C10002]")], f'"{ARCH_EARLIER}"')
        w.wf.allow_archive_reads = True
        with pytest.raises(ValueError, match="corrupt sessions_archive YAML"):
            plan_backfill(w.store, w.roles, w.meta, w.wf, programs=[P], config_path=corrupt_arch / "absent.json")
        assert w.store.read("SELECT COUNT(*) FROM seats_tenures")[0][0] == 0
