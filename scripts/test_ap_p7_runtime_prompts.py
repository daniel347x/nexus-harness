"""Acceptance tests for Tail Packet 2 · AP-P7 (AT-AP12 structural check, AT-AP13).

Effective contract: MigrationSpec §7.4 (`07-s7-EGKO75.md:245`, AT-AP12 structural replacement) and
[ap:TYHEJP] rev 5 (planted-fault suite and AT-AP13).
- AT-AP12:
  1. Structural composition across ALL 19 declared profiles: every profile composes with `strict=True`,
     `prompt_composer.check_all_profiles() == []`, every declared required `@slot` span is present
     and filled, zero unresolved/leaked markers via `prompt_composer.LEAK_RE` (and zero unexpanded
     `{{OC_SEAT}}`/`{{OC_SH}}` tokens), required runtime overlays are included, zero `worker_only_*`
     blocks appear in any Conductor or Manager route, contract keys/ceilings hold, and
     `oc_pocock.py` stays isolated from `seat_prompt`.
  2. Three structural negative mutation proofs at `prompt_composer`'s own interface proving the
     check goes RED when (a) a replacement is reverted to `keep_default`, (b) a required runtime
     overlay is dropped, or (c) a `worker_only_*` span is retained in a Conductor route.
  3. Production-path planted-fault suite injecting all 8 structural fault classes + outer/inner/
     illegal-nesting faults directly into `seat_prompt` and `manager` composers under both
     `strict=False` and `strict=True`.
- AT-AP13: `opencode_server.install_files()` writes marker-free `~/AGENTS.md` and retires the
  managed quick-worker `AGENTS.md`, `oc_backend.native_quick_worker(agent)` keeps bare
  `"model": "gemini-4-neon"` without the removed routing `doctrine_source` field (composer
  metadata remains the doctrine provenance), `scripts/claude_manager_interim.sh` composes
  `opencode_manager` via `prompt_composer` with ZERO leaked `@slot`/`@end` markers before
  appending `claude-runtime-wsl.md`, `agents/AGENTS.md` does not exist, and
  `probe_candidate_config()` refuses broken `@slot` markers.
"""
from __future__ import annotations

import ast
import hashlib
import importlib
import inspect
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import patch

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
SLOTS_TOML = REPO / "config" / "prompt_slots.toml"

LEAKED_MARKER_RE = re.compile(
    r"<!--\s*(?:@(?:slot|end):|/?opencode-only|worker-only:)",
    re.IGNORECASE,
)
UNEXPANDED_TOKEN_RE = re.compile(r"\{\{OC_(?:SEAT|SH)\}\}")
ALL_PROFILES = (
    "opencode_worker_doctrine",
    "opencode_quick_doctrine",
    "opencode_conductor",
    "opencode_manager",
    "opencode_manager_gpt",
    "opencode_desk_run",
    "opencode_desk_grill",
    "claude_quick_worker",
    "claude_cast_worker",
    "claude_conductor",
    "claude_manager",
    "claude_desk_run",
    "claude_desk_grill",
    "agy_quick_worker",
    "agy_cast_worker",
    "agy_conductor",
    "agy_manager",
    "agy_desk_run",
    "agy_desk_grill",
)
CONDUCTOR_AND_MANAGER_ROUTES = frozenset({
    "opencode_conductor",
    "opencode_manager",
    "opencode_manager_gpt",
    "claude_conductor",
    "claude_manager",
    "agy_conductor",
    "agy_manager",
})


def _ensure_paths(*paths: Path) -> None:
    for p in paths:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _import_h22_modules():
    _ensure_paths(SCRIPTS)
    try:
        pc = importlib.import_module("prompt_composer")
        ac = importlib.import_module("agent_catalog")
        mc = importlib.import_module("model_catalog")
    except ImportError as exc:
        pytest.fail(f"missing H21/H22 modules (prompt_composer/agent_catalog/model_catalog): {exc}")
    return pc, ac, mc


