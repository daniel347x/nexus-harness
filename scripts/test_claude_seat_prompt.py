"""The Claude seat prompt composer (claude_headless/seat_prompt.py), offline: the quick worker and cast worker prompts are
the real doctrine with only the declared OpenCode-only passages replaced, end in the native seat runtime and the context
binding, never carry a seat's own id, and warn loudly on doctrine drift (never refuse; strict mode refuses).

A Conductor (Unit 2 C2) reads the one agents/AGENTS.md with its worker-only spans removed and its wait/context passages
deferred to the runtime: never a second copy of the doctrine, at most 26,000 UTF-8 bytes. Since Unit 6 (C2b) the doctrine
itself marks those spans (``<!-- worker-only:start … -->`` … ``<!-- worker-only:end -->`` lines): the code holds no list
of headings, so a heading edit inside a span is free, and a malformed marker set is loud without costing a guardrail."""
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
    start = text.index("<!-- worker-only:start")                                   # the doctrine opens with its top notice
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
                              + span_names(sp.CAST_SOURCE.read_text(encoding="utf-8"))   # the cut, then the one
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
    # A repeat goes inside a kept section (before *Workflowy tool file paths*): a passage inside a worker-only span is
    # stripped and never reaches a Conductor.
    repeated = (source + "\n" + anchor + "\n" if where == "conductor"
                else source.replace("## Workflowy tool file paths", anchor + "\n\n## Workflowy tool file paths", 1))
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
        "## Workflowy tool file paths", "Dispatch it with the `subagent` tool.\n\n## Workflowy tool file paths", 1),
        encoding="utf-8")
    r = sp.compose_conductor_prompt(source=path)
    assert len(r["warnings"]) == 1 and "OpenCode subagent tool" in r["warnings"][0]
    with pytest.raises(ValueError, match="Residual OpenCode-only text"):
        sp.compose_conductor_prompt(source=path, strict=True)


# ------------------------------------ C2/C2b · the Conductor's cut of agents/AGENTS.md (Unit 2, Unit 6)

