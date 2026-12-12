"""The Claude seat prompt composer (claude_headless/seat_prompt.py), offline: the quick worker and cast worker prompts
are the real slot-marked doctrine with only the declared native replacements applied, end in the native seat runtime and
the context binding, never carry a seat's own id, and warn loudly on a broken slot (never refuse; strict mode refuses
with the typed error).

A Conductor reads the one worker_doctrine with its ``worker_only_*`` slots omitted and its wait/context passages deferred
to the runtime: never a second copy of the doctrine, at most 26,000 UTF-8 bytes. The doctrine itself marks those sections
(``<!-- @slot:worker_only_N -->`` … ``<!-- @end:worker_only_N -->``): the code holds no list of headings, so a heading
edit inside a slot is free, and a malformed marker set is loud without costing a guardrail.
"""
import hashlib
import re
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import prompt_composer as pc  # noqa: E402  (path set above)
import published_source  # noqa: E402  (path set above)
from claude_headless import seat_prompt as sp  # noqa: E402  (path set above)
from claude_headless.context import RUNTIME  # noqa: E402  (path set above)

REPO = sp.REPO
PROMPTS = REPO / "agents" / "prompts"
OVERLAYS = PROMPTS / "overlays"
FRAGMENTS = PROMPTS / "fragments" / "claude"
CLAUDE_QUICK = ("quick-opus55-medium", "quick-opus55-high", "quick-opus55-xhigh", "quick-opus55-max",
                "quick-fable51-medium", "quick-fable51-high", "quick-fable51-xhigh", "quick-fable51-max",
                "quick-fable52-medium", "quick-fable52-high", "quick-fable52-xhigh", "quick-fable52-max")
NO_MARKERS = re.compile(r"<!--\s*(?:@(?:slot|end):|/?opencode-only|worker-only:)", re.IGNORECASE)


def read(path):
    return path.read_text(encoding="utf-8")


def preamble(name: str) -> str:
    return read(OVERLAYS / name).strip()


def expanded(path) -> str:
    """One overlay with the manifest's stable launcher tokens expanded, as prompt_composer emits it."""
    text = read(path)
    for token, relative in (("{{OC_SEAT}}", "scripts/oc_seat.sh"),
                            ("{{OC_SELF_RESUME}}", "scripts/oc_self_resume.sh"),
                            ("{{OC_SH}}", "scripts/oc.sh")):
        text = text.replace(token, str(published_source.stable_entry(relative, origin=pc.__file__)))
    return text.strip()


def test_quick_prompt_is_preamble_body_doctrine_runtime_in_that_order():
    r = sp.compose_quick_worker_prompt("quick-opus55-high")
    text = r["text"]
    assert text.startswith(preamble("claude_quick_preamble.md"))
    body = read(PROMPTS / "quick_worker.md").strip()
    i_body = text.index(body)
    i_doc = text.index("# Quick Worker Instructions")
    i_runtime = text.index("# RUNTIME: TOP-LEVEL CLAUDE CODE SEAT")
    assert 0 < i_body < i_doc < i_runtime
    assert text.endswith(RUNTIME)
    assert r["kind"] == "quick-worker" and r["agent"] == "quick-opus55-high"
    assert r["profile"] == "claude_quick_worker" and r["runtime"] == "claude"
    assert set(r["slots_applied"]) == {
        "native_workdir", "native_workflowy_tools", "native_grep_glob", "native_helper_wait",
        "native_context", "native_oversized_output"}
    assert r["warnings"] == [] and r["drifted"] == []
    assert r["prompt_sha256"] == hashlib.sha256(text.encode()).hexdigest() and r["bytes"] == len(text.encode())
    assert not NO_MARKERS.search(text)


