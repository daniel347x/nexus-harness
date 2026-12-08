"""Offline acceptance for the live-only root and its single full-history reader."""
import asyncio
import copy
import json

import pytest
import yaml

import oc_common
import oc_registry as registry
from oc_launch import compose_row

PROGRAM = "[ap:PROG01]"
ARCHIVE = "[ap:ARCH01]"


def root(rows=(), *, pointer=False):
    body = "".join(compose_row(number, "resume", False, "[ap:AUTH01]", ["[ap:BRIEF1]"], "    ")
                   .replace("state: registered", f"state: {state}") for number, state in rows)
    return ("Prose stays whole.\n```yaml\nprogram_interface:\n  schema_version: 1\n  seal: null\n"
            + ("  sessions:\n" + body if body else "  sessions: []\n")
            + (f'  sessions_archive: "{ARCHIVE}"\n  sessions_archive_version: 1\n' if pointer else "")
            + "```\nOther prose.\n")


class FakeWorkflowy:
    def __init__(self, note):
        self.notes = {PROGRAM: note}
        self.writes = []
        self.reads = []
        self.fail = None
        self.mutate_before_remove = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def read_note(self, handle):
        self.reads.append(handle)
        return handle, self.notes[handle]

    async def children(self, handle):
        return [{"uuid": ARCHIVE, "name": registry.ARCHIVE_TITLE}] if ARCHIVE in self.notes else []

    async def call(self, family, verb, params):
        self.writes.append((family, verb, copy.deepcopy(params)))
        if verb == "point.capture":
            assert family == "anchor" and not params.get("tags")
            assert ARCHIVE not in self.notes
            self.notes[ARCHIVE] = params["content"]
            result = {"success": True, "detail": {"ap_id": ARCHIVE}}
        elif verb == "edit":
            handle = params["node_handle"]
            before = self.notes[handle]
            assert before.count(params["note_search"]) == 1
            self.notes[handle] = before.replace(params["note_search"], params["note_replace"], 1)
            result = {"success": True}
        elif verb == "append_note":
            self.notes[params["node_handle"]] += params.get("separator", "\n") + params["text"]
            result = {"success": True}
        else:
            raise AssertionError((family, verb))
        if self.fail == verb:
            self.fail = None
            raise OSError("The reply was lost after the write")
        return json.dumps(result)


@pytest.fixture(autouse=True)
def clear_cache():
    registry._cache.clear()
    oc_common._registry_compat_failures.clear()
    yield
    registry._cache.clear()
    oc_common._registry_compat_failures.clear()


def test_pure_live_mode_never_loads_an_archive():
    note = root([(3, "running")], pointer=True)
    interface, rows = registry.registry_from_note(note, history=False)
    assert [row["number"] for row in rows] == [3]
    assert interface["sessions"] == rows


def test_move_preserves_every_row_comment_and_number_and_only_live_rows_remain():
    note = root([(1, "stopped"), (2, "stopped"), (3, "running")])
    note = note.replace("report: null", 'report: "[ap:REPORT]"   # final report, kept whole', 1)
    wf = FakeWorkflowy(note)
    before = registry.live_registry(note)[1]
    result = asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert result == {"moved": [1, 2], "archive": ARCHIVE, "live": 1, "rows": 3}
    assert [row["number"] for row in registry.live_registry(wf.notes[PROGRAM])[1]] == [3]
    assert registry.merged_registry(wf.notes[PROGRAM], wf.notes[ARCHIVE])[1] == before
    assert "# final report, kept whole" in wf.notes[ARCHIVE]
    assert "Prose stays whole." in wf.notes[PROGRAM] and "Other prose." in wf.notes[PROGRAM]
    assert len([write for write in wf.writes if write[1] == "point.capture"]) == 1
    # Existing synchronous callers receive the same complete history, without I/O on this revision.
    assert oc_common.registry_rows(wf.notes[PROGRAM]) == before
    assert oc_common.registry_from_note(wf.notes[PROGRAM])[0]["sessions"] == before


