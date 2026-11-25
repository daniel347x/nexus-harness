"""Source-aware handles and keep-list history: isolated, inline records only."""
import pytest
import oc_archive_inventory as I
import oc_archive_cut as A
import oc_freeze_sweep as S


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
    assert S.handles("ABC123 Ledger, [ap:DEF456] state, 01234567 notes") == ["ABC123", "[ap:DEF456]", "01234567"]
    assert S.handles({"what": "[ap:DECOY]", "role": "7533d65f"}) == []
    assert S.handles({"handle": "ABC123"}) == ["ABC123"]


def test_yaml_numeric_and_octal_handles_keep_source_spelling():
    note = state_note("  version: 37\n  keep_writable: {written: '2026-10-28T18:22Z', nodes: [12345678, 01234567, ABC123]}\n"
                      "  active_scopes: [01234567]\n  in_flight: [{socket: 01234567, resolved: true}]")
    state = I.decode_record(note, "conductor_state")
    assert state["keep_writable"]["nodes"] == ["12345678", "01234567", "ABC123"]
    assert state["active_scopes"] == ["01234567"]
    assert state["in_flight"] == [{"socket": "01234567", "resolved": True}]
    assert state["version"] == 37


def test_numeric_gate_scope_certification_and_interface_fixture_fields_keep_lexemes():
    gate_note = "```yaml\ngate_record: {artifact: Consolidation, kind: FINAL, status: accepted, covers: {scope: 01234567, rows: [12345678]}, accepted: {decision: 01234567}, sources: [01234567]}\n```"
    gate = I.decode_record(gate_note, "gate_record")
    assert gate["covers"] == {"scope": "01234567", "rows": ["12345678"]}
    assert gate["accepted"]["decision"] == "01234567" and gate["sources"] == ["01234567"]
    interface = I.decode_record("```yaml\nprogram_interface: {seed: {master_spec: {handle: 01234567}, skyview: null}, sessions: [{number: 1, briefs: [12345678]}]}\n```", "program_interface")
    assert interface["seed"]["master_spec"]["handle"] == "01234567"
    assert interface["seed"]["skyview"] is None
    assert interface["sessions"][0] == {"number": 1, "briefs": ["12345678"]}