def test_quick_doctrine_is_the_slot_marked_source_with_the_declared_native_fragments():
    """No English-sentence anchor anywhere: the composed doctrine is the tracked source with exactly the six declared
    Claude fragments in place of the OpenCode mechanics, and every kept line word for word."""
    text = sp.compose_quick_worker_prompt("quick-opus55-high")["text"]
    assert read(sp.QUICK_SOURCE).startswith("# Quick Worker Instructions")
    for fragment in sorted(FRAGMENTS.glob("quick_native_*.md")):
        assert read(fragment).strip() in text, fragment.name
    assert "Your working directory is not your project." in text
    assert "Never write files here." in text
    for opencode_only in ("the shell tool's `workdir`", "the `grep` and `glob` tools", "`outputPath`",
                          "plugin-provided", "OpenCode's own", "`read` returns", "`read` tool", "no web tool"):
        assert opencode_only not in text, opencode_only
    assert not NO_MARKERS.search(text)


def test_cast_doctrine_is_the_slot_marked_source_with_the_declared_native_fragments():
    r = sp.compose_cast_worker_prompt("opus55")
    text = r["text"]
    assert "mode: subagent" not in text and "permissions:" not in text            # catalog body, no frontmatter
    assert text.startswith(preamble("claude_cast_preamble.md"))
    assert read(PROMPTS / "cast_worker.md").strip() in text
    assert "# Global Agent Instructions" in text
    assert text.endswith(RUNTIME)
    for fragment in sorted(FRAGMENTS.glob("worker_native_*.md")):
        assert read(fragment).strip() in text, fragment.name
    assert "worker-only" not in text
    assert r["kind"] == "cast-worker" and r["agent"] == "opus55" and r["profile"] == "claude_cast_worker"
    assert set(r["slots_applied"]) == {
        "worker_only_1", "worker_only_2", "worker_only_3", "worker_only_4", "worker_only_5", "worker_only_6",
        "native_workflowy_tools", "native_grep_glob", "native_context", "native_oversized_output"}
    assert r["warnings"] == [] and r["drifted"] == []
    assert not NO_MARKERS.search(text)


@pytest.mark.parametrize("compose,agent", [(sp.compose_quick_worker_prompt, a) for a in CLAUDE_QUICK]
                         + [(sp.compose_cast_worker_prompt, "opus55-xhigh")])
def test_native_mechanics_replace_the_opencode_ones(compose, agent):
    text = compose(agent, strict=True)["text"]
    for native in ("mcp__workflowy__node", "mcp__context__context_status", "run_in_background: true",
                   "Never `cmd &`", "Grep tool", "Read returns at most 2,000 lines", "scripts/oc_seat.sh",
                   "WebFetch and WebSearch", "no Agent tool", "`cc-…` id",
                   "the host refuses a root search it is certain of"):
        assert native in text, native
    for opencode_only in ("the shell tool's `workdir`", "the `grep` and `glob` tools", "`outputPath`",
                          "plugin-provided", "OpenCode's own", "`read` returns", "`read` tool",
                          "no web tool"):
        assert opencode_only not in text, opencode_only


def test_no_seat_identity_in_the_system_prompt_and_composition_is_deterministic():
    """The cc- id arrives in the first message: every seat of one agent shares one system prompt (and its cache)."""
    a = sp.compose_quick_worker_prompt("quick-opus55-high")
    b = sp.compose_quick_worker_prompt("quick-opus55-high")
    assert a == b
    assert "cc-0" not in a["text"] and "session cc-" not in a["text"]
    assert sp.compose_quick_worker_prompt("quick-opus55-max")["text"] == a["text"]   # same body for every level
    sources = {source["path"]: source["sha256"] for source in a["sources"]}
    assert str(PROMPTS / "quick_worker.md") in sources
    assert sources[str(sp.QUICK_SOURCE)] == hashlib.sha256(sp.QUICK_SOURCE.read_bytes()).hexdigest()