def _strip_frontmatter_bytes(raw: bytes) -> str:
    text = raw.decode("utf-8").replace("\r\n", "\n")
    assert text.startswith("---\n")
    end = text.find("\n---\n", 4)
    assert end > 0
    return text[end + 5:]


def _live_worker_only_headings() -> tuple[str, ...]:
    """Extract the live headings inside worker_doctrine.md's worker_only_* spans (zero frozen prose)."""
    src = (REPO / "agents" / "prompts" / "worker_doctrine.md").read_text(encoding="utf-8")
    headings: list[str] = []
    for match in re.finditer(
        r"<!--\s*@slot:(worker_only_\d+)\s*-->(.*?)<!--\s*@end:\1\s*-->",
        src,
        re.DOTALL,
    ):
        for line in match.group(2).splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                headings.append(stripped)
                break
    assert headings, "worker_doctrine.md must declare non-empty worker_only_* spans"
    return tuple(headings)


def _slot_action(entry) -> str:
    return entry["action"] if isinstance(entry, dict) else str(entry)


def _required_top_level_slots(manifest, profile_id: str) -> set[str]:
    """Return every declared required slot that must appear in `slots_applied` for `profile_id`."""
    profile = manifest.profiles[profile_id]
    expected: set[str] = set()
    for part in profile["parts"]:
        doc_id = part.get("doc")
        if not doc_id:
            continue
        doc_slots = manifest.documents[doc_id]["slots"]
        prof_slots = profile["slots"][doc_id]
        omits_worker_only = any(
            spec.get("allow_inner_slots") and _slot_action(prof_slots[sid]) == "omit"
            for sid, spec in doc_slots.items()
        )
        for sid, spec in doc_slots.items():
            if not spec.get("required", False):
                continue
            # When worker_only_* outer slots are omitted (Conductor routes), inner slots nested
            # solely inside those omitted blocks are suppressed by design; top-level slots apply.
            if omits_worker_only and not spec.get("allow_inner_slots") and _slot_action(prof_slots[sid]) == "keep_default":
                continue
            expected.add(sid)
    return expected


def _assert_route_structural(
    route: str,
    text: str,
    *,
    pc,
    manifest,
    rec: dict | None = None,
    worker_only_headings: tuple[str, ...] = (),
    expected_overlay_paths: tuple[str, ...] = (),
) -> None:
    """Assert locked AT-AP12 structural invariants for one composed route (zero frozen byte baselines)."""
    assert text.strip(), f"{route}: composed prompt is empty"
    assert not pc.LEAK_RE.search(text), f"{route}: leaked slot or legacy marker (prompt_composer.LEAK_RE)"
    assert not UNEXPANDED_TOKEN_RE.search(text), f"{route}: unexpanded {{OC_SEAT}}/{{OC_SH}} token"

    profile = manifest.profiles[route]
    if rec is not None:
        assert rec["warnings"] == [], f"{route}: unexpected composition warnings: {rec['warnings']}"
        assert rec["drifted"] == [], f"{route}: unexpected slot drift: {rec['drifted']}"
        assert rec["prompt_sha256"] == hashlib.sha256(rec["text"].encode("utf-8")).hexdigest()
        assert rec.get("sources"), f"{route}: missing sources metadata"
        expected_slots = _required_top_level_slots(manifest, route)
        applied = set(rec["slots_applied"])
        missing_slots = expected_slots - applied
        assert not missing_slots, f"{route}: required slots not applied: {sorted(missing_slots)}"

        source_paths = {Path(item["path"]).resolve() for item in rec["sources"]}
        for rel in expected_overlay_paths:
            expected_path = (REPO / rel).resolve()
            assert expected_path in source_paths, f"{route}: required overlay {rel!r} missing from sources"
        if profile.get("check_residuals", False):
            assert any(
                "agents/prompts/overlays/" in Path(item["path"]).as_posix() and item["path"].endswith("_runtime.md")
                for item in rec["sources"]
            ), f"{route}: adapted native profile missing runtime overlay part"

    if route in CONDUCTOR_AND_MANAGER_ROUTES:
        wd_slots = profile["slots"].get("worker_doctrine", {})
        for sid, action in wd_slots.items():
            if sid.startswith("worker_only_"):
                act_name = _slot_action(action)
                assert act_name == "omit", (
                    f"{route}: worker-only slot {sid!r} must be omitted, got {act_name!r}"
                )
        for heading in worker_only_headings:
            assert heading not in text, f"{route}: worker-only block leaked into {route}: {heading!r}"