def test_handover_moves_predecessor_and_numbering_stays_highest_plus_one():
    wf = FakeWorkflowy(root([(1, "stopped"), (5, "running"), (6, "registered")]))
    result = asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[5], reason="handed off to -006"))
    assert result["moved"] == [1, 5]
    assert [row["number"] for row in registry.live_registry(wf.notes[PROGRAM])[1]] == [6]
    assert "handed off to -006" in wf.notes[ARCHIVE]
    registered = asyncio.run(registry.register(wf, PROGRAM, authority="[ap:AUTH01]", session_id="ses_manual"))
    assert registered["number"] == 7
    assert [row["number"] for row in asyncio.run(registry.read_registry(wf, wf.notes[PROGRAM]))[1]] == [1, 5, 6, 7]


def test_no_live_rows_still_preserve_numbering_briefs_and_reports():
    wf = FakeWorkflowy(root([(10, "stopped")]))
    asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert registry.live_registry(wf.notes[PROGRAM])[1] == []
    interface, rows = asyncio.run(registry.read_registry(wf, wf.notes[PROGRAM]))
    assert rows[0]["briefs"] == ["[ap:BRIEF1]"] and interface["sessions"] == rows
    assert asyncio.run(registry.register(wf, PROGRAM, authority="Dan"))["number"] == 11


def test_null_archive_pointer_is_bound_before_any_source_row_is_removed():
    note = root([(1, "stopped")]).replace("  seal: null", "  seal: null\n  sessions_archive: null\n  sessions_archive_version: 0")
    wf = FakeWorkflowy(note)
    before = registry.live_registry(note)[1]
    asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert registry.live_registry(wf.notes[PROGRAM])[0][registry.POINTER] == ARCHIVE
    assert registry.merged_registry(wf.notes[PROGRAM], wf.notes[ARCHIVE])[1] == before


def test_live_reader_presentation_blank_does_not_fail_a_new_archive_capture():
    class FramedWorkflowy(FakeWorkflowy):
        async def read_note(self, handle):
            name, note = await super().read_note(handle)
            return name, "\n" + note

    wf = FramedWorkflowy(root([(1, "stopped"), (2, "running")]))
    before = registry.live_registry(wf.notes[PROGRAM])[1]
    asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert registry.merged_registry(wf.notes[PROGRAM], wf.notes[ARCHIVE])[1] == before
    assert [row["number"] for row in registry.live_registry(wf.notes[PROGRAM])[1]] == [2]


def test_writer_requests_json_only_edit_receipts_instead_of_a_json_plus_diff_reply():
    class DiffWorkflowy(FakeWorkflowy):
        async def call(self, family, verb, params):
            reply = await super().call(family, verb, params)
            return reply + "\n\n--- note (before)\n+++ note (after)" if verb == "edit" and params.get("diff") != "none" else reply

    wf = DiffWorkflowy(root([(1, "stopped"), (2, "running")]))
    asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert all(params.get("diff") == "none" for _, verb, params in wf.writes if verb == "edit")
    assert len(oc_common.registry_rows(wf.notes[PROGRAM])) == 2


def test_seal_moves_every_remaining_row_but_full_history_keeps_each_binding():
    wf = FakeWorkflowy(root([(1, "stopped"), (2, "running"), (3, "registered")]))
    wf.notes[PROGRAM] = wf.notes[PROGRAM].replace("opencode_session_id: null", 'opencode_session_id: "ses_old"', 1)
    before = registry.live_registry(wf.notes[PROGRAM])[1]
    asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_all=True, reason="program sealed"))
    rows = asyncio.run(registry.read_registry(wf, wf.notes[PROGRAM]))[1]
    assert len(rows) == len(before) == 3
    assert rows[0]["opencode_session_id"] == "ses_old"
    assert all(row["state"] == "stopped" for row in rows)
    assert not registry.live_registry(wf.notes[PROGRAM])[1]


