"""Failing-first production-owner proofs for [ap:UK2KKU] rev 2 (intake [ap:PTVHEK]).

Proves that:
1. All 9 Workflowy-using worker and Desk-run profiles compose strictly from the ONE
   maintained fragment `agents/prompts/fragments/missing_workflowy_mcp_stop.md`
   carrying the expanded absolute `oc.sh card --failed --covers M-<n> --note 'Workflowy MCP unavailable' --close`
   command, with zero competing plain-text-only stop directives and zero deleted
   `waiting_mail_pending` fallback prose.
2. `agy_cast_worker` (the `oc.sh step` / `oc_seat.prepare_launch_inputs("antigravity", mode="cast")`
   path of `agy-5f2fc021`) wires `antigravity/worker_native_workflowy_tools.md` instead of
   splicing `quick_native_workflowy_tools.md`, while the 3 `desk-grill` profiles exclude the
   Workflowy stop fragment.
3. Executing the exact taught `oc.sh card --failed --covers M-<n> --note 'Workflowy MCP unavailable' --close`
   stop on a private Store immediately makes `messages.evaluate_wake` fire `(True, "covered:failed", None)`
   on the starter's canonical `covered:<n>` ring and delivers `stop_note: Workflowy MCP unavailable`.
"""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import re
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from engine import identity
from engine.msg.worker import compose_delivered_text
from engine.room import _SnapshotTx
from engine.state import VALID_EXTENSION_INTERFACES, cutover, messages, programs as state_programs
from engine.store import Store
import oc_backend
import oc_card
import oc_seat
import prompt_composer
import published_source


WORKFLOWY_WORKER_AND_DESK_RUN_PROFILES = (
    "opencode_worker_doctrine",
    "opencode_quick_doctrine",
    "opencode_desk_run",
    "claude_quick_worker",
    "claude_cast_worker",
    "claude_desk_run",
    "agy_quick_worker",
    "agy_cast_worker",
    "agy_desk_run",
)
DESK_GRILL_PROFILES = (
    "opencode_desk_grill",
    "claude_desk_grill",
    "agy_desk_grill",
)
COMPETING_PLAIN_TEXT_STOPS = (
    "reply in one line that they are unavailable and stop",
    "report that fact in one line and stop",
    "say so in one line and stop",
)
FRAGMENT_REL = Path("agents/prompts/fragments/missing_workflowy_mcp_stop.md")
UNEXPANDED_TOKEN_RE = re.compile(r"\{\{OC_(?:SEAT|SH)\}\}")


def _expected_card_command() -> str:
    oc_sh = published_source.stable_entry("scripts/oc.sh", origin=prompt_composer.__file__)
    return f"bash {oc_sh} card --failed --covers M-<n> --note 'Workflowy MCP unavailable' --close"


@pytest.mark.parametrize("profile", WORKFLOWY_WORKER_AND_DESK_RUN_PROFILES)
def test_nine_workflowy_worker_and_desk_run_profiles_share_one_stop_fragment(profile):
    assert prompt_composer.check_all_profiles() == []
    rec = prompt_composer.compose(profile, strict=True)
    text = rec["text"]
    fragment_path = (REPO / FRAGMENT_REL).resolve()

    source_paths = [Path(item["path"]).resolve() for item in rec["sources"]]
    assert source_paths.count(fragment_path) == 1, f"{profile}: expected one {FRAGMENT_REL} source"
    assert text.count("## Missing Workflowy MCP stop") == 1, f"{profile}: expected one stop heading"
    assert _expected_card_command() in text, f"{profile}: missing expanded oc.sh card --failed command"
    assert "(omit `--close` if your instructions keep this session open)" in text
    assert "waiting_mail_pending" not in text
    assert not UNEXPANDED_TOKEN_RE.search(text)
    assert not prompt_composer.LEAK_RE.search(text)
    assert rec["warnings"] == [] and rec["drifted"] == []

    normalized = " ".join(text.split())
    for phrase in COMPETING_PLAIN_TEXT_STOPS:
        assert phrase not in normalized, f"{profile}: competing plain-text stop left behind: {phrase!r}"


def test_agy_cast_worker_uses_worker_workflowy_fragment_and_desk_grill_excludes_fragment():
    prepared = oc_seat.prepare_launch_inputs(
        "antigravity",
        mode="cast",
        model="antigravity/gemini-4-neon",
        variant="xhigh",
    )
    prompt = prepared["system_prompt"]
    assert (
        "1. **Check that the native Workflowy MCP tool `mcp_workflowy_node` "
        "(or lazy `call_mcp_tool` for `workflowy`) is in your tool list.**"
    ) in prompt
    assert "Read it first, in full, through mcp_workflowy_node" not in prompt
    assert prompt.count("## Missing Workflowy MCP stop") == 1
    assert _expected_card_command() in prompt

    fragment_path = (REPO / FRAGMENT_REL).resolve()
    for profile in DESK_GRILL_PROFILES:
        rec = prompt_composer.compose(profile, strict=True)
        source_paths = [Path(item["path"]).resolve() for item in rec["sources"]]
        assert fragment_path not in source_paths, f"{profile}: desk-grill must not include {FRAGMENT_REL}"
        assert "## Missing Workflowy MCP stop" not in rec["text"]
        assert "say so in one line and stop" not in " ".join(rec["text"].split())