def test_slot_drift_composes_anyway_with_a_loud_warning_and_strict_refuses(tmp_path):
    """Dan, Manager-Session-185: a doctrine edit never stops a launch. The faulted slot keeps its passage, every other
    slot still resolves, the warning names the doctrine, line and fault, and strict raises the typed error."""
    source = sp.QUICK_SOURCE.read_text(encoding="utf-8")
    path = tmp_path / "quick_worker_doctrine.md"
    path.write_text(source.replace("<!-- @end:native_context -->", "<!-- @end:wrong_inner -->", 1), encoding="utf-8")
    r = sp.compose_quick_worker_prompt("quick-opus55-high", source=path)
    assert "slot_id_mismatch:native_context:wrong_inner" in r["drifted"]
    assert r["drift"] and all("PROMPT SLOT DRIFT" in warning for warning in r["drift"])
    assert any(warning in r["warnings"] for warning in r["drift"])
    assert any(str(path) in warning and "slot_id_mismatch:native_context:wrong_inner" in warning
               for warning in r["drift"])
    assert not NO_MARKERS.search(r["text"]) and r["text"].endswith(RUNTIME)
    assert "slot_id_mismatch:native_context:wrong_inner" in sp.drift_label(r)
    with pytest.raises(pc.PromptSlotError) as error:
        sp.compose_quick_worker_prompt("quick-opus55-high", source=path, strict=True)
    assert "slot_id_mismatch:native_context:wrong_inner" in error.value.faults
    assert issubclass(pc.PromptSlotError, ValueError)


def test_new_residual_opencode_text_warns_and_strict_refuses(tmp_path):
    path = tmp_path / "quick_worker_doctrine.md"
    path.write_text(sp.QUICK_SOURCE.read_text(encoding="utf-8") + "\nPrefer OpenCode's own todo tool.\n",
                    encoding="utf-8")
    r = sp.compose_quick_worker_prompt("quick-opus55-high", source=path)
    assert len(r["warnings"]) == 1 and "Residual OpenCode-only text" in r["warnings"][0]
    with pytest.raises(ValueError, match="Residual OpenCode-only text"):
        sp.compose_quick_worker_prompt("quick-opus55-high", source=path, strict=True)


