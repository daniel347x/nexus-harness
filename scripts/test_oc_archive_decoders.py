"""Source-aware handles and keep-list history: isolated, inline records only."""
import pytest
import oc_archive_inventory as I
import oc_archive_cut as A


def row(identifier, ap, note="", **kw):
    return {"id": identifier, "uuid": identifier, "name": f"[ap:{ap}] record", "note": note, **kw}


def state_note(body):
    return "```yaml\nconductor_state:\n" + body + "\n```"


@pytest.mark.parametrize("handle", ["[ap:ABC123]", "ABC123", "abc123", "ap:ABC123", "[ABC123]",
                                         "1234abcd", "1234abcd-1", "1234abcd111122223333444444444444",
                                         "1234abcd-1111-2222-3333-444444444444"])
def test_handle_forms_and_no_name_prefix_fallback(handle):
    r = row("1234abcd-1111-2222-3333-444444444444", "ABC123")
    index = I.HandleIndex([row("other", "OTHER", name="[ap:OTHER] cites [ap:ABC123]"), r])
    warnings = []
    assert index.resolve(handle, warnings)["id"] == r["id"]
    assert warnings == []


def test_bare_ap_first_but_eight_hex_uuid_convention_ambiguity_and_missing():
    rows = [row("c1", "ABCDE1"), row("abcde111-1111-2222-3333-444444444444", "OTHER"),
            row("c2", "ABCDE111"), row("deadbeef-1111-2222-3333-444444444444", "DUP"),
            row("deadbeef-9999-2222-3333-444444444444", "DUP")]
    index, warnings = I.HandleIndex(rows), []
    assert index.resolve("ABCDE1")["id"] == "c1"
    assert index.resolve("abcde111")["id"].startswith("abcde111-")
    assert index.resolve("[ap:ABCDE111]")["id"] == "c2"
    assert index.resolve("deadbeef", warnings) is None
    assert index.resolve("[ap:DUP]", warnings) is None
    assert index.resolve("[ap:MISSING]", warnings) is None
    assert len(warnings) == 3 and all("ambiguous" in w for w in warnings[:2])
    assert "not found" in warnings[-1]


def test_handle_field_multi_entries_and_prose_is_not_mined():
    assert A.handles("ABC123 Ledger, [ap:DEF456] state, 01234567 notes") == ["ABC123", "[ap:DEF456]", "01234567"]
    assert A.handles({"what": "[ap:DECOY]", "role": "7533d65f"}) == []
    assert A.handles({"handle": "ABC123"}) == ["ABC123"]


def test_yaml_numeric_and_octal_handles_keep_source_spelling():
    note = state_note("  version: 37\n  keep_writable: {written: '2026-10-28T18:22Z', nodes: [12345678, 01234567, ABC123]}\n"
                      "  active_scopes: [01234567]\n  in_flight: [{socket: 01234567, resolved: true}]")
    state = I.decode_record(note, "conductor_state")
    assert state["keep_writable"]["nodes"] == ["12345678", "01234567", "ABC123"]
    assert state["active_scopes"] == ["01234567"]
    assert state["in_flight"] == [{"socket": "01234567", "resolved": True}]
    assert state["version"] == 37


def test_current_keep_wins_and_history_supplies_only_keep_newest_written_version():
    old = row("h1", "HISTORY1", state_note("  version: 99\n  active_scopes: ['[ap:DECOY]']\n  keep_writable_077: {written: '2026-10-27T09:20Z', nodes: [OLD123]}"), modified_at=999)
    new = row("h2", "HISTORY2", state_note("  version: 1\n  keep_writable_078: {written: '2026-10-28T09:20Z', nodes: ['ABC123 one, [ap:DEF456] two']}"), modified_at=1)
    tie = row("h3", "HISTORY3", state_note("  keep_writable_079: {written: '2026-10-28T09:20Z', nodes: [NEW123]}"))
    decoy = row("not-state", "DECOY", "ConductorState history: keep_writable nodes [ap:UNSAFE]")
    state = {"active_scopes_127": "[ap:LIVE] now", "pruned_934": "[ap:HISTORY1], [ap:HISTORY2], [ap:HISTORY3], [ap:DECOY]"}
    decoded = I.decode_cut_state(state, [old, new, tie, decoy])
    assert decoded["keep"]["nodes"] == ["NEW123"] and decoded["keep_source"] == "h3:conductor_state:keep_writable_079"
    assert decoded["state"]["active_scopes_127"] == "[ap:LIVE] now"
    assert "active_scopes" not in decoded["state"]
    current = {"written": "2026-10-01T00:00Z", "nodes": ["CURRENT"]}
    decoded = I.decode_cut_state({**state, "keep_writable": current}, [old, new, tie])
    assert decoded["keep"] == current and decoded["keep_source"] == "live"