@pytest.mark.parametrize("phase", ["point.capture", "edit"])
def test_lost_reply_keeps_source_and_retry_adopts_one_archive(phase):
    wf = FakeWorkflowy(root([(1, "stopped"), (2, "running")]))
    before = registry.live_registry(wf.notes[PROGRAM])[1]
    wf.fail = phase
    with pytest.raises(OSError):
        asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert registry.live_registry(wf.notes[PROGRAM])[1] == before
    asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert len([write for write in wf.writes if write[1] == "point.capture"]) == 1
    assert registry.merged_registry(wf.notes[PROGRAM], wf.notes[ARCHIVE])[1] == before


def test_copy_delete_seam_has_no_duplicate_and_root_revision_invalidates_process_cache():
    note = root([(2, "running")], pointer=True)
    archive = (registry.ARCHIVE_KEY + ":\n  schema_version: 1\n  program: \"[ap:PROG01]\"\n  sessions:\n"
               + compose_row(1, "resume", False, "Dan", [], "    ").replace("state: registered", "state: stopped"))
    wf = FakeWorkflowy(note)
    wf.notes[ARCHIVE] = archive
    first = asyncio.run(registry.read_registry(wf, note))[1]
    assert [row["number"] for row in first] == [1, 2]
    assert asyncio.run(registry.read_registry(wf, note))[1] == first
    assert wf.reads.count(ARCHIVE) == 1
    asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[2]))
    rows = oc_common.registry_rows(wf.notes[PROGRAM])
    assert [row["number"] for row in rows] == [1, 2]
    assert rows[-1]["state"] == "stopped"


def test_unreadable_archive_is_not_silently_a_live_only_registry():
    wf = FakeWorkflowy(root([(2, "running")], pointer=True))
    with pytest.raises(registry.RegistryError, match="Cannot read registry history"):
        asyncio.run(registry.read_registry(wf, wf.notes[PROGRAM]))


def test_chunked_archive_writes_and_late_closure_keep_numeric_order():
    note = root([(1, "running"), (2, "stopped"), (3, "stopped")])
    # Rows 2 and 3 are too large for one write chunk but fit one archive part together (§9.1, PART_BYTES); row 1,
    # small, closes late and lands before them in the same part.
    head, first, rest = note.partition('authority: "[ap:AUTH01]"')
    note = head + first + rest.replace('authority: "[ap:AUTH01]"', 'authority: "' + "Large retained evidence. " * 1240 + '"')
    wf = FakeWorkflowy(note)
    before = registry.live_registry(note)[1]
    asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert any(write[1] == "append_note" for write in wf.writes)
    asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[1]))
    rows = registry.merged_registry(wf.notes[PROGRAM], wf.notes[ARCHIVE])[1]
    assert [row["number"] for row in rows] == [1, 2, 3]
    assert [row["authority"] for row in rows] == [row["authority"] for row in before]


def test_locator_handles_indentless_rows_flow_rows_and_unrelated_sessions():
    note = ("Unrelated sessions: no.\n```yaml\nprogram_interface:\n  sessions:\n"
            "  - {number: 1, state: stopped}\n  - number: 2\n    state: running\n"
            "  seal: null\npolicy:\n  sessions: [unrelated]\n```\n")
    block, indent, records = registry.sessions_block(note)
    assert indent == "  " and len(records) == 2
    assert "seal:" not in block and "unrelated" not in block
    wf = FakeWorkflowy(note)
    asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert [row["number"] for row in registry.live_registry(wf.notes[PROGRAM])[1]] == [2]


def test_conflicting_copy_never_overwrites_a_different_conductor():
    wf = FakeWorkflowy(root([(1, "stopped")], pointer=True))
    archive = (registry.ARCHIVE_KEY + ":\n  schema_version: 1\n  program: \"[ap:PROG01]\"\n  sessions:\n"
               + compose_row(1, "resume", False, "Someone else's row", [], "    "))
    wf.notes[ARCHIVE] = archive
    before = dict(wf.notes)
    with pytest.raises(registry.RegistryError, match="differs between the root and archive"):
        asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert wf.notes == before


