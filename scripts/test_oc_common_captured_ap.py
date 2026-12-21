"""The capture handle comes only from an acknowledged mutation's detail.ap_id."""
import json

import pytest

import oc_common
from workflowy_invocation import WorkflowyToolError


@pytest.mark.parametrize(
    "reply",
    [
        "[ap:ABC123]",
        json.dumps([]),
        {"success": True, "detail": {"ap_id": "[ap:ABC123]"}},
        json.dumps({"detail": {"ap_id": "[ap:ABC123]"}}),
        json.dumps({"success": 1, "detail": {"ap_id": "[ap:ABC123]"}}),
        json.dumps({"success": True, "detail": {
            "_source": {"content": {"name": "About [ap:X36V6H]", "note_chars": 0}},
        }}),
        json.dumps({"success": True, "ap_id": "[ap:ABC123]"}),
        json.dumps({"success": True, "detail": {"ap_id": "ABC123"}}),
        json.dumps({"success": True, "detail": []}),
        json.dumps({"success": True, "detail": {"ap_id": 123}}),
        json.dumps({"success": True, "detail": {"ap_id": ""}}),
        json.dumps({"success": True, "detail": {"ap_id": "2dcf692b-891d-43c4-9fe1-eccec342b640"}}),
    ],
)
def test_captured_ap_refuses_without_a_structured_acknowledged_handle(reply):
    with pytest.raises(WorkflowyToolError):
        oc_common.captured_ap(reply)


def test_captured_ap_preserves_the_nexus_error_code():
    reply = json.dumps({
        "success": False,
        "error": {"code": "frozen_target", "message": "The destination is frozen"},
        "detail": {"ap_id": "[ap:ABC123]"},
    })
    with pytest.raises(WorkflowyToolError, match="point.capture not acknowledged") as caught:
        oc_common.captured_ap(reply)
    assert caught.value.code == "frozen_target"


def test_captured_ap_missing_handle_reports_an_unknown_outcome():
    reply = json.dumps({
        "success": True,
        "ap_id": "[ap:ABC123]",
        "detail": {"_source": {"content": {"name": "About [ap:X36V6H]"}}},
    })
    with pytest.raises(
        WorkflowyToolError,
        match="acknowledged without detail.ap_id; whether a page was created is not known",
    ):
        oc_common.captured_ap(reply)


def test_captured_ap_returns_only_the_canonical_detail_handle():
    reply = json.dumps({
        "success": True, "operation": "anchor.point.capture", "changed": True, "warnings": [],
        "ap_id": "[ap:ABC123]",
        "detail": {
            "success": True, "nodes_created": 1,
            "root_node_ids": ["2dcf692b-891d-43c4-9fe1-eccec342b640"],
            "_source": {"content": {"name": "About [ap:X36V6H]", "note_chars": 0}},
            "ap_id": "[ap:88gvjh]", "uuid": "2dcf692b-891d-43c4-9fe1-eccec342b640",
        },
    })
    assert reply.index("[ap:X36V6H]") < reply.index("[ap:88gvjh]")
    assert oc_common.captured_ap(reply) == "[ap:88GVJH]"
