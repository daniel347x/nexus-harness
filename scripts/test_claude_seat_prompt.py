"""The Claude seat prompt composer (claude_headless/seat_prompt.py), offline: the quick worker and cast worker prompts are
the real doctrine with only the declared OpenCode-only passages replaced, end in the native seat runtime and the context
binding, never carry a seat's own id, and warn loudly on doctrine drift (never refuse; strict mode refuses).

A Conductor (Unit 2 C2) reads the one agents/AGENTS.md with its seven worker-only sections stripped by exact heading and
its wait/context passages deferred to the runtime: never a second copy of the doctrine, at most 26,000 UTF-8 bytes."""
import hashlib
import re

import pytest

from claude_headless import seat_prompt as sp
from claude_headless.context import RUNTIME

CLAUDE_QUICK = ("quick-opus55-medium", "quick-opus55-high", "quick-opus55-xhigh", "quick-opus55-max",
                "quick-fable51-medium", "quick-fable51-high", "quick-fable51-xhigh", "quick-fable51-max",
                "quick-fable52-medium", "quick-fable52-high", "quick-fable52-xhigh", "quick-fable52-max")


def undo(text: str, overrides) -> str:
    for _name, anchor, replacement in overrides:
        text = text.replace(replacement, anchor, 1)
    return text


def test_quick_prompt_is_preamble_body_doctrine_runtime_in_that_order():
    r = sp.compose_quick_worker_prompt("quick-opus55-high")
    text = r["text"]
    assert text.startswith(sp.QUICK_PREAMBLE.strip())
    body, _, _ = sp.agent_body("quick-opus55-high")
    i_body = text.index(body)
    i_doc = text.index("# Quick Worker Instructions")
    i_runtime = text.index("# RUNTIME: TOP-LEVEL CLAUDE CODE SEAT")
    assert 0 < i_body < i_doc < i_runtime
    assert text.endswith(RUNTIME)
    assert r["kind"] == "quick-worker" and r["agent"] == "quick-opus55-high"
    assert r["overrides"] == [name for name, _, _ in sp.QUICK_OVERRIDES]
    assert r["warnings"] == []
    assert r["prompt_sha256"] == hashlib.sha256(text.encode()).hexdigest() and r["bytes"] == len(text.encode())


def test_quick_doctrine_is_the_source_with_only_the_declared_overrides():
    text = sp.compose_quick_worker_prompt("quick-opus55-high")["text"]
    start = text.index("# Quick Worker Instructions")
    end = text.index(sp.SEPARATOR + sp.NATIVE_SEAT_RUNTIME.strip())
    source = sp.QUICK_SOURCE.read_text(encoding="utf-8")
    assert undo(text[start:end], sp.QUICK_OVERRIDES) == source.strip()


def test_cast_doctrine_is_the_source_with_only_the_declared_overrides():
    r = sp.compose_cast_worker_prompt("opus55")
    text = r["text"]
    assert "mode: subagent" not in text and "permissions:" not in text            # frontmatter stripped
    assert text.startswith(sp.CAST_PREAMBLE.strip() + sp.SEPARATOR + sp.agent_body("opus55")[0])
    start = text.index("# Global Agent Instructions")
    end = text.index(sp.SEPARATOR + sp.NATIVE_CAST_RUNTIME.strip())
    assert undo(text[start:end], sp.CAST_OVERRIDES) == sp.CAST_SOURCE.read_text(encoding="utf-8").strip()
    assert r["overrides"] == [name for name, _, _ in sp.CAST_OVERRIDES] and r["warnings"] == []
    assert text.endswith(RUNTIME) and r["kind"] == "cast-worker"


@pytest.mark.parametrize("compose,agent", [(sp.compose_quick_worker_prompt, a) for a in CLAUDE_QUICK]
                         + [(sp.compose_cast_worker_prompt, "opus55-xhigh")])