CUT_SECTIONS = (
    # (the heading a Conductor loses, the heading that follows it, a phrase of its body): the seven worker-only sections.
    # The doctrine itself marks them (Unit 6): the stripper reads no heading, so this table is what the markers must
    # amount to, an oracle that never calls seat_prompt.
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
KEPT_HEADINGS = (   # every heading outside the worker-only spans: all of them reach a Conductor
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
CONDUCTORS = {   # each Conductor's composer, the override that survives the cut, and its runtime: by attribute name
    "claude": ("compose_conductor_prompt", "CONDUCTOR_CAST_OVERRIDES", "NATIVE_CONDUCTOR_RUNTIME"),
    "agy": ("compose_agy_conductor_prompt", "AGY_CONDUCTOR_CAST_OVERRIDES", "AGY_CONDUCTOR_RUNTIME"),
}
START = "<!-- worker-only:start (omitted from Conductor prompts) -->"
END = "<!-- worker-only:end -->"
NOTICE = '<!-- Worker-only spans: the text between a "worker-only:start" comment'    # how the doctrine's top notice opens
MARKER_FAULT = "DOCTRINE DRIFT (worker-only markers)"
OVERRIDE_DRIFT = "DOCTRINE DRIFT (OpenCode wording override)"
SPANS = re.compile(r"(?ms)^" + re.escape(START) + r"\n.*?^" + re.escape(END) + r"\n")   # start line through end line


def cut(source: str) -> str:
    """The doctrine a Conductor reads: every marked span gone, from its start marker line through its end marker line."""
    return SPANS.sub("", source)


def spans_of(source: str) -> list[str]:
    """What each marked span holds, between its marker lines, in order."""
    out = []
    while START + "\n" in source:
        _before, _, source = source.partition(START + "\n")
        inside, _, source = source.partition(END + "\n")
        out.append(inside)
    return out


def span_names(source: str) -> list[str]:
    """A Conductor's record names each span it removed, in order."""
    return [f"worker-only-span-{n}" for n in range(1, source.count(START + "\n") + 1)]


def _nth(source: str, line: str, n: int) -> int:
    """Where the n-th (1-based) line ``line`` of ``source`` begins."""
    at = -1
    for _ in range(n):
        at = source.index(line + "\n", at + 1)
    return at


def without_nth(source: str, line: str, n: int) -> str:
    """The source without its n-th (1-based) line ``line``."""
    at = _nth(source, line, n)
    return source[:at] + source[at + len(line) + 1:]


def before_nth(source: str, line: str, n: int, extra: str) -> str:
    """The source with ``extra`` inserted just before its n-th (1-based) line ``line``."""
    at = _nth(source, line, n)
    return source[:at] + extra + source[at:]


def without_lines(source: str, line: str) -> str:
    return "".join(other for other in source.splitlines(keepends=True) if other != line + "\n")


def guardrails_of(text: str) -> str:
    return text[text.index("### Guardrails (each has cost a real run)"):text.index("## Workflowy tool file paths")]


def doctrine_of(composed: dict, cast_overrides) -> str:
    """The Conductor's doctrine: the part of its prompt just before the runtime, the one surviving cast override undone."""
    return undo(composed["text"].split(sp.SEPARATOR)[-2], cast_overrides)


def conductor(backend: str):
    return (getattr(sp, name) for name in CONDUCTORS[backend])


def test_c2b_the_doctrine_marks_the_seven_sections_in_five_spans_and_its_notice_in_a_sixth():
    """Unit 6: agents/AGENTS.md owns its own worker-only boundary. Its top notice (written for editors, so itself
    worker-only: a Conductor never pays for it) is the first thing in the file. Each other span opens right before one of
    the seven worker-only headings; the seven, and no kept heading, lie inside a span; every guardrail lies outside; and
    the cut neither adds nor removes a blank line."""
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    assert source.startswith(START + "\n" + NOTICE)
    contents = spans_of(source)
    assert len(contents) == 6
    notice = contents[0].rstrip("\n")
    assert notice.startswith(NOTICE) and notice.endswith("-->") and "\n" not in notice     # one line, one comment
    for said in ("Claude Code and Antigravity (Neon) Conductor prompts", "unmarked text reaches Conductors",
                 "bash scripts/run_tests.sh scripts/test_claude_doctrine_drift.py"):
        assert said in notice, said
    worker_headings = [start for start, _end, _phrase in CUT_SECTIONS]
    assert [content.split("\n", 1)[0] for content in contents[1:]] == [
        worker_headings[i] for i in (0, 1, 2, 4, 5)]            # five spans: the call table and the Slice Catalog share one
    for heading in worker_headings:
        assert any(line == heading for content in contents[1:] for line in content.split("\n")), heading
    kept = cut(source)
    for heading in worker_headings:
        assert heading not in kept, heading                        # all seven gone
    for heading in KEPT_HEADINGS:
        assert kept.count(heading + "\n") == 1 and all(heading not in content for content in contents), heading
    for opening in GUARDRAILS:
        assert opening in kept, opening
    assert kept.count("\n\n\n") == source.count("\n\n\n")        # the cut adds no blank line at any seam
    assert kept.startswith("# Global Agent Instructions") and kept.endswith("\n\n")   # …and removes none before the last span


@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2b_conductor_doctrine_is_the_one_source_minus_its_marked_spans(backend):
    """No second copy of the doctrine and no list of headings in the code: undo the one override that survives the cut
    and the Conductor's doctrine is agents/AGENTS.md with exactly its marked spans gone and not one byte otherwise
    changed; nothing editor-facing (a marker, the notice) reaches the Conductor; the source is still recorded and
    hashed as itself."""
    compose, cast_overrides, _runtime = conductor(backend)
    r = compose(strict=True)
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    assert doctrine_of(r, cast_overrides) == cut(source).strip()
    assert "worker-only" not in r["text"]
    assert r["overrides"] == (["conductor:" + n for n, _, _ in sp.CONDUCTOR_OVERRIDES] + span_names(source)
                              + [n for n, _, _ in cast_overrides])
    assert [s["path"] for s in r["sources"]] == [str(sp.AGENT_DIR / "conductor.md"), str(sp.CAST_SOURCE)]
    assert r["sources"][1]["sha256"] == hashlib.sha256(sp.CAST_SOURCE.read_bytes()).hexdigest()
    assert not (sp.REPO / "agents" / "AGENTS_CONDUCTOR.md").exists()


@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2_conductor_prompts_lose_the_worker_only_doctrine_and_stay_under_26000_bytes(backend):
    """43,017 B (Antigravity) and 41,275 B (Claude Code) before the cut: at most 26,000 UTF-8 bytes after it, with
    every guardrail, pagination and the Conductor-critical passages still there. At Unit 6 the marker cut composes to
    25,747 B (Claude Code) and 25,762 B (Antigravity): the heading cut it replaced, byte for byte."""
    compose, _cast_overrides, _runtime = conductor(backend)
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
    assert [n for n in r["overrides"] if n.startswith("worker-only-span-")] == span_names(
        sp.CAST_SOURCE.read_text(encoding="utf-8"))
    assert r["warnings"] == [] and r["drifted"] == []


def test_c2_worker_prompts_keep_every_worker_section_and_the_markers_that_mark_them():
    """The cut is the Conductor's alone: a dispatched cast worker still reads all seven sections, word for word, and the
    marker lines themselves (the doctrine as written; OpenCode reads the same file as ``~/AGENTS.md``), and no
    worker-only name is among its applied overrides. The one record_kind rule lives in Guardrail 4 (the point.capture
    row points there)."""
    r = sp.compose_cast_worker_prompt("opus55", strict=True)
    text = r["text"]
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    start = text.index(START)                                     # the doctrine opens with the top notice's span
    end = text.index(sp.SEPARATOR + sp.NATIVE_CAST_RUNTIME.strip())
    doctrine = undo(text[start:end], sp.CAST_OVERRIDES)
    assert doctrine == source.strip()                             # byte for byte the source, markers and all
    assert text.count(START) == 6 and text.count(END) == 6 and NOTICE in text
    for content in spans_of(source):
        assert content.strip() in doctrine, content[:60]          # every span's prose, verbatim
    for start_line, _end, phrase in CUT_SECTIONS:
        assert start_line in text, start_line                     # all seven headings
        assert phrase in source, phrase                           # and the oracle's phrases are the doctrine's own words
    assert r["overrides"] == [n for n, _, _ in sp.CAST_OVERRIDES] and r["warnings"] == []
    assert not any(n.startswith("worker-only") for n in r["overrides"])
    assert text.count("config/record_kinds.toml") == 1 and "Guardrail 4" in text
    assert "config/record_kinds.toml" in guardrails_of(text)
    assert sp.compose_quick_worker_prompt("quick-opus55-high", strict=True)["overrides"] == [
        n for n, _, _ in sp.QUICK_OVERRIDES]


def _level(heading: str) -> str:
    return "#" * (len(heading) - len(heading.lstrip("#")))


GUARDRAILS_HEADING = "### Guardrails (each has cost a real run)\n"
IN_SPAN_EDITS = {   # a worker-only heading line -> what replaces it, all of it inside its span
    "renamed": lambda h: _level(h) + " A reworded heading\n",
    "split around": lambda h: (_level(h) + " Split off above\n\nSplit prose.\n\n" + h + "\n\nSplit tail.\n\n"
                               + _level(h) + " Split off below\n\nMore split prose.\n"),
    "demoted two levels": lambda h: _level(h) + "##" + h.lstrip("#") + "\n",
    "promoted to level one": lambda h: "#" + h.lstrip("#") + "\n",
}
KEPT_EDITS = {       # the doctrine with a kept passage edited outside every span
    "kept heading renamed": lambda s: s.replace(GUARDRAILS_HEADING, "### Guardrails\n", 1),
    "kept heading demoted": lambda s: s.replace(GUARDRAILS_HEADING, "##### Guardrails (each has cost a real run)\n", 1),
    "kept heading promoted": lambda s: s.replace(GUARDRAILS_HEADING, "# Guardrails (each has cost a real run)\n", 1),
    "new kept section": lambda s: s.replace(
        "## Workflowy tool file paths\n",
        "## Worker scratch hygiene\n\nWipe scratch before you report.\n\n## Workflowy tool file paths\n", 1),
    "kept section reordered across levels": lambda s: _reorder_guardrails(s),
}
LOST_END = {   # which end marker is deleted -> the one fault it must raise (the next start marker nests into the open span)
    1: "worker-only:nested-start", 2: "worker-only:nested-start", 3: "worker-only:nested-start",
    4: "worker-only:nested-start", 5: "worker-only:nested-start", 6: "worker-only:start-without-end",
}


def _reorder_guardrails(source: str) -> str:
    """The guardrails block moved out from between two worker-only spans to before *How Dan addresses agents*."""
    a, b = source.index(GUARDRAILS_HEADING), source.index(START + "\n### How a worker finishes")
    rest = source[:a] + source[b:]
    at = rest.index("## How Dan addresses agents\n")
    return rest[:at] + source[a:b] + rest[at:]


def twelve_guardrails_numbered_in_order(doctrine: str) -> None:
    """All twelve guardrails, each with its own number, are in a Conductor's doctrine (its one override undone)."""
    for number, opening in enumerate(GUARDRAILS, 1):
        assert f"\n{number}. {opening}" in doctrine, (number, opening)
    assert doctrine.count("config/record_kinds.toml") == 1 and "`record_kind` go through parameters" in doctrine


def no_kept_line_was_lost(edited: str, doctrine: str) -> None:
    assert all(line in doctrine for line in cut(edited).splitlines() if line.strip())


@pytest.mark.parametrize("backend", ["claude", "agy"])
@pytest.mark.parametrize("edit", sorted(IN_SPAN_EDITS))
@pytest.mark.parametrize("start,_end,_phrase", CUT_SECTIONS, ids=[s[3:20] for s, _e, _p in CUT_SECTIONS])
def test_c2b_a_heading_edit_inside_a_span_cannot_change_a_conductor_prompt(tmp_path, backend, edit, start, _end, _phrase):
    """Unit 6: the stripper reads markers, not headings. A worker-only heading renamed, split around, demoted or promoted
    inside its span is no drift at all, and the Conductor prompt comes out byte for byte as it was: the section, and
    whatever was split off beside it, still goes. Under the heading list the same edits were a rename drift and a silent
    split leak."""
    compose, _cast_overrides, _runtime = conductor(backend)
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    edited = source.replace(start + "\n", IN_SPAN_EDITS[edit](start), 1)
    assert edited != source
    path = tmp_path / "AGENTS.md"
    path.write_text(edited, encoding="utf-8")
    r = compose(source=path, strict=True)                         # strict: one drift line or warning fails here
    assert r["text"] == compose(strict=True)["text"]              # the same prompt as from the unedited doctrine
    assert r["warnings"] == [] and r["drifted"] == []
    assert [n for n in r["overrides"] if n.startswith("worker-only-span-")] == span_names(source)
    for heading, _end, phrase in CUT_SECTIONS:
        assert heading not in r["text"] and phrase not in r["text"], heading
    for leaked in ("A reworded heading", "Split off above", "Split off below", "Split prose.", "Split tail.",
                   "More split prose."):
        assert leaked not in r["text"], leaked


@pytest.mark.parametrize("backend", ["claude", "agy"])
@pytest.mark.parametrize("edit", sorted(KEPT_EDITS))
def test_c2b_a_heading_edit_outside_the_spans_never_costs_a_guardrail(tmp_path, backend, edit):
    """Unmarked text always reaches a Conductor, whatever its heading says: a kept heading renamed, demoted or promoted,
    a new kept section, a kept section moved across heading levels. Under the heading list a demoted or cross-level
    reordered Guardrails heading fell into a stripped section and wiped all twelve from every Conductor, with no drift
    at all."""
    compose, cast_overrides, runtime = conductor(backend)
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    edited = KEPT_EDITS[edit](source)
    assert edited != source
    path = tmp_path / "AGENTS.md"
    path.write_text(edited, encoding="utf-8")
    r = compose(source=path, strict=True)
    assert r["warnings"] == [] and r["drifted"] == []
    assert runtime.strip() in r["text"]
    doctrine = doctrine_of(r, cast_overrides)
    assert doctrine == cut(edited).strip()
    twelve_guardrails_numbered_in_order(doctrine)
    if edit == "new kept section":
        assert "Wipe scratch before you report." in doctrine      # unmarked text reaches the Conductor
    for heading, _end, phrase in CUT_SECTIONS:
        assert heading not in doctrine and phrase not in doctrine, heading


@pytest.mark.parametrize("backend", ["claude", "agy"])
@pytest.mark.parametrize("lost, fault", sorted(LOST_END.items()), ids=[f"end marker {n}" for n in sorted(LOST_END)])
def test_c2b_an_unclosed_span_is_loud_and_keeps_everything_from_it_on(tmp_path, backend, lost, fault):
    """Unit 6: a missing end marker (the likeliest accident) never costs the rest of the doctrine. The unclosed span keeps
    its own text and the kept text that follows it, the span whose start marker nests into it is the only one removed
    from there, and every guardrail reaches the Conductor; one marker fault names the line. A launch is never refused;
    strict mode is."""
    compose, cast_overrides, runtime = conductor(backend)
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    path = tmp_path / "AGENTS.md"
    path.write_text(without_nth(source, END, lost), encoding="utf-8")
    r = compose(source=path)
    assert r["drifted"] == [fault] and len(r["drift"]) == 1 and r["drift"][0] in r["warnings"]
    assert r["drift"][0].startswith(f"{MARKER_FAULT}: {fault!r} in {path}: line ")
    assert "OpenCode" not in r["drift"][0] and "override" not in r["drift"][0]
    assert sp.drift_label(r) == fault
    assert [n for n in r["overrides"] if n.startswith("worker-only-span-")] == [
        f"worker-only-span-{n}" for n in range(1, 6)]
    assert runtime.strip() in r["text"] and START not in r["text"] and END not in r["text"]
    doctrine = doctrine_of(r, cast_overrides)
    contents = spans_of(source)
    unclosed = lost - 1                                          # the n-th end marker closes the n-th span
    assert contents[unclosed].strip() in doctrine                # the unclosed span's own text stayed
    for number, content in enumerate(contents):
        if number != unclosed:
            assert content.strip() not in doctrine, number       # every span that is still closed went
    no_kept_line_was_lost(source, doctrine)
    twelve_guardrails_numbered_in_order(doctrine)
    with pytest.raises(ValueError, match=r"DOCTRINE DRIFT \(worker-only markers\)"):
        compose(source=path, strict=True)


@pytest.mark.parametrize("backend", ["claude", "agy"])
@pytest.mark.parametrize("nested", range(1, 7))
def test_c2b_a_nested_start_is_loud_and_only_the_inner_span_goes(tmp_path, backend, nested):
    """Spans never nest. A second start marker inside an open span is a loud fault that costs only the text certainly
    inside the inner span: the outer span counts as unclosed and keeps its text, the inner one goes, and every other
    span and every guardrail is untouched (a launch is never refused; strict mode is)."""
    compose, cast_overrides, runtime = conductor(backend)
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    edited = before_nth(source, END, nested, START + "\n\nNested prose.\n\n")
    path = tmp_path / "AGENTS.md"
    path.write_text(edited, encoding="utf-8")
    r = compose(source=path)
    assert r["drifted"] == ["worker-only:nested-start"] and len(r["drift"]) == 1
    assert r["drift"][0].startswith(f"{MARKER_FAULT}: 'worker-only:nested-start' in {path}: line ")
    assert sp.drift_label(r) == "worker-only:nested-start"
    assert [n for n in r["overrides"] if n.startswith("worker-only-span-")] == span_names(
        source)                                                     # six end markers close six spans, the inner one
    assert runtime.strip() in r["text"] and START not in r["text"] and END not in r["text"]
    doctrine = doctrine_of(r, cast_overrides)
    assert spans_of(source)[nested - 1].strip() in doctrine        # the outer span's own text stayed
    assert "Nested prose." not in doctrine                         # the inner span, and only it, went
    no_kept_line_was_lost(source, doctrine)
    twelve_guardrails_numbered_in_order(doctrine)
    with pytest.raises(ValueError, match=r"DOCTRINE DRIFT \(worker-only markers\)"):
        compose(source=path, strict=True)


@pytest.mark.parametrize("backend", ["claude", "agy"])
@pytest.mark.parametrize("lost", range(1, 7))
def test_c2b_a_stray_end_marker_is_loud_and_loses_only_its_own_line(tmp_path, backend, lost):
    """A missing start marker leaves its section in the Conductor prompt (default-keep: a leaked worker passage is the
    cheap failure) and the orphaned end marker is a loud fault; only that marker line goes."""
    compose, cast_overrides, runtime = conductor(backend)
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    edited = without_nth(source, START, lost)
    path = tmp_path / "AGENTS.md"
    path.write_text(edited, encoding="utf-8")
    r = compose(source=path)
    assert r["drifted"] == ["worker-only:end-without-start"] and len(r["drift"]) == 1
    assert r["drift"][0].startswith(f"{MARKER_FAULT}: 'worker-only:end-without-start' in {path}: line ")
    assert sp.drift_label(r) == "worker-only:end-without-start"
    assert [n for n in r["overrides"] if n.startswith("worker-only-span-")] == [
        f"worker-only-span-{n}" for n in range(1, 6)]
    assert runtime.strip() in r["text"] and START not in r["text"] and END not in r["text"]
    doctrine = doctrine_of(r, cast_overrides)
    assert spans_of(source)[lost - 1].strip() in doctrine        # its section stayed (the n-th start opens the n-th span)
    no_kept_line_was_lost(source, doctrine)
    with pytest.raises(ValueError, match=r"DOCTRINE DRIFT \(worker-only markers\)"):
        compose(source=path, strict=True)


@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2b_a_doctrine_with_no_marker_at_all_is_loud(tmp_path, backend):
    """Every marker wiped (a bad merge, a rewrite from memory) would quietly put the whole doctrine back into every
    Conductor prompt. That is a fault too, so it is named, and the prompt is visibly over the byte ceiling."""
    compose, cast_overrides, runtime = conductor(backend)
    edited = without_lines(without_lines(sp.CAST_SOURCE.read_text(encoding="utf-8"), START), END)
    path = tmp_path / "AGENTS.md"
    path.write_text(edited, encoding="utf-8")
    r = compose(source=path)
    assert r["drifted"] == ["worker-only:no-spans"] and len(r["drift"]) == 1 and r["drift"][0] in r["warnings"]
    assert r["drift"][0].startswith(f"{MARKER_FAULT}: 'worker-only:no-spans' in {path}: no worker-only span is marked")
    assert sp.drift_label(r) == "worker-only:no-spans"
    assert doctrine_of(r, cast_overrides) == edited.strip()
    assert r["bytes"] > 26_000 and [n for n in r["overrides"] if n.startswith("worker-only-")] == []
    with pytest.raises(ValueError, match=r"DOCTRINE DRIFT \(worker-only markers\)"):
        compose(source=path, strict=True)


@pytest.mark.parametrize("backend", ["claude", "agy"])
def test_c2b_a_marker_not_on_a_line_of_its_own_is_loud_and_is_no_marker(tmp_path, backend):
    """A marker written mid-line is prose, not a boundary: it must not half-strip. The line stays as written, nothing is
    stripped there, and it is a loud fault, so nobody believes a section is marked when it is not."""
    compose, cast_overrides, runtime = conductor(backend)
    inline = "Wrap a section like " + START + " … " + END + " and it goes."
    edited = sp.CAST_SOURCE.read_text(encoding="utf-8").replace(
        "## Workflowy tool file paths\n", inline + "\n\n## Workflowy tool file paths\n", 1)
    path = tmp_path / "AGENTS.md"
    path.write_text(edited, encoding="utf-8")
    r = compose(source=path)
    assert r["drifted"] == ["worker-only:inline-marker"] and len(r["drift"]) == 1
    assert r["drift"][0].startswith(f"{MARKER_FAULT}: 'worker-only:inline-marker' in {path}: line ")
    assert inline in r["text"]
    assert doctrine_of(r, cast_overrides) == cut(edited).strip()
    assert [n for n in r["overrides"] if n.startswith("worker-only-span-")] == span_names(edited)
    with pytest.raises(ValueError, match=r"DOCTRINE DRIFT \(worker-only markers\)"):
        compose(source=path, strict=True)


def test_c2b_strip_worker_only_spans_follows_marker_lines_and_nothing_else(tmp_path):
    path = tmp_path / "doctrine.md"
    text = ("# Top\n\n<!-- worker-only:start (a note) -->\n## Gone\n\nstay-a\n\n### Sub gone\n\n```python\n"
            "# not a heading\n```\n\n<!-- worker-only:end -->\n## Kept\n\nbody\n\n  <!-- worker-only:start -->\t\n"
            "### Also gone\n\nx\n\n<!-- worker-only:end (a note too) -->\n## Kept again\n")
    names = ["worker-only-span-1", "worker-only-span-2"]
    # a span runs from its start marker line through its end marker line, whatever it holds; the note is optional on
    # either marker; whitespace around a marker is allowed; nothing else changes
    assert sp.strip_worker_only_spans(text, path=path) == ("# Top\n\n## Kept\n\nbody\n\n## Kept again\n", names, [], [])
    assert sp.strip_worker_only_spans(text.replace("\n", "\r\n"), path=path) == (   # CRLF line endings survive
        "# Top\r\n\r\n## Kept\r\n\r\nbody\r\n\r\n## Kept again\r\n", names, [], [])
    # a text that marks nothing is kept whole and says so
    out, removed, faults, drift = sp.strip_worker_only_spans("# Top\n\nbody\n", path=path)
    assert (out, removed, faults) == ("# Top\n\nbody\n", [], ["worker-only:no-spans"])
    assert drift == [f"{MARKER_FAULT}: 'worker-only:no-spans' in {path}: no worker-only span is marked, so this prompt "
                     "carries the whole doctrine, worker-only sections included. Restore the markers. Verify with: bash "
                     "scripts/run_tests.sh scripts/test_claude_doctrine_drift.py."]


def test_c2b_a_worker_doctrine_is_never_trimmed(tmp_path):
    """``adapt`` strips only when a Conductor asks: the same marked doctrine, read for a worker, keeps every span and
    raises no marker fault."""
    path = tmp_path / "AGENTS.md"
    path.write_text(sp.CAST_SOURCE.read_text(encoding="utf-8"), encoding="utf-8")
    text, applied, _sha, skipped, drift = sp.adapt(path, sp.CAST_OVERRIDES, what="worker")
    assert undo(text, sp.CAST_OVERRIDES) == sp.CAST_SOURCE.read_text(encoding="utf-8")
    assert applied == [n for n, _, _ in sp.CAST_OVERRIDES] and skipped == drift == []
    text, applied, _sha, skipped, drift = sp.adapt(path, sp.CONDUCTOR_CAST_OVERRIDES, what="worker",
                                                   strip_worker_only=True)
    assert START not in text and END not in text and len([n for n in applied if n.startswith("worker-only-")]) == 6
    assert skipped == drift == []


def test_c2b_drift_warning_tells_a_marker_fault_from_an_override_drift():
    """A drifted override and a malformed marker set are different accidents with different repairs: the first in this
    file's anchor, the second in the doctrine's markers. The two lines never read alike."""
    override = sp.drift_warning("Antigravity worker", "native-context", sp.CAST_SOURCE, 0)
    assert override.startswith(OVERRIDE_DRIFT + ": the Antigravity worker override 'native-context' was skipped")
    assert "(found 0)" in override and "OpenCode wording" in override and "seat_prompt.py" in override
    assert "worker-only" not in override
    fault = sp.drift_warning("", "worker-only:start-without-end", sp.CAST_SOURCE,
                             problem="line 52 opens a span that nothing closes.")
    assert fault.startswith(MARKER_FAULT + f": 'worker-only:start-without-end' in {sp.CAST_SOURCE}: line 52 opens a "
                                             "span that nothing closes. Verify with: bash scripts/run_tests.sh "
                                             "scripts/test_claude_doctrine_drift.py.")
    for word in ("override", "OpenCode", "skipped", "anchor", "seat_prompt.py"):
        assert word not in fault, word
