"""Upfront immutable acceptance tests for Tail Packet 2 · AP-P6 (AT-AP10, AT-AP11).

LOCKED contract: [ap:TYHEJP] rev 5 (§3.2–§3.4, §4 AP-P6, §5 AT-AP10/AT-AP11, Q1 [ap:MJPC1E], Q2 [ap:40SL66]).
- AT-AP10: Dual-form (block + inline) & bounded depth-2 nesting grammar (`allow_inner_slots = true`
  on `worker_only_1..6` enclosing inner runtime slots), manifest load fail-closed validation,
  CRLF (`\r\n`) & LF (`\n`) handling with zero mid-paragraph `\n` insertion, `keep_default`/`omit`/
  `replace` (`{{OC_SEAT}}`/`{{OC_SELF_RESUME}}`/`{{OC_SH}}` expansion, block `suffix`, inline single-
  EOF-newline trim), typed `PromptSlotError(PromptCompositionError)` under `strict=True`, and exact
  `strict=False` recovery across all 9 fault classes and all 3 nested fault categories (outer fault
  w/ valid inner, inner fault inside valid outer for BOTH `omit` and `keep_default`, and all 3
  illegal nesting shapes).
- AT-AP11: `prompt_composer.check_all_profiles()` passes with `0` warnings across all 19 declared
  profiles (7 OpenCode incl. `opencode_conductor`, `opencode_manager`, `opencode_desk_run` and
  `opencode_desk_grill`; 6 Claude; 6 Antigravity incl. `agy_cast_worker`), zero leaked
  `@slot`/`@end`/`opencode-only`/`worker-only` comments across all 19 profiles AND all 116
  `opencode_server.rendered_agent_bytes()`, and zero residual OpenCode markers in the adapted
  doctrine bodies of the 12 native profiles.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import re
import sys
import tomllib

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
SLOTS_TOML = REPO / "config" / "prompt_slots.toml"

ALL_PROFILES = frozenset({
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
})

ADAPTED_NATIVE_PROFILES = (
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

LEAKED_MARKER_RE = re.compile(
    r"<!--\s*(?:@(?:slot|end):|/?opencode-only|worker-only:)",
    re.IGNORECASE,
)

RESIDUAL_OPENCODE_PHRASES = (
    "the shell tool's `workdir`",
    "the `grep` and `glob` tools",
    "`outputPath`",
    "plugin-provided",
    "OpenCode's own",
    "`read` returns",
    "`read` tool",
    "no web tool",
)

GUARDRAILS = (
    "**Read before you edit.**",
    "**Write only where you are allowed to.**",
    "**Complete, don't delete.**",
    "**Tags and AP-IDs go through parameters**",
    "**One heavy refresh at most.**",
    "**Never a mutation and its confirming read in the same parallel batch.**",
    "**Large outputs and long commands:**",
    "**Never loop `map.refresh`.**",
    "**A frozen page refuses writes.**",
    "**Known edges:**",
    "**Words never go inside a command's quotes:**",
    "**A headless Chrome runs through `scripts/headless_chrome.sh`, never naked.**",
)

WORKER_ONLY_SIGNATURES = (
    ("## 👋 First, a heads-up: the Workflowy tools, and source code", "One habit to change before anything else"),
    ("## Loading an Anchor Point — how every job here begins", "Loading is a context step, not a reply."),
    ("### The calls you actually make", "Grep inside a note"),
    ("### 🗺️ Think: file search = Slice Catalog", "The Slice Catalog *is* your file search."),
    ("### How a worker finishes", "The Primary Worker Clause and your role manual"),
    ("### When context runs low — routine duty for every agent", "Never degrade silently."),
    ("## Oversized tool output", "Paging in `read`:"),
)


def _ensure_paths(*paths: Path) -> None:
    for p in paths:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _import_prompt_composer():
    _ensure_paths(SCRIPTS)
    try:
        return importlib.import_module("prompt_composer")
    except ImportError as exc:
        pytest.fail(f"AP-P6 missing scripts/prompt_composer.py: {exc}")


def _find_doc_id(filename: str) -> str:
    """Discover the exact doc_id key declared in config/prompt_slots.toml for `filename`."""
    assert SLOTS_TOML.is_file(), f"missing {SLOTS_TOML} (AP-P6)"
    data = tomllib.loads(SLOTS_TOML.read_text(encoding="utf-8"))
    for container_key in ("documents", "docs"):
        docs = data.get(container_key)
        if isinstance(docs, dict):
            for doc_id, cfg in docs.items():
                if isinstance(cfg, dict):
                    src = str(cfg.get("path") or cfg.get("source_path") or cfg.get("source") or "")
                    if src.endswith(filename) or doc_id == Path(filename).stem:
                        return doc_id
    # Fallback to canonical stem
    return Path(filename).stem


def _minimal_worker_doctrine(
    *,
    eol: str = "\n",
    w3_body: str | None = None,
    extra_before_w3: str = "",
    extra_after_w3: str = "",
    drop_inner_w3: bool = False,
    w3_open: str = "<!-- @slot:worker_only_3 -->",
    w3_close: str = "<!-- @end:worker_only_3 -->",
) -> str:
    """Build a minimal complete worker_doctrine document carrying all 6 worker_only_* + 4 runtime slots."""
    inner_w3 = (
        "DEFAULT_WF_TEXT"
        if drop_inner_w3
        else "Before <!-- @slot:native_workflowy_tools -->DEFAULT_WF_TEXT<!-- @end:native_workflowy_tools --> After"
    )
    if w3_body is not None:
        inner_w3 = w3_body
    lines = [
        "<!-- @slot:worker_only_1 -->",
        "W1_LINE",
        "<!-- @end:worker_only_1 -->",
        "SHARED_HEADER",
        "<!-- @slot:worker_only_2 -->",
        "W2_LINE",
        "<!-- @end:worker_only_2 -->",
        "SHARED_BEFORE_W3",
    ]
    if extra_before_w3:
        lines.append(extra_before_w3)
    if w3_open is not None:
        lines.append(w3_open)
    lines.append(inner_w3)
    if w3_close is not None:
        lines.append(w3_close)
    if extra_after_w3:
        lines.append(extra_after_w3)
    lines.extend([
        "SHARED_BETWEEN_W3_W4",
        "<!-- @slot:worker_only_4 -->",
        "Search <!-- @slot:native_grep_glob -->DEFAULT_GREP<!-- @end:native_grep_glob --> end.",
        "<!-- @end:worker_only_4 -->",
        "SHARED_BETWEEN_W4_W5",
        "<!-- @slot:worker_only_5 -->",
        "W5_LINE",
        "<!-- @end:worker_only_5 -->",
        "Context <!-- @slot:native_context -->DEFAULT_CTX<!-- @end:native_context --> line.",
        "<!-- @slot:worker_only_6 -->",
        "W6_HEAD",
        "<!-- @slot:native_oversized_output -->",
        "DEFAULT_OVERSIZED_BLOCK",
        "<!-- @end:native_oversized_output -->",
        "W6_TAIL",
        "<!-- @end:worker_only_6 -->",
        "SHARED_FOOTER",
    ])
    return eol.join(lines) + eol


# ---------------------------------------------------------------------------
# AT-AP10 · Manifest fail-closed, dual-form block+inline, CRLF, bounded depth-2, 9 faults
# ---------------------------------------------------------------------------

def test_at_ap10_manifest_fail_closed_on_illegal_allow_inner_slots(tmp_path):
    """AT-AP10 (Q1): load_manifest() fails closed with PromptCompositionError if allow_inner_slots=true
    is declared with form != 'block' OR with any profile mapping that slot to 'replace'."""
    pc = _import_prompt_composer()
    assert issubclass(pc.PromptCompositionError, ValueError)
    assert issubclass(pc.PromptSlotError, pc.PromptCompositionError)
    assert SLOTS_TOML.is_file(), f"missing {SLOTS_TOML}"
    raw = SLOTS_TOML.read_text(encoding="utf-8")

    # Sanity: live manifest loads cleanly
    pc.load_manifest(path=SLOTS_TOML)

    # 1. Corrupt TOML
    corrupt = tmp_path / "corrupt.toml"
    corrupt.write_text("[profiles.broken\naction = 1\n", encoding="utf-8")
    with pytest.raises(pc.PromptCompositionError):
        pc.load_manifest(path=corrupt)

    # 2. Mutate an existing allow_inner_slots = true slot to form = "inline" -> MUST fail closed
    assert "allow_inner_slots" in raw, "config/prompt_slots.toml must declare allow_inner_slots = true on worker_only_*"
    # Find the first line with allow_inner_slots = true and flip nearby form = "block" -> form = "inline"
    mutated_inline = re.sub(
        r'(form\s*=\s*"block"[^\n]*allow_inner_slots\s*=\s*true|allow_inner_slots\s*=\s*true[^\n]*form\s*=\s*"block")',
        lambda m: m.group(0).replace('"block"', '"inline"'),
        raw,
        count=1,
    )
    if mutated_inline == raw:
        # Handle multi-line table form: replace first form = "block" within 5 lines of allow_inner_slots = true
        lines = raw.splitlines(keepends=True)
        changed = False
        for i, line in enumerate(lines):
            if re.search(r"allow_inner_slots\s*=\s*true", line):
                for j in range(max(0, i - 5), min(len(lines), i + 6)):
                    if re.search(r'form\s*=\s*"block"', lines[j]):
                        lines[j] = lines[j].replace('"block"', '"inline"', 1)
                        changed = True
                        break
                if changed:
                    break
        assert changed, "could not locate form='block' beside allow_inner_slots=true in prompt_slots.toml"
        mutated_inline = "".join(lines)
    p_inline = tmp_path / "bad_inline_container.toml"
    p_inline.write_text(mutated_inline, encoding="utf-8")
    with pytest.raises(pc.PromptCompositionError):
        pc.load_manifest(path=p_inline)

    # 3. Mutate a profile action on worker_only_1 to "replace" -> MUST fail closed
    mutated_replace = re.sub(
        r'(worker_only_1\s*=\s*)(?:"(?:omit|keep_default)"|\{[^}]*action\s*=\s*"(?:omit|keep_default)"[^}]*\})',
        lambda m: m.group(0).replace('"omit"', '"replace"').replace('"keep_default"', '"replace"'),
        raw,
        count=1,
    )
    if mutated_replace == raw:
        # Try table form [profiles.*.worker_only_1] or slots.worker_only_1
        mutated_replace = re.sub(
            r'(\[[^\]]*worker_only_1[^\]]*\][\s\S]{0,200}?action\s*=\s*)"(?:omit|keep_default)"',
            r'\1"replace"',
            raw,
            count=1,
        )
    assert mutated_replace != raw, "could not locate worker_only_1 profile action in prompt_slots.toml"
    p_rep = tmp_path / "bad_replace_container.toml"
    p_rep.write_text(mutated_replace, encoding="utf-8")
    with pytest.raises(pc.PromptCompositionError):
        pc.load_manifest(path=p_rep)


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_at_ap10_dual_form_consecutive_inline_crlf_and_bounded_depth2_resolution(eol):
    """AT-AP10: block + inline (including 2 consecutive inline slots on one line), LF & CRLF,
    zero mid-paragraph newline breaks, {{OC_*}} path expansion, outer=omit inner suppression
    (zero slot_missing, zero leak; deleted inner still triggers slot_missing), and outer=keep_default
    inner resolution."""
    pc = _import_prompt_composer()
    _ensure_paths(SCRIPTS)
    import published_source

    wd_doc = _find_doc_id("worker_doctrine.md")
    cond_doc = _find_doc_id("conductor.md")
    mgr_doc = _find_doc_id("manager.md")

    # 1. Consecutive inline slots on ONE line (conductor.md shape) on both LF and CRLF
    one_line = (
        "Lead <!-- @slot:native_context -->OC_CTX<!-- @end:native_context --> middle "
        "<!-- @slot:native_conductor_wait -->OC_WAIT<!-- @end:native_conductor_wait --> tail." + eol
    )
    rendered_oc, applied_oc, faults_oc, warns_oc = pc.resolve_slots(
        one_line, doc_id=cond_doc, runtime="opencode", role="conductor", strict=True
    )
    assert faults_oc == [] and warns_oc == []
    assert rendered_oc == "Lead OC_CTX middle OC_WAIT tail." + eol
    assert rendered_oc.count("\n") == 1, "inline keep_default must insert ZERO newlines"
    assert not LEAKED_MARKER_RE.search(rendered_oc)

    rendered_cc, applied_cc, faults_cc, warns_cc = pc.resolve_slots(
        one_line, doc_id=cond_doc, runtime="claude", role="conductor", strict=True
    )
    assert faults_cc == [] and warns_cc == []
    assert "OC_CTX" not in rendered_cc and "OC_WAIT" not in rendered_cc
    assert rendered_cc.startswith("Lead ") and rendered_cc.endswith(" tail." + eol)
    assert "\n" not in rendered_cc.rstrip("\r\n"), "inline replace must strip single EOF newline and insert ZERO mid-paragraph breaks"
    assert set(applied_cc) >= {"native_context", "native_conductor_wait"}

    # 2. Manager block insertion slot with suffix = "\n" (manager_gpt_bridge)
    mgr_sample = (
        "<!-- @slot:native_workflowy_tools -->WF<!-- @end:native_workflowy_tools --> mid "
        "<!-- @slot:native_mcp_discovery -->DISC<!-- @end:native_mcp_discovery -->" + eol
        + "<!-- @slot:native_context -->" + eol + "CTX" + eol + "<!-- @end:native_context -->" + eol
        + "<!-- @slot:native_oversized_output -->" + eol + "OV" + eol + "<!-- @end:native_oversized_output -->" + eol
        + "<!-- @slot:native_grep_glob -->" + eol + "GG" + eol + "<!-- @end:native_grep_glob -->" + eol
        + "<!-- @slot:manager_gpt_bridge -->" + eol + "<!-- @end:manager_gpt_bridge -->" + eol
        + "### Filesystem, Shell and Search" + eol
    )
    gpt_out, _, gpt_faults, _ = pc.resolve_slots(
        mgr_sample, doc_id=mgr_doc, runtime="opencode", role="manager_gpt", strict=True
    )
    assert gpt_faults == []
    assert (eol + eol + "### Filesystem, Shell and Search") in gpt_out, (
        "manager_gpt_bridge block suffix must preserve exact blank line before ### Filesystem, Shell and Search"
    )
    plain_mgr_out, _, plain_faults, _ = pc.resolve_slots(
        mgr_sample, doc_id=mgr_doc, runtime="opencode", role="manager", strict=True
    )
    assert plain_faults == []
    assert not LEAKED_MARKER_RE.search(plain_mgr_out)

    # 3. Bounded depth-2 nesting: outer=omit (claude/conductor) suppresses 3 inner slots cleanly
    wd_text = _minimal_worker_doctrine(eol=eol)
    cond_wd, cond_applied, cond_faults, cond_warns = pc.resolve_slots(
        wd_text, doc_id=wd_doc, runtime="claude", role="conductor", strict=True
    )
    assert cond_faults == [] and cond_warns == []
    assert not LEAKED_MARKER_RE.search(cond_wd)
    for forbidden in ("W1_LINE", "W2_LINE", "DEFAULT_WF_TEXT", "DEFAULT_GREP", "W5_LINE", "W6_HEAD", "DEFAULT_OVERSIZED_BLOCK", "W6_TAIL"):
        assert forbidden not in cond_wd, f"worker-only text leaked into Conductor output: {forbidden}"
    for kept in ("SHARED_HEADER", "SHARED_BEFORE_W3", "SHARED_BETWEEN_W3_W4", "SHARED_BETWEEN_W4_W5", "SHARED_FOOTER"):
        assert kept in cond_wd
    assert "DEFAULT_CTX" not in cond_wd  # top-level native_context WAS replaced
    assert "native_context" in cond_applied
    for suppressed in ("native_workflowy_tools", "native_grep_glob", "native_oversized_output"):
        assert suppressed not in cond_applied, f"suppressed inner slot {suppressed} must not be in applied_slot_ids"

    # Deleting a required inner slot inside an omitted worker_only_* MUST still fire slot_missing!
    wd_missing_inner = _minimal_worker_doctrine(eol=eol, drop_inner_w3=True)
    with pytest.raises(pc.PromptSlotError) as exc_info:
        pc.resolve_slots(wd_missing_inner, doc_id=wd_doc, runtime="claude", role="conductor", strict=True)
    assert exc_info.value.doc_id == wd_doc
    assert any("slot_missing:native_workflowy_tools" in f for f in exc_info.value.faults), exc_info.value.faults

    # 4. Bounded depth-2 nesting: outer=keep_default (claude/cast_worker & opencode/worker) resolves inner slots
    cast_wd, cast_applied, cast_faults, _ = pc.resolve_slots(
        wd_text, doc_id=wd_doc, runtime="claude", role="cast_worker", strict=True
    )
    assert cast_faults == [] and not LEAKED_MARKER_RE.search(cast_wd)
    assert "W1_LINE" in cast_wd and "W6_HEAD" in cast_wd and "W6_TAIL" in cast_wd
    assert "DEFAULT_WF_TEXT" not in cast_wd and "DEFAULT_GREP" not in cast_wd and "DEFAULT_OVERSIZED_BLOCK" not in cast_wd
    assert "Before " in cast_wd and " After" + eol in cast_wd
    assert set(cast_applied) >= {"native_workflowy_tools", "native_grep_glob", "native_oversized_output", "native_context"}

    # Verify {{OC_SEAT}} / {{OC_SELF_RESUME}} expansion in quick_worker_doctrine or conductor fragments
    qwd_doc = _find_doc_id("quick_worker_doctrine.md")
    qwd_composed = pc.compose("claude_quick_worker", strict=True)
    assert str(published_source.stable_entry("scripts/oc_seat.sh", origin=pc.__file__)) in qwd_composed["text"]
    assert "{{OC_SEAT}}" not in qwd_composed["text"]
    assert "{{OC_SELF_RESUME}}" not in qwd_composed["text"]
    assert "{{OC_SH}}" not in qwd_composed["text"]


def test_at_ap10_all_9_fault_classes_and_outer_inner_illegal_nesting_strict_and_live():
    """AT-AP10 (Q1 (b)(iii)): exact PromptSlotError under strict=True and exact surviving text /
    stripped markers / zero silent worker-only leak under strict=False across all 9 fault classes
    and all 3 nested fault categories (outer fault w/ valid inner, inner fault inside valid outer
    for BOTH omit and keep_default, and all 3 illegal nesting shapes)."""
    pc = _import_prompt_composer()
    wd_doc = _find_doc_id("worker_doctrine.md")

    def run_both(text: str, *, runtime: str = "claude", role: str = "conductor"):
        with pytest.raises(pc.PromptSlotError) as exc_info:
            pc.resolve_slots(text, doc_id=wd_doc, runtime=runtime, role=role, strict=True)
        out, applied, faults, warns = pc.resolve_slots(text, doc_id=wd_doc, runtime=runtime, role=role, strict=False)
        return exc_info.value, out, applied, faults, warns

    # --- Category 1: Outer worker_only_3 fault containing valid inner native_workflowy_tools ---
    # 1a. Unclosed outer worker_only_3 at EOF
    unclosed_outer = _minimal_worker_doctrine(w3_close=None)
    # Remove later worker_only_4..6 so worker_only_3 actually runs to EOF (no illegal nested trigger first)
    unclosed_outer_eof = "\n".join([
        "<!-- @slot:worker_only_1 -->", "W1", "<!-- @end:worker_only_1 -->",
        "<!-- @slot:worker_only_2 -->", "W2", "<!-- @end:worker_only_2 -->",
        "<!-- @slot:worker_only_4 -->", "<!-- @slot:native_grep_glob -->GG<!-- @end:native_grep_glob -->", "<!-- @end:worker_only_4 -->",
        "<!-- @slot:worker_only_5 -->", "W5", "<!-- @end:worker_only_5 -->",
        "<!-- @slot:native_context -->CTX<!-- @end:native_context -->",
        "<!-- @slot:worker_only_6 -->", "<!-- @slot:native_oversized_output -->", "OV", "<!-- @end:native_oversized_output -->", "<!-- @end:worker_only_6 -->",
        "<!-- @slot:worker_only_3 -->",
        "Before <!-- @slot:native_workflowy_tools -->WF<!-- @end:native_workflowy_tools --> After",
        "TAIL_SHARED_SURVIVES",
    ]) + "\n"
    err, out, _, faults, _ = run_both(unclosed_outer_eof)
    assert any("slot_unclosed:worker_only_3" in f for f in err.faults)
    assert any("slot_unclosed:worker_only_3" in f for f in faults)
    assert "TAIL_SHARED_SURVIVES" in out, "unclosed outer at EOF must NOT truncate to EOF"
    assert "Before WF After" in out and not LEAKED_MARKER_RE.search(out)

    # 1b. Mismatched outer @end:wrong_outer containing valid inner native_workflowy_tools
    mismatched_outer = _minimal_worker_doctrine(w3_close="<!-- @end:wrong_outer -->")
    err, out, _, faults, _ = run_both(mismatched_outer)
    assert any("slot_id_mismatch:worker_only_3:wrong_outer" in f for f in err.faults)
    assert any("slot_id_mismatch:worker_only_3:wrong_outer" in f for f in faults)
    assert "Before WF" in out or "Before DEFAULT_WF_TEXT After" in out
    assert "SHARED_BETWEEN_W3_W4" in out
    assert "W5_LINE" not in out, "subsequent valid worker_only_5 must still omit cleanly"
    assert not LEAKED_MARKER_RE.search(out)

    # 1c. Outer form mismatch (inline open for block-declared worker_only_3)
    form_outer = _minimal_worker_doctrine(w3_open="PROSE <!-- @slot:worker_only_3 -->", w3_close="<!-- @end:worker_only_3 --> TAIL")
    err, out, _, faults, _ = run_both(form_outer)
    assert any("slot_form_mismatch:worker_only_3" in f for f in err.faults)
    assert any("slot_form_mismatch:worker_only_3" in f for f in faults)
    assert "PROSE " in out and " TAIL" in out
    assert not LEAKED_MARKER_RE.search(out)

    # --- Category 2: Faulted inner slot inside valid worker_only_3 (BOTH omit AND keep_default!) ---
    # 2a. Unclosed inner when valid outer @end:worker_only_3 arrives (stack-aware depth-2 unwind!)
    unclosed_inner = _minimal_worker_doctrine(w3_body="Before <!-- @slot:native_workflowy_tools -->UNCLOSED_INNER_PROSE")
    # Outer = omit (Conductor): valid outer MUST still omit cleanly (zero worker-only leak!), inner fault recorded loudly!
    err, out, _, faults, _ = run_both(unclosed_inner, runtime="claude", role="conductor")
    assert any("slot_unclosed:native_workflowy_tools" in f for f in err.faults)
    assert any("slot_unclosed:native_workflowy_tools" in f for f in faults)
    assert "UNCLOSED_INNER_PROSE" not in out, "valid closed outer=omit must still omit with ZERO worker-only leak"
    assert "SHARED_BETWEEN_W3_W4" in out
    assert not LEAKED_MARKER_RE.search(out)
    # Outer = keep_default (cast_worker): inner interior kept verbatim, valid outer markers stripped, loud fault!
    err_k, out_k, _, faults_k, _ = run_both(unclosed_inner, runtime="claude", role="cast_worker")
    assert any("slot_unclosed:native_workflowy_tools" in f for f in err_k.faults)
    assert any("slot_unclosed:native_workflowy_tools" in f for f in faults_k)
    assert "Before UNCLOSED_INNER_PROSE" in out_k and not LEAKED_MARKER_RE.search(out_k)

    # 2b. Inner ID mismatch inside valid outer
    bad_inner_id = _minimal_worker_doctrine(w3_body="Before <!-- @slot:native_workflowy_tools -->INNER_MISMATCH<!-- @end:wrong_inner --> After")
    err, out, _, faults, _ = run_both(bad_inner_id, runtime="claude", role="conductor")
    assert any("slot_id_mismatch:native_workflowy_tools:wrong_inner" in f for f in err.faults)
    assert any("slot_id_mismatch:native_workflowy_tools:wrong_inner" in f for f in faults)
    assert "INNER_MISMATCH" not in out and "SHARED_BETWEEN_W3_W4" in out

    # 2c. Inner form mismatch (inline open closed by standalone block close) inside valid outer
    bad_inner_form = _minimal_worker_doctrine(w3_body="Before <!-- @slot:native_workflowy_tools -->INNER_FM\n<!-- @end:native_workflowy_tools -->")
    err, out, _, faults, _ = run_both(bad_inner_form, runtime="claude", role="conductor")
    assert any("slot_form_mismatch:native_workflowy_tools" in f for f in err.faults)
    assert "INNER_FM" not in out and "SHARED_BETWEEN_W3_W4" in out

    # 2d. Scoped slot_malformed taint:
    # - Depth 1 directly inside worker_only_3 taints OUTER -> strict=False keeps outer verbatim!
    malformed_d1 = _minimal_worker_doctrine(
        w3_body="Before <!-- @slot:native_workflowy_tools -->WF<!-- @end:native_workflowy_tools -->\n<!-- @end:BAD-ID -->"
    )
    err, out, _, faults, _ = run_both(malformed_d1, runtime="claude", role="conductor")
    assert any(f.startswith("slot_malformed@L") for f in err.faults)
    assert any(f.startswith("slot_malformed@L") for f in faults)
    assert "<!-- @end:BAD-ID -->" in out, "malformed marker at depth 1 inside worker_only must taint outer & keep verbatim"

    # - Depth 2 inside inner slot taints INNER ONLY -> untainted outer still omits cleanly on Conductor!
    malformed_d2 = _minimal_worker_doctrine(
        w3_body="Before <!-- @slot:native_workflowy_tools -->INNER_BAD <!-- @slot:BROKEN --> ok<!-- @end:native_workflowy_tools --> After"
    )
    err, out, _, faults, _ = run_both(malformed_d2, runtime="claude", role="conductor")
    assert any(f.startswith("slot_malformed@L") for f in err.faults)
    assert any(f.startswith("slot_malformed@L") for f in faults)
    assert "INNER_BAD" not in out, "depth-2 malformed inside inner slot must NOT taint intact enclosing outer=omit"

    # 2e. Duplicate inner slot & undeclared inner slot inside valid omitted outer
    dup_inner = _minimal_worker_doctrine(
        w3_body="A <!-- @slot:native_workflowy_tools -->WF1<!-- @end:native_workflowy_tools --> B <!-- @slot:native_workflowy_tools -->WF2<!-- @end:native_workflowy_tools -->"
    )
    err, out, _, faults, _ = run_both(dup_inner, runtime="claude", role="conductor")
    assert any("slot_duplicate:native_workflowy_tools" in f for f in err.faults)
    assert "WF1" not in out and "WF2" not in out

    unk_inner = _minimal_worker_doctrine(
        w3_body="A <!-- @slot:native_workflowy_tools -->WF<!-- @end:native_workflowy_tools --> <!-- @slot:mystery_inner -->MYST<!-- @end:mystery_inner -->"
    )
    err, out, _, faults, _ = run_both(unk_inner, runtime="claude", role="conductor")
    assert any("slot_undeclared:mystery_inner" in f for f in err.faults)
    assert "MYST" not in out

    # 2f. Stray @end at depth 0
    stray_end = _minimal_worker_doctrine(extra_before_w3="<!-- @end:ghost_slot -->")
    err, out, _, faults, _ = run_both(stray_end, runtime="claude", role="conductor")
    assert any(f.startswith("slot_stray_end:ghost_slot@L") for f in err.faults)
    assert "SHARED_BEFORE_W3" in out and "SHARED_BETWEEN_W3_W4" in out and not LEAKED_MARKER_RE.search(out)

    # --- Category 3: All 3 illegal nesting shapes ---
    # 3a. worker_only_* inside worker_only_* (depth 1 container inside container)
    nested_containers = _minimal_worker_doctrine(w3_close=None)  # w3 unclosed before w4 opens!
    err, out, _, faults, _ = run_both(nested_containers, runtime="claude", role="conductor")
    assert any("slot_nested:worker_only_3:worker_only_4" in f for f in err.faults)
    assert "SHARED_BETWEEN_W3_W4" in out, "intervening shared prose before worker_only_4 must survive verbatim"
    assert "DEFAULT_GREP" not in out, "valid newly opened worker_only_4 must still omit cleanly"

    # 3b. runtime-in-runtime at depth 1 (native_context enclosing another slot)
    rt_in_rt = _minimal_worker_doctrine().replace(
        "<!-- @slot:native_context -->DEFAULT_CTX<!-- @end:native_context -->",
        "<!-- @slot:native_context -->A <!-- @slot:mystery_nested -->B<!-- @end:mystery_nested --> C<!-- @end:native_context -->",
    )
    err, out, _, faults, _ = run_both(rt_in_rt, runtime="claude", role="conductor")
    assert any("slot_nested:native_context:mystery_nested" in f for f in err.faults)

    # 3c. Depth > 2 opening leaf slot inside depth-2 inner slot
    depth3_leaf = _minimal_worker_doctrine(
        w3_body="Before <!-- @slot:native_workflowy_tools -->A <!-- @slot:mystery_d3 -->B<!-- @end:mystery_d3 --> C<!-- @end:native_workflowy_tools -->"
    )
    err, out, _, faults, _ = run_both(depth3_leaf, runtime="claude", role="conductor")
    assert any("slot_nested:native_workflowy_tools:mystery_d3" in f for f in err.faults)
    assert "SHARED_BETWEEN_W3_W4" in out

    # 3d. Depth > 2 opening container slot (worker_only_4) while inner native_workflowy_tools is open inside worker_only_3
    depth3_container = _minimal_worker_doctrine(
        w3_body="Before <!-- @slot:native_workflowy_tools -->UNCLOSED_D2_BEFORE_W4",
        w3_close=None,
    )
    err, out, _, faults, _ = run_both(depth3_container, runtime="claude", role="conductor")
    assert any("slot_unclosed:native_workflowy_tools" in f for f in err.faults)
    assert any("slot_nested:worker_only_3:worker_only_4" in f for f in err.faults)
    assert "SHARED_BETWEEN_W3_W4" in out and "DEFAULT_GREP" not in out


# ---------------------------------------------------------------------------
# AT-AP11 · All-19-profile zero-drift, zero-leak & residual OpenCode check
# ---------------------------------------------------------------------------

def test_at_ap11_all_19_profiles_zero_drift_zero_leak_and_native_residuals():
    """AT-AP11: prompt_composer.check_all_profiles() returns [] across all 19 profiles;
    all 19 strict compositions have zero leaked markers; 12 native profiles have zero residual
    OpenCode markers in adapted doctrine bodies, excluding intentional native runtime overlays;
    Conductors omit all worker-only spans and keep all 12 guardrails; retired manager-quick
    profiles stay absent."""
    pc = _import_prompt_composer()
    assert SLOTS_TOML.is_file(), f"missing {SLOTS_TOML}"

    raw_toml = tomllib.loads(SLOTS_TOML.read_text(encoding="utf-8"))
    declared_profiles = set(raw_toml.get("profiles", {}).keys())
    assert declared_profiles == ALL_PROFILES, (
        f"expected exact 19 profiles, missing={sorted(ALL_PROFILES - declared_profiles)}, "
        f"extra={sorted(declared_profiles - ALL_PROFILES)}"
    )

    warnings = pc.check_all_profiles()
    assert warnings == [], f"check_all_profiles() reported warnings: {warnings!r}"

    for profile_id in sorted(ALL_PROFILES):
        res = pc.compose(profile_id, strict=True)
        text = res["text"]
        assert text.strip(), f"profile {profile_id} rendered empty text"
        assert res["drifted"] == [], f"profile {profile_id} drifted: {res['drifted']!r}"
        assert res["warnings"] == [], f"profile {profile_id} warnings: {res['warnings']!r}"
        assert not LEAKED_MARKER_RE.search(text), f"profile {profile_id} leaked HTML slot/legacy marker"

    # Scan every adapted doctrine part, before intentional native runtime overlays.
    # The all-profile loop above still checks markers across each ENTIRE composed prompt.
    for profile_id in ADAPTED_NATIVE_PROFILES:
        profile = raw_toml["profiles"][profile_id]
        for part in profile["parts"]:
            if "doc" not in part:
                continue
            doc_id = part["doc"]
            source = REPO / raw_toml["documents"][doc_id]["path"]
            text, _, _, _ = pc.resolve_slots(
                source.read_text(encoding="utf-8"), doc_id=doc_id,
                runtime=profile["runtime"], role=profile["role"], strict=True,
            )
            for phrase in RESIDUAL_OPENCODE_PHRASES:
                assert phrase not in text, f"profile {profile_id} doctrine {doc_id} leaked OpenCode phrase {phrase!r}"

    # Conductors: omit all worker-only sections (including nested inner slots) & keep all 12 guardrails
    for cond_prof in ("claude_conductor", "agy_conductor"):
        text = pc.compose(cond_prof, strict=True)["text"]
        for g in GUARDRAILS:
            assert g in text, f"{cond_prof} lost shared guardrail {g!r}"
        for heading, phrase in WORKER_ONLY_SIGNATURES:
            assert heading not in text and phrase not in text, f"{cond_prof} leaked worker-only {heading!r}"

    # manager-quick profiles retired at C7 ([ap:U2PV19])
    assert "opencode_manager_quick" not in declared_profiles
    assert "claude_manager_quick" not in declared_profiles


def test_at_ap11_opencode_rendered_agents_zero_leaked_markers():
    """AT-AP11 (AP-P7 seam): all 116 opencode_server.rendered_agent_bytes() payloads carry ZERO
    leaked @slot/@end/opencode-only/worker-only markers (green once AP-P7 cuts over all 3 OpenCode
    templates to prompt_profile)."""
    _import_prompt_composer()
    _ensure_paths(SCRIPTS)
    import opencode_server as s

    rendered = s.rendered_agent_bytes()
    assert len(rendered) == 116
    for fname, raw in rendered.items():
        text = raw.decode("utf-8")
        assert not LEAKED_MARKER_RE.search(text), f"rendered OpenCode agent {fname} leaked marker!"