@pytest.mark.parametrize("state", [None, {}, {"keep_writable": None}, {"keep_writable": {"written": "no", "nodes": []}},
                                  {"keep_writable": {"written": 100, "nodes": "[ap:ABC123]"}}])
def test_missing_malformed_state_is_reported_not_empty(state):
    decoded = I.decode_cut_state(state, [])
    assert decoded["keep"] is None
    assert any("keep_writable_missing" in w for w in decoded["warnings"])


def test_history_multi_handle_keep_entries_resolve_every_target_and_warn_each_failure():
    history = row("h", "HISTORY", state_note("  keep_writable_077: {written: '2026-10-28T09:20Z', nodes: ['[ap:ABC123] Ledger, [ap:DEF456] state, 12345678 notes', '[ap:MISSING]', 42]}"), in_program=False)
    targets = [row("a", "ABC123", parent_id="root"), row("b", "DEF456", parent_id="root"),
               row("12345678-1111-2222-3333-444444444444", "NOTES", parent_id="root")]
    plan = A.plan_cut({"uuid": "root"}, [*targets, history], {}, {"pruned": "[ap:HISTORY]"})
    assert plan["program"] == []
    assert {e["row"]["uuid"] for e in plan["stays"]} == {"root", *(r["uuid"] for r in targets)}
    assert any("[ap:MISSING] not found" in w for w in plan["warnings"])
    assert any("no handle in entry '42'" in w for w in plan["warnings"])


def test_mci_version_prune_named_history_record_not_title_or_prose():
    note = "# prior state\n```yaml\nconductor_state_v933_pruned:\n  version: 933\n  active_scopes: ['[ap:STALE]']\n  keep_writable_077: {written: '2026-10-28T09:20Z', nodes: [ABC123]}\n```\n\n```yaml\nconductor_state_v994_pruned:\n  active_scopes_125: '[ap:STALE]'\n```"
    history = row("history", "CV1Z6B", note)
    output = I.decode_cut_state({"active_scopes_127": "57c0f0fd", "pruned_934": "moved to [ap:CV1Z6B]"}, [history])
    assert output["keep"]["nodes"] == ["ABC123"]
    assert output["keep_source"] == "history:conductor_state_v933_pruned:keep_writable_077"
    assert output["state"]["active_scopes_127"] == "57c0f0fd" and "active_scopes" not in output["state"]
    assert not I.is_keep_history("ConductorState keep_writable_077: ABC123")


def test_keep_ambiguity_never_takes_first_and_null_entry_is_reported():
    rows = [row("deadbeef-1111-2222-3333-444444444444", "ONE", note="## Result\ndone", parent_id="root"),
            row("deadbeef-9999-2222-3333-444444444444", "TWO", note="## Result\ndone", parent_id="root")]
    output = A.plan_cut({"uuid": "root"}, rows, {}, {"active_scopes": [], "keep_writable": {"written": 1, "nodes": ["deadbeef", None]}})
    assert output["program"] == []
    assert any("ambiguous" in w for w in output["warnings"])
    assert any("no handle in entry None" in w for w in output["warnings"])


def test_numeric_gate_scope_certification_and_interface_fixture_fields_keep_lexemes():
    gate_note = "```yaml\ngate_record: {artifact: Consolidation, kind: FINAL, status: accepted, covers: {scope: 01234567, rows: [12345678]}, accepted: {decision: 01234567}, sources: [01234567]}\n```"
    gate = I.decode_record(gate_note, "gate_record")
    assert gate["covers"] == {"scope": "01234567", "rows": ["12345678"]}
    assert gate["accepted"]["decision"] == "01234567" and gate["sources"] == ["01234567"]
    interface = I.decode_record("```yaml\nprogram_interface: {seed: {master_spec: {handle: 01234567}, skyview: null}, sessions: [{number: 1, briefs: [12345678]}]}\n```", "program_interface")
    assert interface["seed"]["master_spec"]["handle"] == "01234567"
    assert interface["seed"]["skyview"] is None
    assert interface["sessions"][0] == {"number": 1, "briefs": ["12345678"]}


def test_space_separated_bare_handles_all_resolve_and_unknown_core_warns():
    rows = [row("a", "ABC123", note="## Result\ndone", parent_id="root"),
            row("b", "DEF456", note="## Result\ndone", parent_id="root"),
            row("c", "MNEMONIC", note="## Result\ndone", parent_id="root")]
    output = A.plan_cut({"uuid": "root"}, rows, {}, {"active_scopes": [], "keep_writable": {"written": 1, "nodes": ["abc123 def456 mnemonic UNKNOWN9 explanatory prose"]}})
    assert output["program"] == []
    tokens = {r["token"] for r in output["tokens_read"] if r["field"] == "keep_writable"}
    assert tokens == {"abc123", "def456", "mnemonic", "UNKNOWN9"}
    assert any("UNKNOWN9 not found" in w for w in output["warnings"])