def test_card_failed_with_close_fires_covered_ring_with_stop_note(tmp_path, monkeypatch):
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    try:
        exts = identity.load_extension_fillers()
        required = {"state", "operations", "login", "neon_gate", "alloc"}
        for iface in VALID_EXTENSION_INTERFACES:
            for piece, _hook in exts.hooks_for(iface):
                required.update(exts.store_modules_for(piece, iface))
        for name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
            if name in required:
                ensure_fn(store)

        prog_id = "[ap:PTVPRG]"
        lead_id = "ses_ptv_lead111111"
        worker_id = "agy-ptv-worker-1111-4111-8111-111111111111"
        binding = "ptv-worker-binding-token"
        binding_sha = hashlib.sha256(binding.encode("utf-8")).hexdigest()
        now = 1_797_900_000.0

        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, row, program, program_kind, seat, holds_seat,
                    close_on_done, covered_seq, live_state, started_at)
                   VALUES (?, 'opencode', 'conductor', 'CONDUCTOR', ?, 'program', ?, 1,
                           0, 0, 'running', ?)""",
                (lead_id, prog_id, f"program:{prog_id}", now),
            )
            state_programs.birth(
                tx,
                id=prog_id,
                kind="full",
                title="PTVHEK wake proof",
                started_by=lead_id,
                excluded_families=[],
                env={"OPENCODE_SESSION_ID": lead_id},
                now=now,
            )
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, row, program, program_kind, parent, socket,
                    holds_seat, generation, pid, pid_start, boot_id, binding_sha256,
                    close_on_done, covered_seq, live_state, started_at)
                   VALUES (?, 'antigravity', 'worker', 'IMPL.merge', ?, 'program', ?, '[ap:7KN9MF]',
                           0, 1, 42424, 999999, 'private-boot', ?, 1, 0, 'running', ?)""",
                (worker_id, prog_id, lead_id, binding_sha, now),
            )
            m1, _ = messages.insert_message(
                tx,
                key="ptvhek:m1",
                kind="steer",
                sender=lead_id,
                to=worker_id,
                body="Step dispatch (worker) for program [ap:PTVPRG] · socket [ap:7KN9MF]",
                delivery="steer",
                now=now,
            )
            m1_id = int(m1["id"])
            tx.execute(
                """UPDATE messages
                   SET state = 'passed', passed_to = ?, passed_seq = 1,
                       passed_at = ?, generation = 1
                   WHERE id = ?""",
                (worker_id, now + 1.0, m1_id),
            )
            ring, _ = messages.insert_message(
                tx,
                key=f"ring:program:{prog_id}:{m1_id}",
                kind="ring",
                sender=lead_id,
                to=f"program:{prog_id}",
                body=f"session {worker_id} wake on M-{m1_id}",
                wake=f"covered:{m1_id}",
                delivery="steer",
                now=now + 1.0,
            )
            ring_id = int(ring["id"])

        host_calls: list[tuple[str, dict[str, object]]] = []

        class _StubHost:
            def call(self, method: str, **params: object) -> dict[str, object]:
                host_calls.append((method, dict(params)))
                return {"status": "deferred", "stop_id": params.get("stop_id")}

        monkeypatch.setattr(oc_backend, "connect", lambda **_kw: _StubHost())
        args = oc_card.stop_parser().parse_args(
            [
                "--failed",
                "--covers",
                f"M-{m1_id}",
                "--note",
                "Workflowy MCP unavailable",
                "--close",
            ]
        )
        rc = asyncio.run(
            oc_card.run_stop(
                args,
                store=store,
                env={
                    "OPENCODE_SESSION_ID": worker_id,
                    "AGY_CONTEXT_GENERATION": "1",
                    "AGY_CONTEXT_BINDING": binding,
                },
            )
        )
        assert rc == 0
        assert len(host_calls) == 1
        method, params = host_calls[0]
        assert method == "antigravity"
        assert params["operation"] == "close"
        assert params["session_id"] == worker_id
        assert params["generation"] == 1
        assert isinstance(params["stop_id"], str) and params["stop_id"]

        ring_row = dict(store.read("SELECT * FROM messages WHERE id = ?", (ring_id,))[0])
        with store.read_snapshot() as snapshot:
            tx = _SnapshotTx(snapshot)
            assert messages.evaluate_wake(tx, ring_row, now=now + 5.0) == (
                True,
                "covered:failed",
                None,
            )
            delivered = compose_delivered_text(
                ring_row, ring_row, rang_on="covered:failed", tx=tx
            )
        assert "(rang_on: covered:failed)" in delivered
        assert "stop_note: Workflowy MCP unavailable" in delivered
    finally:
        store.close()