def test_same_session_reattach_restores_only_its_row_and_next_close_reuses_the_archive():
    wf = FakeWorkflowy(root([(1, "stopped"), (2, "stopped")]))
    asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    asyncio.run(registry.activate(wf, PROGRAM, 2))
    assert [row["number"] for row in registry.live_registry(wf.notes[PROGRAM])[1]] == [2]
    assert oc_common.registry_rows(wf.notes[PROGRAM])[-1]["state"] == "running"
    asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[2], report="[ap:REPORT]"))
    rows = oc_common.registry_rows(wf.notes[PROGRAM])
    assert [row["number"] for row in rows] == [1, 2] and rows[-1]["report"] == "[ap:REPORT]"
    assert not registry.live_registry(wf.notes[PROGRAM])[1]
    assert len([write for write in wf.writes if write[1] == "point.capture"]) == 1
    asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[2], report="[ap:REPORT2]"))
    assert oc_common.registry_rows(wf.notes[PROGRAM])[-1]["report"] == "[ap:REPORT2]"


def test_manual_unknown_identity_is_not_a_launcher_reservation_and_known_models_stay_live():
    from oc_binding import is_reservation
    wf = FakeWorkflowy(root())
    result = asyncio.run(registry.register(wf, PROGRAM, authority="Dan"))
    assert result["state"] == "unknown"
    assert not is_reservation(registry.live_registry(wf.notes[PROGRAM])[1][0])
    asyncio.run(registry.register(wf, PROGRAM, authority="Dan", session_id="ses_manual",
                                  model="openai/gpt-6.1-sol", variant="xhigh"))
    row = registry.live_registry(wf.notes[PROGRAM])[1][-1]
    assert row["execution"]["model"] == "openai/gpt-6.1-sol"


def test_startup_acknowledgement_does_not_break_an_unbound_launch_reservation():
    wf = FakeWorkflowy(root([(1, "registered")]))
    before = wf.notes[PROGRAM]
    assert asyncio.run(registry.activate(wf, PROGRAM, 1))["pending_binding"]
    assert wf.notes[PROGRAM] == before


def test_migration_fills_only_live_model_facts_and_preserves_every_old_field():
    note = root([(1, "stopped"), (2, "running")])
    note = note.replace("opencode_session_id: null", 'opencode_session_id: "ses_current"', 2)
    note = note.replace("bound after the title is verified",
                        "model openai/gpt-6.1-sol variant xhigh", 1)
    wf = FakeWorkflowy(note)
    before = registry.live_registry(note)[1]
    assert asyncio.run(registry.fill_live_models(wf, PROGRAM)) == [2]
    after = registry.live_registry(wf.notes[PROGRAM])[1]
    assert after[0] == before[0]
    assert {key: value for key, value in after[1].items() if key != "execution"} == before[1]
    assert after[1]["execution"]["model"] == "openai/gpt-6.1-sol"
    assert after[1]["execution"]["variant"] == "xhigh"


def test_unchanged_allocator_reads_the_model_after_every_live_row_closes():
    import oc_allocator_statements
    note = root([(1, "running")]).replace(
        "opencode_session_id: null",
        'execution: {backend: claude, id: "cc-11111111-1111-4111-8111-111111111111", '
        'model: "anthropic/claude-opus-5-5", variant: xhigh}')
    note += "\n```yaml\npolicy:\n  profile: quick\n  worker: quick-sol61-xhigh\n```\n"
    wf = FakeWorkflowy(note)
    before = asyncio.run(oc_allocator_statements._program(wf, PROGRAM))
    asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[1]))
    raw_note = wf.notes[PROGRAM]
    assert oc_common.extract_yaml_block(raw_note, "program_interface", history=False)["program_interface"]["sessions"] == []
    after = asyncio.run(oc_allocator_statements._program(wf, PROGRAM))
    assert after["conductor_model"] == before["conductor_model"] == "anthropic/claude-opus-5-5#xhigh"
    assert wf.notes[PROGRAM] == raw_note
    # A new row / close round trip never serializes the compatibility projection back into the root.
    number = asyncio.run(registry.register(wf, PROGRAM, authority="Dan", session_id="ses_next"))["number"]
    assert number == 2 and [row["number"] for row in registry.live_registry(wf.notes[PROGRAM])[1]] == [2]
    asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[2]))
    assert registry.live_registry(wf.notes[PROGRAM])[1] == []
    assert [row["number"] for row in oc_common.registry_rows(wf.notes[PROGRAM])] == [1, 2]


