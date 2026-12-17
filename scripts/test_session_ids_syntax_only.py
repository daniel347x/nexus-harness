"""Unit 2 checkpoint 2d tests for syntax-only `session_ids.py`."""
from __future__ import annotations

import dataclasses
import pytest

import session_ids


def test_no_backend_field_or_function():
    assert not hasattr(session_ids, "PREFIX_TO_BACKEND")
    assert not hasattr(session_ids, "backend_of")
    assert not hasattr(session_ids, "backend_of_or_none")

    field_names = [f.name for f in dataclasses.fields(session_ids.SessionRef)]
    assert "backend" not in field_names
    assert field_names == ["prefix", "native_id", "canonical_id", "agent_id"]

    cc = session_ids.parse_session_id("cc-12345678-1234-1234-1234-123456789abc")
    assert cc.prefix == "cc-"
    assert cc.native_id == "12345678-1234-1234-1234-123456789abc"
    assert not hasattr(cc, "backend")

    agy = session_ids.parse_session_id("agy-12345678-1234-1234-1234-123456789abc")
    assert agy.prefix == "agy-"

    oc = session_ids.parse_session_id("ses_abcd1234")
    assert oc.prefix == "ses_"

    with pytest.raises(ValueError):
        session_ids.parse_session_id("12345678-1234-1234-1234-123456789abc")

    # format_session_id takes an already-known engine name from Room / backend_for
    assert session_ids.format_session_id("claude", "12345678-1234-1234-1234-123456789abc") == (
        "cc-12345678-1234-1234-1234-123456789abc"
    )
    assert session_ids.format_session_id("antigravity", "12345678-1234-1234-1234-123456789abc") == (
        "agy-12345678-1234-1234-1234-123456789abc"
    )
    assert session_ids.format_session_id("opencode", "ses_abcd1234") == "ses_abcd1234"

    desc = session_ids.grammar_descriptor()
    assert "backends" not in desc
    assert "prefix_to_backend" not in desc
    assert desc["prefixes"] == ["cc-", "agy-", "ses_"]