# ---------------------------------------------------------------------------
# AT-AP12 · 19-Profile Structural Composition & oc_pocock Isolation
# ---------------------------------------------------------------------------

def test_at_ap12_all_declared_profiles_structural_composition():
    """AT-AP12: ALL 19 declared profiles compose strictly with zero leaked markers, all required slots
    filled, required overlays present, zero worker-only blocks in Conductor/Manager profiles, valid
    contract keys/ceilings, and oc_pocock.py isolated from seat_prompt."""
    pc, ac, mc = _import_h22_modules()
    assert not (REPO / "agents" / "AGENTS.md").exists(), "AP-P7 must delete agents/AGENTS.md"
    assert pc.check_all_profiles() == []

    import opencode_server as s
    from claude_headless import seat_prompt as sp, manager as mg, antigravity as agy

    manifest = pc.load_manifest()
    assert set(manifest.profiles) == set(ALL_PROFILES)
    worker_only_headings = _live_worker_only_headings()
    rendered_oc = s.rendered_agent_bytes()

    # Compose all 19 declared profiles strictly (manager-quick cut by Dan [ap:U2PV19])
    r_oc_wd = pc.compose("opencode_worker_doctrine", strict=True)
    r_oc_qd = pc.compose("opencode_quick_doctrine", strict=True)
    r_oc_cd = pc.compose("opencode_conductor", strict=True)
    r_oc_mg = pc.compose("opencode_manager", strict=True)
    r_oc_mgg = pc.compose("opencode_manager_gpt", strict=True)
    r_oc_dr = pc.compose("opencode_desk_run", strict=True)
    r_oc_dg = pc.compose("opencode_desk_grill", strict=True)
    r_cc_qw = sp.compose_quick_worker_prompt("quick-opus55-high", strict=True)
    r_cc_cw = sp.compose_cast_worker_prompt("opus55", strict=True)
    r_cc_cd = sp.compose_conductor_prompt(strict=True)
    r_cc_mg = mg.compose_manager_prompt(strict=True)
    r_cc_dr = pc.compose("claude_desk_run", strict=True)
    r_cc_dg = pc.compose("claude_desk_grill", strict=True)
    r_ag_qw = agy.compose_quick_worker_prompt("quick-neon-xhigh", strict=True)
    r_ag_cw = pc.compose("agy_cast_worker", strict=True)
    r_ag_cd = sp.compose_agy_conductor_prompt(strict=True)
    r_ag_cd_via_agy = agy.compose_conductor_prompt(strict=True)
    r_ag_mg = mg.compose_agy_manager_prompt(strict=True)
    r_ag_dr = pc.compose("agy_desk_run", strict=True)
    r_ag_dg = pc.compose("agy_desk_grill", strict=True)

    composed_records = {
        "opencode_worker_doctrine": r_oc_wd,
        "opencode_quick_doctrine": r_oc_qd,
        "opencode_conductor": r_oc_cd,
        "opencode_manager": r_oc_mg,
        "opencode_manager_gpt": r_oc_mgg,
        "opencode_desk_run": r_oc_dr,
        "opencode_desk_grill": r_oc_dg,
        "claude_quick_worker": r_cc_qw,
        "claude_cast_worker": r_cc_cw,
        "claude_conductor": r_cc_cd,
        "claude_manager": r_cc_mg,
        "claude_desk_run": r_cc_dr,
        "claude_desk_grill": r_cc_dg,
        "agy_quick_worker": r_ag_qw,
        "agy_cast_worker": r_ag_cw,
        "agy_conductor": r_ag_cd,
        "agy_manager": r_ag_mg,
        "agy_desk_run": r_ag_dr,
        "agy_desk_grill": r_ag_dg,
    }
    for route in ALL_PROFILES:
        overlays = tuple(
            part["path"] for part in manifest.profiles[route]["parts"] if "path" in part
        )
        _assert_route_structural(
            route,
            composed_records[route]["text"],
            pc=pc,
            manifest=manifest,
            rec=composed_records[route],
            worker_only_headings=worker_only_headings,
            expected_overlay_paths=overlays,
        )

    # OpenCode agent_catalog bodies & rendered agent bytes match structural invariants
    for route, agent_name, fname in (
        ("opencode_conductor", "conductor", "conductor.md"),
        ("opencode_manager", "manager", "manager.md"),
        ("opencode_manager_gpt", "manager-gpt", "manager-gpt.md"),
    ):
        body_text = ac.agent_body_text(agent_name)[0]
        _assert_route_structural(route, body_text, pc=pc, manifest=manifest, worker_only_headings=worker_only_headings)
        rendered_body = _strip_frontmatter_bytes(rendered_oc[fname])
        assert rendered_body == body_text, f"{route}: rendered {fname} differs from agent_catalog body"

    # Contract keys & ceilings
    assert r_ag_cd["text"] == r_ag_cd_via_agy["text"]
    assert r_cc_cd["bytes"] <= 26_000 and r_ag_cd["bytes"] <= 26_000
    assert r_ag_qw.get("doctrine_source") and r_ag_cw.get("doctrine_source")
    assert r_ag_mg.get("doctrine_source")

    # oc_pocock.py isolation: zero import of seat_prompt
    pocock_src = (SCRIPTS / "oc_pocock.py").read_text(encoding="utf-8")
    tree = ast.parse(pocock_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any("seat_prompt" in a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert "seat_prompt" not in (node.module or "")


def test_agy_quick_worker_background_test_guidance():
    """The existing native worker route carries notification, not cancellation, guidance once."""
    pc, _, _ = _import_h22_modules()
    from claude_headless import antigravity as agy

    paragraph = (
        "For a long background test command expected to finish, also set run_command "
        "NotificationTimeoutSeconds to a task-appropriate positive duration. It requests a native "
        "notification if the command is still running after WaitMsBeforeAsync and that duration; "
        "it is not a cancellation bound or proof of a stall. Give a runner that can otherwise wait "
        "forever its own appropriate test timeout, such as Node's --test-timeout, and keep "
        "deliberately long work long; use completion or the native notification instead of a "
        "polling loop or a separate status timer."
    )
    direct = pc.compose("agy_quick_worker", strict=True)
    native = agy.compose_quick_worker_prompt("quick-neon-xhigh", strict=True)
    assert direct["text"].count(paragraph) == 1
    assert native["text"] == direct["text"]
    assert direct["warnings"] == native["warnings"] == []
    assert "WaitMsBeforeAsync: 500" in native["text"]
    assert "IsDaemon: false" in native["text"]
    assert native["text"].index("There is no host turn\ndeadline or silence-triggered action.") < native["text"].index(paragraph)
    assert not re.search(r"\d|@slot", paragraph), "The paragraph adds no numeric job cap or slot"

    overlay = "agents/prompts/overlays/agy_quick_runtime.md"
    manifest = pc.load_manifest()
    assert set(manifest.profiles) == set(ALL_PROFILES)
    assert sum(part.get("path") == overlay for part in manifest.profiles["agy_quick_worker"]["parts"]) == 1
    for composed in (direct, native):
        assert sum(Path(item["path"]).resolve() == (REPO / overlay).resolve()
                   for item in composed["sources"]) == 1


def test_at_ap12_negative_mutation_proofs_must_go_red(tmp_path):
    """AT-AP12 (§7.4:245): three structural negative proofs at prompt_composer's own interface
    (reverted replacement, dropped runtime overlay, worker_only_* text retained in a Conductor
    route) MUST fail the structural check."""
    pc, _, _ = _import_h22_modules()
    raw_toml = SLOTS_TOML.read_text(encoding="utf-8")
    worker_only_headings = _live_worker_only_headings()

    def write_manifest(name: str, text: str) -> Path:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return path

    # 1. Reverted replacement: keep_default leaves OpenCode-only text on a check_residuals=true profile
    reverted_line = 'native_grep_glob = { action = "replace", fragment = "agents/prompts/fragments/claude/worker_native_grep_glob.md" }'
    assert reverted_line in raw_toml
    mut_revert = write_manifest(
        "reverted_replacement.toml",
        raw_toml.replace(reverted_line, 'native_grep_glob = "keep_default"', 1),
    )
    with pytest.raises(pc.PromptCompositionError, match="Residual OpenCode-only text"):
        pc.compose("claude_cast_worker", strict=True, manifest_path=mut_revert)

    # 2. Dropped overlay: removing a native profile's required runtime overlay part must fail structural check
    overlay_line = (
        r'  { path = "agents/prompts/overlays/claude_seat_runtime.md", before = "\n\n---\n\n", trim = "strip" },'
        + "\n"
    )
    assert overlay_line in raw_toml
    mut_overlay = write_manifest(
        "dropped_overlay.toml",
        raw_toml.replace(overlay_line, "", 1),
    )
    mut_overlay_manifest = pc.load_manifest(path=mut_overlay)
    rec_overlay = pc.compose("claude_quick_worker", strict=True, manifest_path=mut_overlay)
    with pytest.raises(AssertionError, match="overlay|runtime"):
        _assert_route_structural(
            "claude_quick_worker",
            rec_overlay["text"],
            pc=pc,
            manifest=mut_overlay_manifest,
            rec=rec_overlay,
            worker_only_headings=worker_only_headings,
            expected_overlay_paths=("agents/prompts/overlays/claude_seat_runtime.md",),
        )

    # 3. Worker-only text retained in a Conductor route: flipping worker_only_3 to keep_default must fail
    cond_marker = "[profiles.claude_conductor.slots.worker_doctrine]\n"
    idx_cond = raw_toml.index(cond_marker)
    before_cond = raw_toml[:idx_cond]
    from_cond = raw_toml[idx_cond:]
    assert 'worker_only_3 = "omit"' in from_cond
    mut_worker_only = write_manifest(
        "conductor_worker_only.toml",
        before_cond + from_cond.replace('worker_only_3 = "omit"', 'worker_only_3 = "keep_default"', 1),
    )
    mut_wo_manifest = pc.load_manifest(path=mut_worker_only)
    rec_wo = pc.compose("claude_conductor", strict=True, manifest_path=mut_worker_only)
    with pytest.raises(AssertionError, match="worker-only"):
        _assert_route_structural(
            "claude_conductor",
            rec_wo["text"],
            pc=pc,
            manifest=mut_wo_manifest,
            rec=rec_wo,
            worker_only_headings=worker_only_headings,
        )


def test_at_ap12_production_path_planted_fault_suite(tmp_path, monkeypatch):
    """AT-AP12 (Item 4 + Q1): injects all 8 structural fault classes + outer/inner/illegal-nesting
    faults into real temp doctrine copies passed directly through seat_prompt & manager composers
    under BOTH strict=False (exact surviving text, zero silent leak, loud drifted/drift_label) and
    strict=True (typed PromptSlotError carrying exact .faults)."""
    pc, _, _ = _import_h22_modules()
    from claude_headless import seat_prompt as sp, manager as mg

    wd_src = (REPO / "agents" / "prompts" / "worker_doctrine.md").read_text(encoding="utf-8")
    qwd_src = (REPO / "agents" / "prompts" / "quick_worker_doctrine.md").read_text(encoding="utf-8")
    mgr_src = (REPO / "agents" / "prompts" / "manager.md").read_text(encoding="utf-8")

    def write_doc(name: str, text: str) -> Path:
        p = tmp_path / name
        p.write_text(text, encoding="utf-8")
        return p

    # 1. Outer worker_only_3 mismatched (containing valid inner native_workflowy_tools)
    p_outer_mismatch = write_doc(
        "wd_outer_mismatch.md",
        wd_src.replace("<!-- @end:worker_only_3 -->", "<!-- @end:wrong_outer -->", 1),
    )
    with pytest.raises(pc.PromptSlotError) as exc_om:
        sp.compose_conductor_prompt(strict=True, source=p_outer_mismatch)
    assert any("slot_id_mismatch:worker_only_3:wrong_outer" in f for f in exc_om.value.faults)
    res_om = sp.compose_conductor_prompt(strict=False, source=p_outer_mismatch)
    assert any("slot_id_mismatch:worker_only_3:wrong_outer" in f for f in res_om["drifted"])
    assert sp.drift_label(res_om)
    assert "**Read before you edit.**" in res_om["text"], "mismatched outer must NOT truncate later guardrails"
    assert not LEAKED_MARKER_RE.search(res_om["text"])

    # 2. Inner native_workflowy_tools unclosed inside valid worker_only_3:
    #    - Conductors (Claude & AGY): valid outer omits cleanly (ZERO worker-only leak!) while drift fires loudly!
    #    - Cast worker (keep_default outer): inner interior kept verbatim while drift fires loudly!
    p_inner_unclosed = write_doc(
        "wd_inner_unclosed.md",
        wd_src.replace("<!-- @end:native_workflowy_tools -->", "", 1),
    )
    for compose_fn in (sp.compose_conductor_prompt, sp.compose_agy_conductor_prompt):
        with pytest.raises(pc.PromptSlotError) as exc_iu:
            compose_fn(strict=True, source=p_inner_unclosed)
        assert any("slot_unclosed:native_workflowy_tools" in f for f in exc_iu.value.faults)
        res_iu = compose_fn(strict=False, source=p_inner_unclosed)
        assert any("slot_unclosed:native_workflowy_tools" in f for f in res_iu["drifted"])
        assert sp.drift_label(res_iu)
        assert "## Loading an Anchor Point" not in res_iu["text"], "valid outer=omit must omit cleanly with ZERO leak"
        assert not LEAKED_MARKER_RE.search(res_iu["text"])

    with pytest.raises(pc.PromptSlotError):
        sp.compose_cast_worker_prompt("opus55", strict=True, source=p_inner_unclosed)
    res_cw = sp.compose_cast_worker_prompt("opus55", strict=False, source=p_inner_unclosed)
    assert any("slot_unclosed:native_workflowy_tools" in f for f in res_cw["drifted"])
    assert not LEAKED_MARKER_RE.search(res_cw["text"])

    # 3. Inner ID mismatch & unknown inner slot inside valid worker_only_3
    p_inner_bad_id = write_doc(
        "wd_inner_bad_id.md",
        wd_src.replace("<!-- @end:native_workflowy_tools -->", "<!-- @end:bad_inner_id -->", 1),
    )
    with pytest.raises(pc.PromptSlotError) as exc_ib:
        sp.compose_conductor_prompt(strict=True, source=p_inner_bad_id)
    assert any("slot_id_mismatch:native_workflowy_tools:bad_inner_id" in f for f in exc_ib.value.faults)
    res_ib = sp.compose_conductor_prompt(strict=False, source=p_inner_bad_id)
    assert any("slot_id_mismatch:native_workflowy_tools:bad_inner_id" in f for f in res_ib["drifted"])
    assert "## Loading an Anchor Point" not in res_ib["text"]

    p_inner_unk = write_doc(
        "wd_inner_unk.md",
        wd_src.replace(
            "<!-- @end:worker_only_3 -->",
            "<!-- @slot:unknown_inner_x -->NOPE<!-- @end:unknown_inner_x -->\n<!-- @end:worker_only_3 -->",
            1,
        ),
    )
    with pytest.raises(pc.PromptSlotError) as exc_iu2:
        sp.compose_conductor_prompt(strict=True, source=p_inner_unk)
    assert any("slot_undeclared:unknown_inner_x" in f for f in exc_iu2.value.faults)
    res_iu2 = sp.compose_conductor_prompt(strict=False, source=p_inner_unk)
    assert any("slot_undeclared:unknown_inner_x" in f for f in res_iu2["drifted"])
    assert "NOPE" not in res_iu2["text"]

    # 4. Illegal nesting: worker_only_3 unclosed before worker_only_4 opens
    p_nested_wo = write_doc("wd_nested_wo.md", wd_src.replace("<!-- @end:worker_only_3 -->", "", 1))
    with pytest.raises(pc.PromptSlotError) as exc_nw:
        sp.compose_conductor_prompt(strict=True, source=p_nested_wo)
    assert any("slot_nested:worker_only_3:worker_only_4" in f for f in exc_nw.value.faults)
    res_nw = sp.compose_conductor_prompt(strict=False, source=p_nested_wo)
    assert any("slot_nested:worker_only_3:worker_only_4" in f for f in res_nw["drifted"])
    assert "**Read before you edit.**" in res_nw["text"]

    # 5. Remaining structural fault classes across quick_worker_doctrine & manager.md:
    #    slot_stray_end, slot_form_mismatch, slot_malformed, slot_duplicate, runtime-in-runtime
    p_qw_stray_dup = write_doc(
        "qwd_faults.md",
        "<!-- @end:stray_ghost -->\n"
        + qwd_src.replace(
            "<!-- @end:native_context -->",
            "<!-- @end:native_context --> <!-- @slot:native_context -->DUP<!-- @end:native_context -->",
            1,
        ),
    )
    with pytest.raises(pc.PromptSlotError) as exc_qw:
        sp.compose_quick_worker_prompt("quick-opus55-high", strict=True, source=p_qw_stray_dup)
    assert any("slot_stray_end:stray_ghost" in f for f in exc_qw.value.faults)
    assert any("slot_duplicate:native_context" in f for f in exc_qw.value.faults)
    res_qw = sp.compose_quick_worker_prompt("quick-opus55-high", strict=False, source=p_qw_stray_dup)
    assert res_qw["drifted"] and not LEAKED_MARKER_RE.search(res_qw["text"])

    p_mgr_faults = write_doc(
        "mgr_faults.md",
        mgr_src.replace(
            "<!-- @end:native_workflowy_tools -->",
            "<!-- @slot:bad_rt_nest -->X<!-- @end:bad_rt_nest -->\n<!-- @end:native_workflowy_tools -->\n<!-- @slot:BAD-SYNTAX -->",
            1,
        ),
    )
    sig = inspect.signature(mg.compose_manager_prompt)
    if "source" in sig.parameters:
        with pytest.raises(pc.PromptSlotError):
            mg.compose_manager_prompt(strict=True, source=p_mgr_faults)
        res_mg = mg.compose_manager_prompt(strict=False, source=p_mgr_faults)
    else:
        monkeypatch.setattr(mg, "MANAGER_PATH", p_mgr_faults, raising=False)
        orig_compose = pc.compose

        def _override_compose(prof, *a, **kw):
            if prof == "claude_manager":
                ov = dict(kw.get("source_overrides") or {})
                ov["manager"] = p_mgr_faults
                kw = {**kw, "source_overrides": ov}
            return orig_compose(prof, *a, **kw)

        monkeypatch.setattr(pc, "compose", _override_compose)
        with pytest.raises(pc.PromptSlotError):
            mg.compose_manager_prompt(strict=True)
        res_mg = mg.compose_manager_prompt(strict=False)
    assert any("slot_nested" in f or "slot_form_mismatch" in f or "slot_malformed" in f for f in res_mg["drifted"])


# ---------------------------------------------------------------------------
# AT-AP13 · OpenCode ~/AGENTS.md & quick-carrier retirement, claude_manager_interim.sh, composer metadata
# ---------------------------------------------------------------------------

def test_at_ap13_opencode_staging_quick_carrier_retirement_interim_sh_and_probe_refusal(tmp_path):
    """AT-AP13: opencode_server.install_files() writes marker-free ~/AGENTS.md and retires the
    known managed quick-worker AGENTS.md without removing its Location directory;
    oc_backend.native_quick_worker(agent) keeps bare 'gemini-4-neon' and carries no removed
    doctrine_source field, while prompt_composer metadata remains the doctrine provenance;
    probe_candidate_config() refuses broken @slot."""
    pc, _, _ = _import_h22_modules()
    import oc_backend
    import opencode_server as s
    import agent_catalog as ac

    assert not (REPO / "agents" / "AGENTS.md").exists(), "agents/AGENTS.md must be deleted in AP-P7"

    # 1. Stage current carriers with an existing retired quick carrier and no legacy quick-worker file.
    home_cfg = tmp_path / "cfg"
    user_home = tmp_path / "home"
    quick_dir = tmp_path / "quick-worker"
    (home_cfg / "agents").mkdir(parents=True)
    (home_cfg / "plugins").mkdir(parents=True)
    user_home.mkdir()
    quick_dir.mkdir()
    retired_quick = quick_dir / "AGENTS.md"
    retired_quick.write_text("Retired quick carrier.\n", encoding="utf-8")
    (home_cfg / "opencode.json").write_text("{}", encoding="utf-8")

    with patch.object(s, "CONFIG_HOME", home_cfg), patch.object(s, "HOME", user_home), patch.object(
        ac, "QUICK_WORKER_DIR", quick_dir
    ):
        s.install_files()

    staged_wd = user_home / "AGENTS.md"
    staged_qwd = user_home / ".local" / "share" / "opencode-companion" / "quick-worker" / "AGENTS.md"
    assert staged_wd.is_file(), f"install_files() did not stage {staged_wd}"
    assert quick_dir.is_dir(), "install_files() must not remove the shared worker Location directory"
    assert not retired_quick.exists(), "install_files() did not retire the known managed quick-worker AGENTS.md"
    assert not staged_qwd.exists()
    wd_text = staged_wd.read_text(encoding="utf-8")
    assert not LEAKED_MARKER_RE.search(wd_text)
    assert "# Global Agent Instructions" in wd_text

    # 2. Routing projection drops dead doctrine_source metadata; composer metadata keeps provenance.
    entry = oc_backend.native_quick_worker("quick-neon-xhigh")
    assert entry is not None
    assert entry["model"] == "gemini-4-neon", "bare model invariant must stay intact after H22"
    assert "doctrine_source" not in entry, "routing projection must not carry dead doctrine_source metadata"
    quick_composed = pc.compose("agy_quick_worker", strict=True)
    assert Path(quick_composed["doctrine_source"]) == (REPO / "agents" / "prompts" / "quick_worker_doctrine.md")

    # 3. probe_candidate_config() refuses when check_all_profiles() detects a broken @slot marker
    with patch.object(
        pc,
        "check_all_profiles",
        side_effect=pc.PromptSlotError("broken slot", faults=("slot_unclosed:native_context",), doc_id="manager"),
    ):
        try:
            res = s.probe_candidate_config()
            assert res is not None, "probe_candidate_config() must refuse broken @slot marker"
        except (pc.PromptCompositionError, ValueError, RuntimeError):
            pass  # raising fail-closed error is also a valid refusal