def test_allocator_compatibility_failure_warns_once_and_returns_live_rows(monkeypatch, capsys):
    note = root([(2, "running")], pointer=True)
    calls = []

    class Broken:
        async def __aenter__(self):
            calls.append("open")
            return self

        async def __aexit__(self, *args):
            pass

        async def read_note(self, handle):
            raise OSError("The archive is unavailable")

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", Broken)
    for _ in range(2):
        parsed = oc_common.extract_yaml_block(note, "program_interface")
        assert [row["number"] for row in parsed["program_interface"]["sessions"]] == [2]
    assert calls == ["open"]
    assert capsys.readouterr().err.count("Warning: registry history") == 1


def test_daily_cut_keeps_the_untagged_registry_fixture_even_when_finished():
    import oc_archive_cut as cut
    from test_oc_archive_cut import row
    from test_oc_archive_frozen import ripe_facts
    archive_note = (registry.ARCHIVE_KEY + ':\n  schema_version: 1\n  program: "[ap:ROOT]"\n  sessions:\n'
                    + compose_row(9, "resume", False, "Dan", ["[ap:BRIEF1]"], "    "))
    fixture = row(1, registry.ARCHIVE_TITLE, ap=ARCHIVE, note=archive_note)
    plan = cut.plan_cut({"uuid": "root"}, [fixture], ripe_facts([]),
                        interface={registry.POINTER: ARCHIVE, "sessions": []})
    # The registry fixture is not a frozen root, so the cut never moves it, tagged or not.
    assert plan["program"] == [] and plan["stays"] == [] and plan["candidates"] == []
    assert plan["number"] == 9  # the earlier-record Dock's number still comes from the full registry
    assert plan["summary"]["eligible"]["nodes"] == 0
    assert plan["summary"]["kept"]["by_reason"]["not frozen"]["nodes"] == 2  # the program root too


def test_registry_read_drops_duplicate_sessions_and_caps_closed_rows(monkeypatch, capsys):
    rows = [(n, "stopped") for n in range(1, 10)] + [(10, "running")]
    wf = FakeWorkflowy(root(rows))
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: wf)

    def cli(*argv):
        monkeypatch.setattr(registry.sys, "argv", ["oc_registry.py", "read", PROGRAM, *argv])
        registry.main()
        return json.loads(capsys.readouterr().out)

    default = cli()
    assert "sessions" not in default["program_interface"]
    assert default["sessions_total"] == 10
    assert [row["number"] for row in default["sessions"]] == [5, 6, 7, 8, 9, 10]
    assert default["sessions_omitted"] == 4
    assert default["more"] == "+4 more closed · --all"

    full = cli("--all")
    assert "sessions" not in full["program_interface"]
    assert full["sessions_total"] == 10
    assert [row["number"] for row in full["sessions"]] == list(range(1, 11))
    assert "sessions_omitted" not in full and "more" not in full

    one = cli("--number", "2")
    assert "sessions" not in one["program_interface"]
    assert one["sessions_total"] == 10
    assert [row["number"] for row in one["sessions"]] == [2]
    assert "sessions_omitted" not in one and "more" not in one

    # Boundary: at or below DEFAULT_CLOSED_LIMIT emits no cap fields.
    small = registry.format_read_result({"schema_version": 1, "sessions": []},
                                        [{"number": n, "state": "stopped"} for n in range(1, 6)]
                                        + [{"number": 6, "state": "running"}])
    assert [row["number"] for row in small["sessions"]] == [1, 2, 3, 4, 5, 6]
    assert "sessions_omitted" not in small and "more" not in small