def test_empty_doctrine_unknown_agent_and_bad_names_refuse(tmp_path):
    empty = tmp_path / "quick_worker_doctrine.md"
    empty.write_text("  \n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        sp.compose_quick_worker_prompt("quick-opus55-high", source=empty)
    with pytest.raises(ValueError, match="agent"):
        sp.compose_quick_worker_prompt("quick-opus99")
    with pytest.raises(ValueError, match="agent"):
        sp.compose_quick_worker_prompt("../manager")


def test_the_seat_composer_holds_no_english_anchor_machinery():
    """H22 retirement: the composers are routes onto prompt_composer, with no override tuple, span stripper or
    ``adapt`` left behind for a future edit to resurrect."""
    for retired in ("QUICK_OVERRIDES", "CAST_OVERRIDES", "CONDUCTOR_OVERRIDES", "CONDUCTOR_CAST_OVERRIDES",
                    "AGY_CONDUCTOR_OVERRIDES", "AGY_CAST_OVERRIDES", "AGY_CONDUCTOR_CAST_OVERRIDES",
                    "_CONDUCTOR_WAIT_ANCHOR", "WORKER_ONLY_MARKER", "strip_worker_only_spans",
                    "apply_overrides", "adapt"):
        assert not hasattr(sp, retired), retired


# ------------------------------------------------------------------------------------ the Conductor (U2a)

def test_conductor_prompt_is_preamble_body_doctrine_runtime_and_stands_alone():
    """Role policy `replace`: Claude Code's own coding prompt is dropped, so the composed text is the whole prompt."""
    r = sp.compose_conductor_prompt(strict=True)
    text = r["text"]
    assert text.startswith(preamble("claude_conductor_preamble.md"))
    i_body = text.index("You are the CONDUCTOR of a program")
    i_doc = text.index("# Global Agent Instructions")
    i_runtime = text.index("# RUNTIME: CLAUDE CODE CONDUCTOR")
    assert 0 < i_body < i_doc < i_runtime and text.endswith(RUNTIME)
    assert r["kind"] == "conductor" and r["agent"] == "conductor" and r["warnings"] == []
    assert r["profile"] == "claude_conductor"
    assert r["slots_applied"] == pc.compose("claude_conductor", strict=True)["slots_applied"]
    assert {"native_context", "native_conductor_wait"} <= set(r["slots_applied"])
    assert {f"worker_only_{number}" for number in range(1, 7)} <= set(r["slots_applied"])
    paths = [source["path"] for source in r["sources"]]
    assert str(PROMPTS / "conductor.md") in paths and str(sp.CAST_SOURCE) in paths
    import json
    roles = json.loads((REPO / "config" / "claude-headless-roles.json").read_text(encoding="utf-8"))
    assert roles["conductor"]["system_prompt_mode"] == "replace" and "Agent" not in roles["conductor"]["tools"]
    assert roles["conductor"]["tools"] == roles["worker"]["tools"]   # all-or-nothing: same built-ins, Edit/Write/web included


def test_conductor_gpt_choices_use_6_1_without_a_subscription_multiplier():
    result = sp.compose_conductor_prompt(strict=True)
    runtime = " ".join(expanded(OVERLAYS / "claude_conductor_runtime.md").split())
    assert expanded(OVERLAYS / "claude_conductor_runtime.md") in result["text"]
    assert "`quick-sol61-fast-‹level›`" in runtime
    assert "`quick-sol61-‹level›`" in runtime
    assert "2 times the Standard rate in API pricing; subscription points unmeasured" in runtime
    assert "quick-sol62" not in runtime
    assert "2.5" not in runtime
    assert result["warnings"] == []


def test_conductor_doctrine_is_the_slot_resolved_source():
    """No second copy of the doctrine: the Conductor's body and worker doctrine are the tracked sources with exactly
    their declared slots resolved (worker-only omitted, the surviving native context replaced)."""
    text = sp.compose_conductor_prompt()["text"]
    body, _applied, body_faults, body_warnings = pc.resolve_slots(
        read(PROMPTS / "conductor.md"), doc_id="conductor", runtime="claude", role="conductor", strict=True)
    assert body_faults == [] and body_warnings == []
    assert "You are the CONDUCTOR of a program" in body
    assert body.strip() in text
    resolved, applied, faults, warnings = pc.resolve_slots(
        read(sp.CAST_SOURCE), doc_id="worker_doctrine", runtime="claude", role="conductor", strict=True)
    assert faults == [] and warnings == [] and applied
    assert resolved.strip() in text
    assert not NO_MARKERS.search(text)


def test_conductor_runtime_carries_the_script_dispatch_and_background_wait_rules():
    text = sp.compose_conductor_prompt()["text"]
    for rule in ("never a subagent", "No in-harness subagent", "scripts/oc_seat.sh quick --agent",
                 "helper**'s agent follows CAST [ap:DDXU5A]", "`ses_…` or `cc-…`", "run_in_background: true",
                 "timeout: 3600000", "--max 3000", "never above 3300",
                 "confirm that a background waiter is registered for every in-flight",
                 "End your turn", "Never `cmd &`", "write-ahead", "4 needs attention and 5 UNKNOWN",
                 "scripts/oc_self_resume.sh", "mcp__context__context_status", "mcp__workflowy__node",
                 "never writes code", "Every seat role now carries the same built-ins", "implementation authority",
                 "A steer reaches a busy Claude session at its next tool step", "`Manager-Session-NNN writes:`",
                 "`Manager-Session-NNN rules, under [ap:X]:`", "`Question from worker on [ap:S] (not Dan)`",
                 "`via Inbox-NNN`", "`Inbox-NNN writes:`", "`Inbox-NNN rules, under [ap:9YT8P2]:`",
                 "dispatch --agent ‹cast agent›", "the same command with `--lead`",
                 "A Claude agent's lead seat is always fresh", "resume ‹id› --socket",
                 "a new flat leg, or the same interrupted piece", "execution: {backend: claude",
                 "the host refuses a root search it is certain of"):
        assert rule in text, rule
    for opencode_only in ("the shell tool's `workdir`", "the `grep` and `glob` tools", "`outputPath`",
                          "plugin-provided", "OpenCode's own", "Watch your fill with the context_status tool",
                          "no Edit or Write tool", "no web tool"):
        assert opencode_only not in text, opencode_only
    assert "cannot dispatch that worker yet" not in text                    # fresh seats: every worker has a script
    assert "cc-0" not in text and sp.compose_conductor_prompt() == sp.compose_conductor_prompt()   # no id; deterministic


@pytest.mark.parametrize("where", ["conductor", "agents"])
def test_conductor_slot_drift_composes_anyway_with_a_loud_warning(tmp_path, where):
    if where == "conductor":
        source = read(PROMPTS / "conductor.md")
        drifted = source.replace("<!-- @end:native_conductor_wait -->", "<!-- @end:wrong_wait -->", 1)
        doc = "conductor"
    else:
        source = read(sp.CAST_SOURCE)                    # the worker doctrine a Conductor resolves
        drifted = source.replace("<!-- @end:native_context -->", "<!-- @end:wrong_ctx -->", 1)
        doc = "worker_doctrine"
    path = tmp_path / f"{doc}.md"
    path.write_text(drifted, encoding="utf-8")
    kw = {"agent_source": path} if where == "conductor" else {"source": path}
    r = sp.compose_conductor_prompt(**kw)
    assert f"slot_id_mismatch:{'native_conductor_wait:wrong_wait' if where == 'conductor' else 'native_context:wrong_ctx'}" \
        in r["drifted"]
    assert r["drift"] and all("PROMPT SLOT DRIFT" in warning for warning in r["drift"])
    assert r["text"].endswith(RUNTIME)
    with pytest.raises(pc.PromptSlotError):
        sp.compose_conductor_prompt(strict=True, **kw)


def test_conductor_residual_subagent_text_warns_and_strict_refuses(tmp_path):
    path = tmp_path / "worker_doctrine.md"
    path.write_text(read(sp.CAST_SOURCE).replace(      # inside a kept section
        "## Workflowy tool file paths", "Dispatch it with the `subagent` tool.\n\n## Workflowy tool file paths", 1),
        encoding="utf-8")
    r = sp.compose_conductor_prompt(source=path)
    assert len(r["warnings"]) == 1 and "Residual OpenCode-only text" in r["warnings"][0]
    with pytest.raises(ValueError, match="Residual OpenCode-only text"):
        sp.compose_conductor_prompt(source=path, strict=True)


# ------------------------------------ C2/C2b · the Conductor's cut of the worker doctrine

CUT_SECTIONS = (
    # (the heading a Conductor loses, the heading that follows it, a phrase of its body): the seven worker-only sections.
    # The doctrine marks them with worker_only_* slots; this table is what the slots must amount to, an oracle that never
    # reads the manifest: a heading moved out of a slot leaks, a guardrail moved in disappears.
    ("## 👋 First, a heads-up: the Workflowy tools, and source code", "## Workflowy is the durable blackboard",
     "One habit to change before anything else"),
    ("## Loading an Anchor Point — how every job here begins", "## Working in Workflowy — the essentials",
     "Loading is a context step, not a reply."),
    ("### The calls you actually make", "### 🗺️ Think: file search = Slice Catalog", "Grep inside a note"),
    ("### 🗺️ Think: file search = Slice Catalog", "### Guardrails (each has cost a real run)",
     "The Slice Catalog *is* your file search."),
    ("### How a worker finishes", "## Workflowy tool file paths",
     "The Primary Worker Clause and your role manual say what you owe"),
    ("### When context runs low — routine duty for every agent", "## Oversized tool output", "Never degrade silently."),
    ("## Oversized tool output", None, "Paging in `read`:"),
)
KEPT_HEADINGS = (   # every heading outside the worker-only slots: all of them reach a Conductor
    "# Global Agent Instructions — Dan's OpenCode Environment",
    "## Workflowy is the durable blackboard",
    "## Working in Workflowy — the essentials",
    "### The one idea",
    "### Vocabulary you will meet",
    "### Guardrails (each has cost a real run)",
    "## Workflowy tool file paths",
    "## How Dan addresses agents",
    "## Context regime — your window, your target, and human-directed loads",
)
GUARDRAILS = (   # each guardrail's opening: all twelve stay, in order, none renumbered
    "**Read before you edit.**", "**Write only where you are allowed to.**", "**Complete, don't delete.**",
    "**Tags, AP-IDs and `record_kind` go through parameters**", "**One heavy refresh at most.**",
    "**Never a mutation and its confirming read in the same parallel batch.**", "**Large outputs and long commands:**",
    "**Never loop `map.refresh`.**", "**A frozen page refuses writes.**", "**Known edges:**",
    "**Words never go inside a command's quotes:**",
    "**A headless Chrome runs through `scripts/headless_chrome.sh`, never naked.**",
)
CONDUCTORS = {   # each Conductor's composer and its runtime overlay: by backend
    "claude": ("compose_conductor_prompt", "claude_conductor_runtime.md"),
    "agy": ("compose_agy_conductor_prompt", "agy_conductor_runtime.md"),
}
SLOT_OPEN = "<!-- @slot:{slot} -->"
SLOT_END = "<!-- @end:{slot} -->"


def slot_body(source: str, slot: str) -> str:
    """The text between one container slot's marker lines."""
    begin = source.index(SLOT_OPEN.format(slot=slot)) + len(SLOT_OPEN.format(slot=slot))
    end = source.index(SLOT_END.format(slot=slot), begin)
    return source[begin:end]


def cut_of(source: str) -> str:
    """The doctrine a Conductor reads: every worker_only_* container gone, from its start marker line through its end
    marker line (the marker lines and the interior go, exactly as the resolver consumes them)."""
    out = source
    for number in range(1, 7):
        slot = f"worker_only_{number}"
        begin = out.index(SLOT_OPEN.format(slot=slot))
        end = out.index(SLOT_END.format(slot=slot), begin) + len(SLOT_END.format(slot=slot))
        if out.startswith("\r\n", end):
            end += 2
        elif out.startswith("\n", end):
            end += 1
        out = out[:begin] + out[end:]
    return out


def conductor(backend: str):
    return (getattr(sp, CONDUCTORS[backend][0]), CONDUCTORS[backend][1])


def test_c2b_the_doctrine_marks_the_seven_sections_and_keeps_every_guardrail_outside():
    """Unit 6 / H22: worker_doctrine.md owns its own worker-only boundary as five non-empty worker_only_* containers
    (worker_only_1 holds the retired notice slot and is empty), the seven headings lie inside them, all twelve
    guardrails and every kept heading lie outside, and no legacy ``worker-only:`` comment survives."""
    source = read(sp.CAST_SOURCE)
    assert "<!-- worker-only:" not in source
    contents = "".join(slot_body(source, f"worker_only_{number}") for number in range(1, 7))
    worker_headings = [heading for heading, _end, _phrase in CUT_SECTIONS]
    for heading in worker_headings:
        assert any(line == heading for line in contents.split("\n")), heading
    for heading, _end, phrase in CUT_SECTIONS:
        assert heading in contents and phrase in contents, heading
    kept = cut_of(source)
    for heading in worker_headings:
        assert heading not in kept, heading                        # all seven gone from the Conductor's copy
    for heading in KEPT_HEADINGS:
        assert kept.count(heading + "\n") == 1 and heading not in contents, heading
    for opening in GUARDRAILS:
        assert opening in kept, opening
    assert kept.startswith("# Global Agent Instructions")


def test_c2b_a_doctrine_with_no_marker_at_all_is_loud(tmp_path):
    """Every marker wiped (a bad merge, a rewrite from memory) would quietly put the whole doctrine back into every
    Conductor prompt. That is a fault too, so it is named, and the prompt is visibly over the byte ceiling."""
    source = read(sp.CAST_SOURCE)
    for number in range(1, 7):
        slot = f"worker_only_{number}"
        source = source.replace(SLOT_OPEN.format(slot=slot) + "\n", "").replace(SLOT_END.format(slot=slot) + "\n", "")
    path = tmp_path / "worker_doctrine.md"
    path.write_text(source, encoding="utf-8")
    r = sp.compose_conductor_prompt(source=path)
    assert "slot_missing:worker_only_1" in r["drifted"]
    assert r["drift"] and all("PROMPT SLOT DRIFT" in warning for warning in r["drift"])
    assert r["bytes"] > 26_000
    with pytest.raises(pc.PromptSlotError):
        sp.compose_conductor_prompt(source=path, strict=True)



@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2b_conductor_doctrine_is_the_one_source_minus_its_omitted_slots(backend):
    """No second copy of the doctrine and no list of headings in the code: the Conductor's doctrine is worker_doctrine.md
    with exactly its worker_only_* slots omitted and not one byte otherwise changed; nothing editor-facing (a slot
    marker, the notice) reaches the Conductor; the source is still recorded and hashed as itself."""
    compose, runtime_overlay = conductor(backend)
    r = compose(strict=True)
    text = r["text"]
    resolved, _applied, faults, warnings = pc.resolve_slots(
        read(sp.CAST_SOURCE), doc_id="worker_doctrine", runtime=("claude" if backend == "claude" else "antigravity"),
        role="conductor", strict=True)
    assert faults == [] and warnings == []
    assert resolved.strip() in text
    assert "worker-only" not in text and not NO_MARKERS.search(text)
    assert expanded(OVERLAYS / runtime_overlay) in text
    assert [source["path"] for source in r["sources"]].count(str(sp.CAST_SOURCE)) == 1
    assert {source["path"]: source["sha256"] for source in r["sources"]}[str(sp.CAST_SOURCE)] == \
        hashlib.sha256(sp.CAST_SOURCE.read_bytes()).hexdigest()
    assert not (REPO / "agents" / "AGENTS_CONDUCTOR.md").exists()


@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2_conductor_prompts_lose_the_worker_only_doctrine_and_stay_under_26000_bytes(backend):
    """43,017 B (Antigravity) and 41,275 B (Claude Code) before the cut: at most 26,000 UTF-8 bytes after it, with
    every guardrail, pagination and the Conductor-critical passages still there."""
    compose, _runtime_overlay = conductor(backend)
    r = compose(strict=True)
    text = r["text"]
    assert r["bytes"] == len(text.encode("utf-8")) <= 26_000, f"{r['bytes']} B"
    for heading, _end, phrase in CUT_SECTIONS:
        assert heading not in text and phrase not in text, heading
    for worker_only in ("@beacon[", "A worker usually already holds a beacon slice in its dispatch",
                        "The Primary Worker Clause and your role manual", "stop cleanly**"):
        assert worker_only not in text, worker_only
    guardrails = text[text.index("### Guardrails (each has cost a real run)"):text.index("## Workflowy tool file paths")]
    assert [int(number) for number in re.findall(r"(?m)^(\d+)\. \*\*", guardrails)] == list(range(1, 13))
    for number, opening in enumerate(GUARDRAILS, 1):
        assert f"\n{number}. {opening}" in guardrails, (number, opening)
    for kept in ("PAGINATION IS ACTIVE", "## Workflowy is the durable blackboard", "think `sift`", "### The one idea",
                 "### Vocabulary you will meet", "## Workflowy tool file paths", "## How Dan addresses agents",
                 "## Context regime", "Measure, never estimate", "Targets, not walls", "200K tokens",
                 "Handoff module [ap:Q7LJJB] §0"):
        assert kept in text, kept
    assert text.count("config/record_kinds.toml") == 1 and "config/record_kinds.toml" in guardrails
    assert r["warnings"] == [] and r["drifted"] == []


def test_c2_worker_prompts_keep_every_worker_section_and_no_marker():
    """The cut is the Conductor's alone: a dispatched cast worker still reads all seven sections, word for word, with no
    marker line at all (the slots are resolved in place), and no worker-only name is among its omitted slots. The one
    record_kind rule lives in Guardrail 4 (the point.capture row points there)."""
    r = sp.compose_cast_worker_prompt("opus55", strict=True)
    text = r["text"]
    source = read(sp.CAST_SOURCE)
    assert text.count("<!-- @slot:") == 0 and text.count("<!-- @end:") == 0
    for heading, _end, phrase in CUT_SECTIONS:
        assert heading in text, heading                          # all seven headings
        assert phrase in source, phrase                          # and the oracle's phrases are the doctrine's own words
    for slot in ("native_workflowy_tools", "native_grep_glob", "native_context", "native_oversized_output"):
        assert slot in r["slots_applied"]
    assert r["warnings"] == []
    assert text.count("config/record_kinds.toml") == 1 and "Guardrail 4" in text
    assert "config/record_kinds.toml" in text[text.index("### Guardrails (each has cost a real run)"):
                                              text.index("## Workflowy tool file paths")]
    assert set(sp.compose_quick_worker_prompt("quick-opus55-high", strict=True)["slots_applied"]) == {
        "native_workdir", "native_workflowy_tools", "native_grep_glob", "native_helper_wait",
        "native_context", "native_oversized_output"}


def _level(heading: str) -> str:
    return "#" * (len(heading) - len(heading.lstrip("#")))


@pytest.mark.parametrize("backend", ["claude", "agy"])
@pytest.mark.parametrize("start,_end,_phrase", CUT_SECTIONS, ids=[s[3:20] for s, _e, _p in CUT_SECTIONS])
def test_c2b_a_heading_edit_inside_a_slot_cannot_change_a_conductor_prompt(tmp_path, backend, start, _end, _phrase):
    """H22: the resolver reads markers, not headings. A worker-only heading renamed inside its slot is no drift at all,
    and the Conductor prompt comes out byte for byte as it was: the section, and whatever was split off beside it, still
    goes."""
    compose, _runtime_overlay = conductor(backend)
    source = read(sp.CAST_SOURCE)
    edited = source.replace(start + "\n", _level(start) + " A reworded heading\n", 1)
    assert edited != source
    path = tmp_path / "worker_doctrine.md"
    path.write_text(edited, encoding="utf-8")
    r = compose(source=path, strict=True)                         # strict: one drift line or warning fails here
    assert r["text"] == compose(strict=True)["text"]              # the same prompt as from the unedited doctrine
    assert r["warnings"] == [] and r["drifted"] == []
    for heading, _end, phrase in CUT_SECTIONS:
        assert heading not in r["text"] and phrase not in r["text"], heading
    assert "A reworded heading" not in r["text"]


@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2b_a_heading_edit_outside_the_slots_never_costs_a_guardrail(tmp_path, backend):
    """Unmarked text always reaches a Conductor, whatever its heading says: renaming the Guardrails heading keeps all
    twelve guardrails, in order, with no drift."""
    compose, _runtime_overlay = conductor(backend)
    source = read(sp.CAST_SOURCE)
    edited = source.replace("### Guardrails (each has cost a real run)\n", "### Guardrails\n", 1)
    assert edited != source
    path = tmp_path / "worker_doctrine.md"
    path.write_text(edited, encoding="utf-8")
    r = compose(source=path, strict=True)
    assert r["warnings"] == [] and r["drifted"] == []
    doctrine = r["text"]
    for number, opening in enumerate(GUARDRAILS, 1):
        assert f"\n{number}. {opening}" in doctrine, (number, opening)
    assert doctrine.count("config/record_kinds.toml") == 1