def test_native_mechanics_replace_the_opencode_ones(compose, agent):
    text = compose(agent, strict=True)["text"]
    for native in ("mcp__workflowy__node", "mcp__context__context_status", "run_in_background: true",
                   "Never `cmd &`", "Grep tool", "Read returns at most 2,000 lines", sp.OC_SEAT,
                   "WebFetch and WebSearch", "no Agent tool", "`cc-…` id", sp.ROOT_SEARCH_ENFORCEMENT):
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
    assert [s["path"] for s in a["sources"]] == [str(sp.AGENT_DIR / "quick-opus55-high.md"), str(sp.QUICK_SOURCE)]
    assert a["sources"][1]["sha256"] == hashlib.sha256(sp.QUICK_SOURCE.read_bytes()).hexdigest()


@pytest.mark.parametrize("mutation", ["missing", "repeated"])
def test_doctrine_drift_composes_anyway_with_a_loud_warning_naming_the_anchor(tmp_path, mutation):
    """Dan, Manager-Session-185: a doctrine edit never stops a launch. The drifted override is skipped (its passage
    keeps the OpenCode wording), every other override still applies, and the warning names it; strict refuses."""
    source = sp.QUICK_SOURCE.read_text(encoding="utf-8")
    name, anchor, replacement = sp.QUICK_OVERRIDES[2]
    drifted = source.replace(anchor, "reworded") if mutation == "missing" else source + "\n" + anchor + "\n"
    path = tmp_path / "AGENTS.md"
    path.write_text(drifted, encoding="utf-8")
    r = sp.compose_quick_worker_prompt("quick-opus55-high", source=path)
    assert r["drifted"] == [name] and name not in r["overrides"]
    assert r["overrides"] == [n for n, _, _ in sp.QUICK_OVERRIDES if n != name]
    assert len(r["drift"]) == 1 and r["drift"][0] in r["warnings"]
    assert "DOCTRINE DRIFT" in r["drift"][0] and repr(name) in r["drift"][0] and "seat_prompt.py" in r["drift"][0]
    assert replacement not in r["text"] and r["text"].endswith(RUNTIME)
    assert sp.drift_label(r) == name
    with pytest.raises(ValueError, match="DOCTRINE DRIFT"):
        sp.compose_quick_worker_prompt("quick-opus55-high", source=path, strict=True)


def test_new_opencode_only_text_warns_and_strict_refuses(tmp_path):
    path = tmp_path / "AGENTS.md"
    path.write_text(sp.QUICK_SOURCE.read_text(encoding="utf-8") + "\nPrefer OpenCode's own todo tool.\n",
                    encoding="utf-8")
    r = sp.compose_quick_worker_prompt("quick-opus55-high", source=path)
    assert len(r["warnings"]) == 1 and "OpenCode-owned tool guidance" in r["warnings"][0]
    with pytest.raises(ValueError, match="Residual OpenCode-only text"):
        sp.compose_quick_worker_prompt("quick-opus55-high", source=path, strict=True)


