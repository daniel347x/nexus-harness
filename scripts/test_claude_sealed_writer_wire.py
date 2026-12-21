"""CLI upgrade wire-capture guard for sealed_writer structured user cache blocks.

Tests both:
1. Pure request-shape verification logic (catching >4 breakpoints, stripped/altered caller cache_control,
   TTL-sandwich mismatches, and flattened string user content).
2. Credential-free, zero-network loopback wire capture against the real installed Claude Code binary
   using `launch.build_launch(..., sealed_writer=True)` and `launch.format_one_shot_user_content(...)`.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from claude_headless import launch as launch_mod  # noqa: E402
import oc_upgrade_checks  # noqa: E402


EXPECTED_BLOCKS = [
    {"text": "===== CHAT HISTORY =====\n[USER]\nTurn 0"},
    {"text": "\n\n---\n\n[ASSISTANT]\nTurn 1", "cache": True},
    {"text": "\n</chat-history>\n\nDraft tail"},
]


def _good_wire_body() -> dict:
    return {
        "system": [
            {"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.353.abc"},
            {"type": "text", "text": "SDK preamble", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
            {"type": "text", "text": "Sealed system prompt", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
        ],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": EXPECTED_BLOCKS[0]["text"]},
                    {
                        "type": "text",
                        "text": EXPECTED_BLOCKS[1]["text"],
                        "cache_control": {"type": "ephemeral", "ttl": "1h"},
                    },
                    {"type": "text", "text": EXPECTED_BLOCKS[2]["text"]},
                ],
            },
            {
                "role": "system",
                "content": [
                    {"type": "text", "text": "# Environment\n...", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
                ],
            },
        ],
    }


def test_verify_sealed_writer_wire_body_accepts_valid_4_breakpoint_1h_payload() -> None:
    res = oc_upgrade_checks.verify_sealed_writer_wire_body(_good_wire_body(), expected_blocks=EXPECTED_BLOCKS)
    assert res["ok"] is True, res
    assert res["total_breakpoints"] == 4
    assert res["user_breakpoints"] == 1
    assert res["ttls"] == ["1h", "1h", "1h", "1h"]


def test_verify_sealed_writer_wire_body_catches_breakpoint_budget_and_ttl_and_stripping_regressions() -> None:
    # 1. >4 total breakpoints (e.g. CLI adds another internal breakpoint).
    over_budget = _good_wire_body()
    over_budget["system"][0]["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
    res_over = oc_upgrade_checks.verify_sealed_writer_wire_body(over_budget, expected_blocks=EXPECTED_BLOCKS)
    assert res_over["ok"] is False
    assert "4" in (res_over.get("reason") or "")

    # 2. Caller cache_control stripped from msg[0].
    stripped = _good_wire_body()
    del stripped["messages"][0]["content"][1]["cache_control"]
    res_stripped = oc_upgrade_checks.verify_sealed_writer_wire_body(stripped, expected_blocks=EXPECTED_BLOCKS)
    assert res_stripped["ok"] is False

    # 3. CLI emits 5m / omitted ttl on a CLI breakpoint (TTL-sandwich regression).
    ttl_drift = _good_wire_body()
    ttl_drift["system"][2]["cache_control"] = {"type": "ephemeral"}
    res_ttl = oc_upgrade_checks.verify_sealed_writer_wire_body(ttl_drift, expected_blocks=EXPECTED_BLOCKS)
    assert res_ttl["ok"] is False
    assert "ttl" in (res_ttl.get("reason") or "").lower()

    # 4. User content flattened back into a plain string.
    flattened = _good_wire_body()
    flattened["messages"][0]["content"] = "".join(b["text"] for b in EXPECTED_BLOCKS)
    res_flat = oc_upgrade_checks.verify_sealed_writer_wire_body(flattened, expected_blocks=EXPECTED_BLOCKS)
    assert res_flat["ok"] is False


@pytest.mark.skipif(
    os.name != "posix" or not Path(launch_mod.CLI).exists(),
    reason="requires installed Linux Claude Code CLI binary",
)
def test_installed_claude_cli_sealed_writer_wire_capture_guard() -> None:
    """Zero-network loopback capture of the real installed Claude CLI binary via build_launch(sealed_writer=True)."""
    res = oc_upgrade_checks.check_claude_sealed_writer_wire(Path(launch_mod.CLI))
    assert res["ok"] is True, res
    assert res["total_breakpoints"] <= 4
    assert res["user_breakpoints"] == 1
    assert all(ttl == "1h" for ttl in res["ttls"])
