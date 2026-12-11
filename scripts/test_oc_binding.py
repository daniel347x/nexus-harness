"""Offline unit tests for oc_binding (Piece A1): Claude, OpenCode, and Antigravity registry bindings."""
import pytest

import oc_binding as B

AGY_1 = "agy-12345678-1234-4234-8234-1234567890ab"
AGY_2 = "agy-99990000-2222-4000-8000-000000000002"
CC_1 = "cc-12345678-1234-4234-8234-1234567890ab"


def test_row_binding_accepts_antigravity_execution_and_keeps_existing_backends():
    row = {"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}, "state": "running"}
    assert B.row_binding(row) == ("antigravity", AGY_1)
    assert B.row_session_id(row) == AGY_1
    assert B.row_backend(row) == "antigravity"
    assert not B.is_reservation({**row, "state": "registered"})

    # Null/unset legacy opencode_session_id alongside execution: antigravity stays valid
    for unset in (None, "", "null", "~"):
        r = {"opencode_session_id": unset, "execution": {"backend": "antigravity", "id": AGY_2}}
        assert B.row_binding(r) == ("antigravity", AGY_2)
        assert B.row_session_id(r) == AGY_2
        assert B.row_backend(r) == "antigravity"

    # Case-insensitive backend key matching Claude's behaviour
    assert B.row_binding({"execution": {"backend": "Antigravity", "id": AGY_1}}) == ("antigravity", AGY_1)

    # Unchanged Claude, OpenCode, and unbound rows
    assert B.row_binding({"opencode_session_id": "ses_abc", "state": "stopped"}) == ("opencode", "ses_abc")
    assert B.row_binding({"opencode_session_id": CC_1}) == ("claude", CC_1)
    assert B.row_binding({"execution": {"backend": "claude", "id": CC_1}}) == ("claude", CC_1)
    assert B.row_binding({"opencode_session_id": None, "state": "registered"}) is None
    assert B.row_session_id({"opencode_session_id": None}) is None
    assert B.row_backend({"opencode_session_id": None}) is None
    assert B.is_reservation({"opencode_session_id": None, "state": "registered"})


@pytest.mark.parametrize("row", [
    # MOU3W0 MUST DISPOSITION: never accept an agy- id in the legacy opencode_session_id field
    {"opencode_session_id": AGY_1},
    {"opencode_session_id": AGY_1, "state": "registered"},
    {"opencode_session_id": "agy-short"},
    {"opencode_session_id": AGY_1.upper()},
    # Pairing execution: antigravity with ANY non-null legacy opencode_session_id is invalid
    {"opencode_session_id": AGY_1, "execution": {"backend": "antigravity", "id": AGY_1}},
    {"opencode_session_id": "ses_other", "execution": {"backend": "antigravity", "id": AGY_1}},
    # Malformed antigravity execution ids
    {"execution": {"backend": "antigravity", "id": "agy-not-a-uuid"}},
    {"execution": {"backend": "antigravity", "id": "12345678-1234-4234-8234-1234567890ab"}},
    {"execution": {"backend": "antigravity", "id": CC_1}},
    {"execution": {"backend": "antigravity", "id": "ses_abc"}},
    {"execution": {"backend": "antigravity", "id": ""}},
    {"execution": {"backend": "antigravity"}},
    {"execution": {"backend": "antigravity", "id": AGY_1.upper()}},
    {"execution": AGY_1},
])
def test_row_binding_rejects_legacy_agy_and_malformed_antigravity_rows_as_invalid(row):
    binding = B.row_binding(row)
    assert binding is not None and binding[0] == "invalid", (row, binding)
    assert B.row_backend(row) == "invalid"


def test_a_bare_uuid_or_malformed_legacy_id_is_invalid_not_opencode():
    """WO-2/F3: the legacy field's classifier delegates to the one session codec."""
    bare = "264034ef-5869-4883-96a3-67129eb9dfbe"
    assert B.row_binding({"opencode_session_id": bare}) == ("invalid", bare)
    assert B.row_binding({"opencode_session_id": "cc-not-a-uuid"}) == ("invalid", "cc-not-a-uuid")
    assert B.row_backend({"opencode_session_id": bare}) == "invalid"
    assert B.row_session_id({"opencode_session_id": bare}) is None
    assert B.row_session_id(row) is None
    assert not B.is_reservation({**row, "state": "registered"})