def test_empty_doctrine_unknown_agent_and_bad_names_refuse(tmp_path):
    empty = tmp_path / "AGENTS.md"
    empty.write_text("  \n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        sp.compose_quick_worker_prompt("quick-opus55-high", source=empty)
    with pytest.raises(ValueError, match="no agent file"):
        sp.compose_quick_worker_prompt("quick-opus99")
    with pytest.raises(ValueError, match="not an agent name"):
        sp.compose_quick_worker_prompt("../manager")


# ------------------------------------------------------------------------------------ the Conductor (U2a)

def test_conductor_prompt_is_preamble_body_doctrine_runtime_and_stands_alone():
    """Role policy `replace`: Claude Code's own coding prompt is dropped, so the composed text is the whole prompt."""
    r = sp.compose_conductor_prompt(strict=True)
    text = r["text"]
    assert text.startswith(sp.CONDUCTOR_PREAMBLE.strip())
    i_body = text.index("You are the CONDUCTOR of a program")
    i_doc = text.index("# Global Agent Instructions")
    i_runtime = text.index("# RUNTIME: CLAUDE CODE CONDUCTOR")
    assert 0 < i_body < i_doc < i_runtime and text.endswith(RUNTIME)
    assert r["kind"] == "conductor" and r["agent"] == "conductor" and r["warnings"] == []
    assert r["overrides"] == (["conductor:" + n for n, _, _ in sp.CONDUCTOR_OVERRIDES]
                              + [n for n, _ in sp.CONDUCTOR_OMIT_SECTIONS]              # the cut, then the one
                              + [n for n, _, _ in sp.CONDUCTOR_CAST_OVERRIDES])         # override that survives it
    assert [s["path"] for s in r["sources"]] == [str(sp.AGENT_DIR / "conductor.md"), str(sp.CAST_SOURCE)]
    import json
    roles = json.loads((sp.REPO / "config" / "claude-headless-roles.json").read_text(encoding="utf-8"))
    assert roles["conductor"]["system_prompt_mode"] == "replace" and "Agent" not in roles["conductor"]["tools"]
    assert roles["conductor"]["tools"] == roles["worker"]["tools"]   # all-or-nothing: same built-ins, Edit/Write/web included


def test_conductor_gpt_choices_use_6_1_without_a_subscription_multiplier():
    result = sp.compose_conductor_prompt(strict=True)
    runtime = " ".join(sp.NATIVE_CONDUCTOR_RUNTIME.split())
    assert sp.NATIVE_CONDUCTOR_RUNTIME.strip() in result["text"]
    assert "`quick-sol61-fast-‹level›`" in runtime
    assert "`quick-sol61-‹level›`" in runtime
    assert "2 times the Standard rate in API pricing; subscription points unmeasured" in runtime
    assert "quick-sol62" not in runtime
    assert "2.5" not in runtime
    assert result["warnings"] == []


def test_conductor_doctrine_is_the_sources_with_only_the_declared_overrides():
    text = sp.compose_conductor_prompt()["text"]
    body = sp.without_frontmatter(sp.AGENT_DIR.joinpath("conductor.md").read_text(encoding="utf-8"),
                                  sp.AGENT_DIR / "conductor.md").strip()
    start = text.index("You are the CONDUCTOR of a program")
    end = text.index(sp.SEPARATOR + "# Global Agent Instructions")
    assert undo(text[start:end], sp.CONDUCTOR_OVERRIDES) == body
    start = text.index("# Global Agent Instructions")
    end = text.index(sp.SEPARATOR + sp.NATIVE_CONDUCTOR_RUNTIME.strip())
    assert undo(text[start:end], sp.CONDUCTOR_CAST_OVERRIDES) == cut(sp.CAST_SOURCE.read_text(encoding="utf-8")).strip()


def test_conductor_runtime_carries_the_script_dispatch_and_background_wait_rules():
    text = sp.compose_conductor_prompt()["text"]
    for rule in ("never a subagent", "No in-harness subagent", f"bash {sp.OC_SEAT} quick --agent",
                 "helper**'s agent follows CAST [ap:DDXU5A]", "`ses_…` or `cc-…`", "run_in_background: true", "timeout: 3600000",
                 "--max 3000", "never above 3300", "confirm that a background waiter is registered for every in-flight",
                 "End your turn", "Never `cmd &`", "write-ahead", "4 needs attention and 5 UNKNOWN",
                 f"bash {sp.OC_SELF_RESUME}", "mcp__context__context_status", "mcp__workflowy__node",
                 "never writes code", "Every seat role now carries the same built-ins", "implementation authority",
                 "A steer reaches a busy Claude session at its next tool step", "`Manager-Session-NNN writes:`",
                 "`Manager-Session-NNN rules, under [ap:X]:`", "`Question from worker on [ap:S] (not Dan)`",
                 "`via Inbox-NNN`", "`Inbox-NNN writes:`", "`Inbox-NNN rules, under [ap:9YT8P2]:`",
                 f"bash {sp.OC_SEAT} dispatch --agent ‹cast agent›",
                 "the same command with `--lead`", "A Claude agent's lead seat is always fresh",
                 f"bash {sp.OC_SEAT} resume ‹id›", "a new flat leg, or the same interrupted piece",
                 "execution: {backend: claude", sp.ROOT_SEARCH_ENFORCEMENT):
        assert rule in text, rule
    for opencode_only in ("the shell tool's `workdir`", "the `grep` and `glob` tools", "`outputPath`",
                          "plugin-provided", "OpenCode's own", "Watch your fill with the context_status tool",
                          "no Edit or Write tool", "no web tool"):
        assert opencode_only not in text, opencode_only
    assert "cannot dispatch that worker yet" not in text                    # fresh seats: every worker has a script
    assert "cc-0" not in text and sp.compose_conductor_prompt() == sp.compose_conductor_prompt()   # no id; deterministic


@pytest.mark.parametrize("where", ["conductor", "agents"])
@pytest.mark.parametrize("mutation", ["missing", "repeated"])
def test_conductor_drift_composes_anyway_with_a_loud_warning(tmp_path, where, mutation):
    if where == "conductor":
        source = (sp.AGENT_DIR / "conductor.md").read_text(encoding="utf-8")
        name, anchor, _ = sp.CONDUCTOR_OVERRIDES[0]
        skipped = "conductor:" + name
    else:
        source = sp.CAST_SOURCE.read_text(encoding="utf-8")       # the one cast override a Conductor still applies
        name, anchor, _ = sp.CONDUCTOR_CAST_OVERRIDES[0]
        skipped = name
    # A repeat goes inside a kept section (the context regime): text appended after the last heading would be
    # stripped with that last section and never reach a Conductor.
    repeated = (source + "\n" + anchor + "\n" if where == "conductor"
                else source.replace("### When context runs low", anchor + "\n\n### When context runs low", 1))
    drifted = source.replace(anchor, "reworded") if mutation == "missing" else repeated
    path = tmp_path / "doctrine.md"
    path.write_text(drifted, encoding="utf-8")
    kw = {"agent_source": path} if where == "conductor" else {"source": path}
    r = sp.compose_conductor_prompt(**kw)
    assert r["drifted"] == [skipped] and skipped not in r["overrides"]
    assert len(r["drift"]) == 1 and "DOCTRINE DRIFT" in r["drift"][0] and "seat_prompt.py" in r["drift"][0]
    assert r["text"].endswith(RUNTIME)
    with pytest.raises(ValueError, match="DOCTRINE DRIFT"):
        sp.compose_conductor_prompt(strict=True, **kw)


def test_conductor_residual_subagent_text_warns_and_strict_refuses(tmp_path):
    path = tmp_path / "AGENTS.md"
    path.write_text(sp.CAST_SOURCE.read_text(encoding="utf-8").replace(      # inside a kept section
        "### When context runs low", "Dispatch it with the `subagent` tool.\n\n### When context runs low", 1),
        encoding="utf-8")
    r = sp.compose_conductor_prompt(source=path)
    assert len(r["warnings"]) == 1 and "OpenCode subagent tool" in r["warnings"][0]
    with pytest.raises(ValueError, match="Residual OpenCode-only text"):
        sp.compose_conductor_prompt(source=path, strict=True)


# --------------------------------------------- C2 · the Conductor's cut of agents/AGENTS.md (Unit 2)

CUT_SECTIONS = (
    # (the heading a Conductor loses, the heading that follows it, a phrase of its body): an oracle that never calls
    # seat_prompt. The Conductor reads the one source with exactly these seven sections gone.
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
GUARDRAILS = (   # each guardrail's opening: all twelve stay, in order, none renumbered
    "**Read before you edit.**", "**Write only where you are allowed to.**", "**Complete, don't delete.**",
    "**Tags, AP-IDs and `record_kind` go through parameters**", "**One heavy refresh at most.**",
    "**Never a mutation and its confirming read in the same parallel batch.**", "**Large outputs and long commands:**",
    "**Never loop `map.refresh`.**", "**A frozen page refuses writes.**", "**Known edges:**",
    "**Words never go inside a command's quotes:**",
    "**A headless Chrome runs through `scripts/headless_chrome.sh`, never naked.**",
)
CONDUCTORS = {   # each Conductor's composer, the override that survives the cut, and its runtime: by attribute name
    "claude": ("compose_conductor_prompt", "CONDUCTOR_CAST_OVERRIDES", "NATIVE_CONDUCTOR_RUNTIME"),
    "agy": ("compose_agy_conductor_prompt", "AGY_CONDUCTOR_CAST_OVERRIDES", "AGY_CONDUCTOR_RUNTIME"),
}


def cut(source: str) -> str:
    for start, end, _phrase in CUT_SECTIONS:
        a = source.index(start + "\n")
        b = source.index(end + "\n") if end else len(source)
        source = source[:a] + source[b:]
    return source


def guardrails_of(text: str) -> str:
    return text[text.index("### Guardrails (each has cost a real run)"):text.index("## Workflowy tool file paths")]


@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2_conductor_doctrine_is_the_one_source_with_exactly_seven_sections_cut(backend):
    """No second copy of the doctrine: undo the one override that survives the cut and the Conductor's doctrine is
    agents/AGENTS.md with the seven worker-only sections gone and not one byte otherwise changed; the source is still
    recorded and hashed as itself."""
    compose, cast_overrides, runtime = (getattr(sp, name) for name in CONDUCTORS[backend])
    r = compose(strict=True)
    text = r["text"]
    start = text.index("# Global Agent Instructions")
    end = text.index(sp.SEPARATOR + runtime.strip())
    assert undo(text[start:end], cast_overrides) == cut(sp.CAST_SOURCE.read_text(encoding="utf-8")).strip()
    assert [s["path"] for s in r["sources"]] == [str(sp.AGENT_DIR / "conductor.md"), str(sp.CAST_SOURCE)]
    assert r["sources"][1]["sha256"] == hashlib.sha256(sp.CAST_SOURCE.read_bytes()).hexdigest()
    assert not (sp.REPO / "agents" / "AGENTS_CONDUCTOR.md").exists()
    assert len(sp.CONDUCTOR_OMIT_SECTIONS) == 7 and [n for n, _ in sp.CONDUCTOR_OMIT_SECTIONS] == [
        "omit-heads-up", "omit-loading-ap", "omit-calls-table", "omit-slice-catalog", "omit-worker-finishes",
        "omit-low-context", "omit-oversized-output"]
    assert [h for _, h in sp.CONDUCTOR_OMIT_SECTIONS] == [start for start, _end, _phrase in CUT_SECTIONS]


@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2_conductor_prompts_lose_the_worker_only_doctrine_and_stay_under_26000_bytes(backend):
    """43,017 B (Antigravity) and 41,275 B (Claude Code) before the cut: at most 26,000 UTF-8 bytes after it, with
    every guardrail, pagination and the Conductor-critical passages still there."""
    compose, _cast_overrides, _runtime = (getattr(sp, name) for name in CONDUCTORS[backend])
    r = compose(strict=True)
    text = r["text"]
    assert r["bytes"] == len(text.encode("utf-8")) <= 26_000, f"{r['bytes']} B"
    for start, _end, phrase in CUT_SECTIONS:
        assert start not in text and phrase not in text, start
    for worker_only in ("@beacon[", "A worker usually already holds a beacon slice in its dispatch",
                        "The Primary Worker Clause and your role manual", "stop cleanly**"):
        assert worker_only not in text, worker_only
    guardrails = guardrails_of(text)
    assert [int(n) for n in re.findall(r"(?m)^(\d+)\. \*\*", guardrails)] == list(range(1, 13))
    for number, opening in enumerate(GUARDRAILS, 1):
        assert f"\n{number}. {opening}" in guardrails, (number, opening)
    for kept in ("PAGINATION IS ACTIVE", "## Workflowy is the durable blackboard", "think `sift`", "### The one idea",
                 "### Vocabulary you will meet", "## Workflowy tool file paths", "## How Dan addresses agents",
                 "## Context regime", "Measure, never estimate", "Targets, not walls", "200K tokens",
                 "Handoff module [ap:Q7LJJB] §0"):
        assert kept in text, kept
    assert text.count("config/record_kinds.toml") == 1 and "config/record_kinds.toml" in guardrails
    assert [n for n in r["overrides"] if n.startswith("omit-")] == [n for n, _ in sp.CONDUCTOR_OMIT_SECTIONS]
    assert r["warnings"] == [] and r["drifted"] == []


def test_c2_worker_prompts_keep_every_worker_section():
    """The cut is the Conductor's alone: a dispatched cast worker still reads all seven sections, word for word, and
    the one record_kind rule now lives in Guardrail 4 (the point.capture row points there)."""
    r = sp.compose_cast_worker_prompt("opus55", strict=True)
    text = r["text"]
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    for start, _end, phrase in CUT_SECTIONS:
        assert start in text, start                    # all seven headings
        assert phrase in source, phrase                # and the oracle's phrases are the doctrine's own words
    assert r["overrides"] == [n for n, _, _ in sp.CAST_OVERRIDES] and "omit-" not in str(r["overrides"])
    assert text.count("config/record_kinds.toml") == 1 and "Guardrail 4" in text
    assert "config/record_kinds.toml" in guardrails_of(text)
    assert sp.compose_quick_worker_prompt("quick-opus55-high", strict=True)["overrides"] == [
        n for n, _, _ in sp.QUICK_OVERRIDES]


@pytest.mark.parametrize("backend", ["claude", "agy"])
@pytest.mark.parametrize("mutation", ["missing", "repeated"])
@pytest.mark.parametrize("start,end,phrase", CUT_SECTIONS, ids=[s[3:20] for s, _e, _p in CUT_SECTIONS])
def test_c2_a_missing_or_repeated_omit_heading_keeps_its_section_and_warns_loudly(tmp_path, backend, mutation, start,
                                                                              end, phrase):
    """The cut drifts exactly like an override: a renamed or duplicated heading leaves its section in the prompt with
    one loud DOCTRINE DRIFT warning (a launch is never refused; strict mode is) and every other section still goes."""
    compose = getattr(sp, CONDUCTORS[backend][0])
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    level = "#" * (len(start) - len(start.lstrip("#")))            # reworded at its own level: boundaries hold
    repeat = start + "\n\nA repeated section.\n\n"
    drifted = (source.replace(start + "\n", level + " A reworded heading\n", 1) if mutation == "missing"
               else source.replace("\n" + end + "\n", "\n" + repeat + end + "\n", 1) if end     # beside its original
               else source + "\n" + repeat)
    path = tmp_path / "AGENTS.md"
    path.write_text(drifted, encoding="utf-8")
    name = next(n for n, h in sp.CONDUCTOR_OMIT_SECTIONS if h == start)
    r = compose(source=path)
    assert r["drifted"] == [name] and len(r["drift"]) == 1
    warning = r["drift"][0]
    assert "DOCTRINE DRIFT" in warning and repr(name) in warning and "seat_prompt.py" in warning
    assert f"(found {0 if mutation == 'missing' else 2})" in warning
    assert [n for n in r["overrides"] if n.startswith("omit-")] == [n for n, _ in sp.CONDUCTOR_OMIT_SECTIONS if n != name]
    if mutation == "missing":
        assert phrase in r["text"]                                   # its section stayed, uncut
    else:
        assert r["text"].count(start) == 2
    with pytest.raises(ValueError, match="DOCTRINE DRIFT"):
        compose(source=path, strict=True)


def test_c2_strip_markdown_sections_follows_headings_levels_fences_and_seams(tmp_path):
    path = tmp_path / "doctrine.md"
    text = ("# Top\n\nbefore\n\n\n## Gone\n\nstay-a\n\n### Sub gone\n\n```python\n# not a heading\n```\n\n"
            "## Kept\n\nbody\n\n### Also gone\n\nx\n")
    headings = (("omit-gone", "## Gone"), ("omit-sub", "### Also gone"))
    out, applied, skipped, drift = sp.strip_markdown_sections(text, headings, what="worker", path=path, prefix="c:")
    # a level-2 heading takes its level-3 subsection and the fence with it; the seam keeps one blank line
    assert (out, applied, skipped, drift) == ("# Top\n\nbefore\n\n## Kept\n\nbody\n\n", ["c:omit-gone", "c:omit-sub"], [], [])
    # a heading that is repeated, absent, or only inside a code fence is drift: nothing is removed
    fenced = "## Gone\n\nx\n\n## Gone\n\ny\n\n```python\n# not a heading\n```\n"
    out, applied, skipped, drift = sp.strip_markdown_sections(
        fenced, (("omit-gone", "## Gone"), ("omit-none", "## Never"), ("fenced", "# not a heading")), what="worker", path=path)
    assert applied == [] and skipped == ["omit-gone", "omit-none", "fenced"] and out == fenced
    assert [w.split("found ")[1].split(")")[0] for w in drift] == ["2", "0", "0"]
    assert all("DOCTRINE DRIFT" in w for w in drift)
