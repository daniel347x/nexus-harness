"""Upfront immutable C23 planted-violation static/AST guards for Tail Packet 2 (AT-AP14 · G01..G10).

LOCKED contract: [ap:TYHEJP] rev 5 (§0, §5 AT-AP14, §6.4 Deletion Test, §8 Tier 2 & Tier 4).
Exposes importable `violations(root, guard)` and per-guard `check_g01(root)`..`check_g10(root)`,
and proves BOTH:
1. Synthetic `tmp_path` planted-violation detection for EVERY guard `G01..G10` (clean tree -> 0
   violations; planted violation -> >= 1 violation) PLUS explicit Tier 2 exemption proof for
   `replay_box/kit.py` (`MAIN_AT_CUT = bc8638d9` frozen historical git-blob reader).
   All synthetic tests MUST PASS 100% even at `erd/ap-base`.
2. Real-repository check `violations(REPO, guard) == []` for EVERY guard `G01..G10`
   (fails RED at `erd/ap-base`; passes `0` violations once Tail Packet 2 lands).
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import tomllib

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent

PRUNE_DIRS = frozenset({".git", "node_modules", "__pycache__", ".pytest_cache", ".venv", ".venv-wsl", "venv"})
EXEMPT_HISTORICAL_REPLAY = frozenset({"replay_box/kit.py"})


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def _parse_py(path: Path) -> ast.AST | None:
    if not path.is_file():
        return None
    try:
        return ast.parse(_read(path), filename=str(path))
    except SyntaxError:
        return None


def _iter_prod_py(root: Path) -> list[Path]:
    out: list[Path] = []
    if not root.is_dir():
        return out
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in PRUNE_DIRS and not d.startswith(".venv")]
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            p = Path(folder) / name
            rel = p.relative_to(root).as_posix()
            if (
                name.startswith("test_")
                or name.endswith("_test.py")
                or "/tests/" in "/" + rel
                or "/fixtures/" in "/" + rel
            ):
                continue
            out.append(p)
    return out


# ---------------------------------------------------------------------------
# G01: Forbidden deleted / twin files (§6.4 items 1 & 2)
# ---------------------------------------------------------------------------

def check_g01(root: Path) -> list[str]:
    found: list[str] = []
    for rel in (
        "config/models.toml",
        "config/native-quick-workers.json",
        "agents/AGENTS.md",
        "scripts/build_manager_gpt_agent.py",
        "scripts/build_manager_quick_agent.py",
    ):
        if (root / rel).exists():
            found.append(f"{rel} must not exist")
    for rel_dir in ("agents/agent", "agents/manager-gpt"):
        d = root / rel_dir
        if d.exists():
            md_count = len(list(d.glob("*.md"))) if d.is_dir() else 0
            found.append(f"{rel_dir} must be deleted ({md_count} .md files)")
    return found


# ---------------------------------------------------------------------------
# G02: No surviving H21 interim keys/branches or raw interim copy in claude_manager_interim.sh
# ---------------------------------------------------------------------------

def check_g02(root: Path) -> list[str]:
    found: list[str] = []
    agents_toml = root / "config" / "agents.toml"
    if agents_toml.is_file():
        raw = _read(agents_toml)
        try:
            data = tomllib.loads(raw)
        except Exception:
            data = {}
        bt = data.get("body_templates") if isinstance(data, dict) else {}
        if isinstance(bt, dict):
            for tname, cfg in bt.items():
                if not isinstance(cfg, dict):
                    continue
                if "bridge_anchor" in cfg:
                    found.append(f"config/agents.toml [body_templates.{tname}] retains H21 interim bridge_anchor")
                if "external_doctrine_path" in cfg:
                    found.append(f"config/agents.toml [body_templates.{tname}] retains H21 interim external_doctrine_path")
                if tname in ("conductor", "manager", "manager_gpt", "manager_quick"):
                    if "path" in cfg and "prompt_profile" not in cfg:
                        found.append(f"config/agents.toml [body_templates.{tname}] retains raw path instead of prompt_profile")

    ac_py = root / "scripts" / "agent_catalog.py"
    if ac_py.is_file():
        for lineno, line in enumerate(_read(ac_py).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            for key in ("bridge_anchor", "external_doctrine_path"):
                if key in line:
                    found.append(f"scripts/agent_catalog.py:{lineno} retains H21 interim key {key!r}")

    interim_sh = root / "scripts" / "claude_manager_interim.sh"
    if interim_sh.is_file():
        txt = _read(interim_sh)
        code_lines = [l for l in txt.splitlines() if not l.strip().startswith("#")]
        code = "\n".join(code_lines)
        if "prompt_composer" not in code:
            found.append("scripts/claude_manager_interim.sh must route manager prompt via prompt_composer")
        if re.search(r"\b(?:cat|cp|awk)\b[^\n]*agents/(?:prompts|agent)/manager\.md", code):
            found.append("scripts/claude_manager_interim.sh copies manager.md directly bypassing prompt_composer")
    return found


# ---------------------------------------------------------------------------
# G03: Zero legacy/leaked HTML slot comments in prompts or rendered OpenCode agents
# ---------------------------------------------------------------------------

_LEAKED_MARKER_RE = re.compile(r"<!--\s*(?:@(?:slot|end):|/?opencode-only|worker-only:)", re.IGNORECASE)


def check_g03(root: Path) -> list[str]:
    found: list[str] = []
    for rel in ("agents/prompts/manager.md", "agents/agent/manager.md"):
        p = root / rel
        if p.is_file():
            for lineno, line in enumerate(_read(p).splitlines(), 1):
                if re.search(r"<!--\s*/?opencode-only", line, re.IGNORECASE):
                    found.append(f"{rel}:{lineno} retains legacy opencode-only marker")
    for rel in ("agents/prompts/worker_doctrine.md", "agents/AGENTS.md"):
        p = root / rel
        if p.is_file():
            for lineno, line in enumerate(_read(p).splitlines(), 1):
                if re.search(r"<!--\s*worker-only:(?:start|end)", line, re.IGNORECASE):
                    found.append(f"{rel}:{lineno} retains legacy worker-only:start/end marker")
    # Synthetic or staged rendered OpenCode agent files (when checked in temp fixtures)
    rendered_dir = root / "rendered_agents_check"
    if rendered_dir.is_dir():
        for p in sorted(rendered_dir.glob("*.md")):
            if _LEAKED_MARKER_RE.search(_read(p)):
                found.append(f"rendered_agents_check/{p.name} contains leaked slot/legacy HTML marker")
    return found


# ---------------------------------------------------------------------------
# G04: Frontmatter scrapers & live agents/agent globs (replay_box/kit.py Tier 2 exempt!)
# ---------------------------------------------------------------------------

def _docstring_lines(tree: ast.AST | None) -> set[int]:
    """Line numbers occupied by module/class/function docstrings (never executable code)."""
    lines: set[int] = set()
    if tree is None:
        return lines
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                start = getattr(body[0], "lineno", None)
                end = getattr(body[0], "end_lineno", start)
                if start is not None and end is not None:
                    lines.update(range(start, end + 1))
    return lines


def check_g04(root: Path) -> list[str]:
    found: list[str] = []
    scraper_targets: list[tuple[str, str, str]] = [
        ("scripts/oc_backend.py", r"\bAGENT_DIR\s*=|\bNATIVE_QUICK_WORKERS\s*=|\^\{key\}:\\s\*", "legacy AGENT_DIR/NATIVE_QUICK_WORKERS/frontmatter regex"),
        ("scripts/opencode_server.py", r"\bdef\s+claude_code_only\s*\(|['\"]agents/agent(?:/|['\"])", "legacy claude_code_only regex or agents/agent glob"),
        ("scripts/oc_seat.py", r"\^model:\\s\*|['\"]agents/agent(?:/|['\"])", "legacy frontmatter ^model: regex or agents/agent path"),
        ("scripts/oc_seat_posture.py", r"\^model:\\s\*|['\"]agents/agent(?:/|['\"])", "legacy frontmatter ^model: regex or agents/agent path"),
        ("scripts/oc_preflight.py", r"\^model:\\s\*|AGENT_DIR\s*=.*agents", "legacy frontmatter ^model: regex or AGENT_DIR"),
        ("scripts/oc_provider_check.py", r"['\"]agents/agent(?:/|['\"])", "legacy agents/agent glob"),
        ("scripts/allocator_providers.py", r"\^model:\\s\*", "legacy frontmatter ^model: regex"),
        ("scripts/oc_allocator_compile.py", r"['\"]agents/agent(?:/|['\"])", "legacy agents/agent glob"),
        ("scripts/allocator_status.py", r"AGENTS_DIR\s*=.*agents/agent|\^model:\\s\*", "legacy AGENTS_DIR or ^model: regex"),
        ("transcription-pane/boom_bridge.py", r"\bdef\s+_description_pointer\s*\(|\[NOT FOR USE|['\"]agents/agent(?:/|['\"])", "legacy _description_pointer / [NOT FOR USE / agents/agent glob"),
        ("scripts/claude_headless/seat_prompt.py", r"\b_FRONTMATTER\s*=|\bdef\s+without_frontmatter\s*\(", "legacy _FRONTMATTER / without_frontmatter"),
        ("scripts/claude_headless/manager.py", r"\b_FRONTMATTER\s*=|\bdef\s+_without_frontmatter\s*\(", "legacy _FRONTMATTER / _without_frontmatter"),
        ("scripts/claude_manager_interim.sh", r"\bawk\b.*---.*manager\.md|agents/agent/manager\.md", "legacy awk frontmatter stripper or agents/agent/manager.md"),
    ]
    for rel, pattern, desc in scraper_targets:
        p = root / rel
        if not p.is_file():
            continue
        doc_lines = _docstring_lines(_parse_py(p)) if rel.endswith(".py") else set()
        rx = re.compile(pattern)
        for lineno, line in enumerate(_read(p).splitlines(), 1):
            if lineno in doc_lines or line.strip().startswith("#"):
                continue
            if rx.search(line):
                found.append(f"{rel}:{lineno} retains {desc}")

    # Whole-repo scan for non-exempt production Python referencing live agents/agent/
    # (replay_box/kit.py is EXPLICITLY EXEMPT as Tier 2 frozen MAIN_AT_CUT=bc8638d9 git-blob reader;
    # oc_allocator.py keeps an optional explicit legacy-directory test parameter without defaulting to live agents/agent)
    for p in _iter_prod_py(root):
        rel = p.relative_to(root).as_posix()
        if rel in EXEMPT_HISTORICAL_REPLAY:
            continue
        if rel in {t[0] for t in scraper_targets}:
            continue
        doc_lines = _docstring_lines(_parse_py(p))
        for lineno, line in enumerate(_read(p).splitlines(), 1):
            stripped = line.strip()
            if lineno in doc_lines or stripped.startswith("#"):
                continue
            if re.search(r"""['"]agents/agent['"/]""", line):
                found.append(f"{rel}:{lineno} references retired live path agents/agent/")
    return found


# ---------------------------------------------------------------------------
# G05: English-sentence prompt .replace() anchors, legacy markers & oc_pocock isolation
# ---------------------------------------------------------------------------

def check_g05(root: Path) -> list[str]:
    found: list[str] = []
    checks: list[tuple[str, str, str]] = [
        (
            "scripts/claude_headless/seat_prompt.py",
            r"\b(?:QUICK_OVERRIDES|CAST_OVERRIDES|CONDUCTOR_OVERRIDES|CONDUCTOR_CAST_OVERRIDES|"
            r"AGY_CONDUCTOR_OVERRIDES|AGY_CAST_OVERRIDES|AGY_CONDUCTOR_CAST_OVERRIDES|"
            r"_CONDUCTOR_WAIT_ANCHOR|WORKER_ONLY_MARKER)\s*=|\bdef\s+(?:strip_worker_only_spans|apply_overrides)\s*\(",
            "legacy English override tuple or worker-only stripper",
        ),
        (
            "scripts/claude_headless/manager.py",
            r"\b(?:BODY_OVERRIDES|AGY_MANAGER_OVERRIDES|_AGY_MANAGER_REPLACEMENTS|OPENCODE_ONLY_MARKER)\s*=|"
            r"\bdef\s+_apply_overrides\s*\(",
            "legacy Manager English override tuple or OPENCODE_ONLY_MARKER",
        ),
        (
            "scripts/claude_headless/antigravity.py",
            r"^(?:OVERRIDES|_REPLACEMENTS)\s*=",
            "legacy Antigravity English override tuple",
        ),
    ]
    for rel, pattern, desc in checks:
        p = root / rel
        if not p.is_file():
            continue
        rx = re.compile(pattern)
        for lineno, line in enumerate(_read(p).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            if rx.search(line):
                found.append(f"{rel}:{lineno} retains {desc}")

    # AST check: oc_pocock.py must NOT import seat_prompt
    pocock = root / "scripts" / "oc_pocock.py"
    tree = _parse_py(pocock)
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "seat_prompt" in alias.name:
                        found.append(f"scripts/oc_pocock.py:{node.lineno} imports seat_prompt")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if "seat_prompt" in mod or any(a.name == "seat_prompt" for a in node.names):
                    found.append(f"scripts/oc_pocock.py:{node.lineno} imports from seat_prompt")
    return found


# ---------------------------------------------------------------------------
# G06: Hardcoded Python CLI/host model, effort, agy_context & gpt62 prefix tables
# ---------------------------------------------------------------------------

def check_g06(root: Path) -> list[str]:
    found: list[str] = []

    # usage_db_login.PUBLIC_MODELS & chatgpt_accounts PUBLIC_MODELS
    udl = _parse_py(root / "scripts" / "usage_db_login.py")
    if udl is not None:
        for node in getattr(udl, "body", ()):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id == "PUBLIC_MODELS":
                        found.append(f"scripts/usage_db_login.py:{node.lineno} defines hardcoded PUBLIC_MODELS")

    cga = root / "scripts" / "chatgpt_accounts.py"
    if cga.is_file():
        for lineno, line in enumerate(_read(cga).splitlines(), 1):
            if not line.strip().startswith("#") and re.search(r"\bPUBLIC_MODELS\b", line):
                found.append(f"scripts/chatgpt_accounts.py:{lineno} references hardcoded PUBLIC_MODELS")

    # oc_usage_neon.MODELS
    oun = _parse_py(root / "scripts" / "oc_usage_neon.py")
    if oun is not None:
        for node in getattr(oun, "body", ()):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id == "MODELS":
                        found.append(f"scripts/oc_usage_neon.py:{node.lineno} defines hardcoded MODELS")

    # claude_headless/launch.py: hardcoded MAX_MODEL_FAMILIES literal, ultracode, inline regex
    launch_p = root / "scripts" / "claude_headless" / "launch.py"
    if launch_p.is_file():
        for lineno, line in enumerate(_read(launch_p).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            if re.search(r"""MAX_MODEL_FAMILIES\s*=\s*\(\s*['"]haiku['"]""", line):
                found.append(f"scripts/claude_headless/launch.py:{lineno} hardcodes MAX_MODEL_FAMILIES tuple")
            if re.search(r"""['"]ultracode['"]""", line):
                found.append(f"scripts/claude_headless/launch.py:{lineno} retains retired effort 'ultracode'")
            if re.search(r"claude-\(\?:haiku\|sonnet\|opus\|fable\)-", line):
                found.append(f"scripts/claude_headless/launch.py:{lineno} hardcodes inline Claude model regex")

    # claude_headless/agy_context.py: inline 498303 / 544628 / [ap:DDJT7J] section 4 / 0.95 inside context_report
    agy_ctx = _parse_py(root / "scripts" / "claude_headless" / "agy_context.py")
    if agy_ctx is not None:
        for node in ast.walk(agy_ctx):
            if isinstance(node, ast.FunctionDef) and node.name == "context_report":
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant):
                        if sub.value in (498303, 544628, "[ap:DDJT7J] section 4", 0.95):
                            found.append(
                                f"scripts/claude_headless/agy_context.py:{sub.lineno} hardcodes fallback literal {sub.value!r} in context_report"
                            )

    # gpt62_launch_guard.py: hardcoded 4-tuple prefix loop
    g62 = root / "scripts" / "gpt62_launch_guard.py"
    if g62.is_file():
        for lineno, line in enumerate(_read(g62).splitlines(), 1):
            if not line.strip().startswith("#") and re.search(r"""['"]quick-sol62['"]\s*,\s*['"]quick-sol61['"]""", line):
                found.append(f"scripts/gpt62_launch_guard.py:{lineno} hardcodes 4-tuple GPT-6.2 prefix map")
    return found


# ---------------------------------------------------------------------------
# G07: Hardcoded Manager App Python model/effort/Read-Aloud tables & second /api/models route
# ---------------------------------------------------------------------------

def check_g07(root: Path) -> list[str]:
    found: list[str] = []
    py_assigns: dict[str, set[str]] = {
        "transcription-pane/claude_launch.py": {
            "DEFAULT_MODEL", "DEFAULT_EFFORT", "MODELS",
            "AGY_DEFAULT_MODEL", "AGY_DEFAULT_EFFORT", "AGY_MODELS", "AGY_EFFORTS",
        },
        "transcription-pane/note_writer.py": {"MODEL", "EFFORTS"},
        "transcription-pane/read_aloud.py": {
            "DEFAULTS", "MP3_BITRATE", "REWRITE_PROVIDERS", "REWRITE_THINKING", "FALLBACK_TTS_MODELS",
        },
    }
    for rel, banned in py_assigns.items():
        tree = _parse_py(root / rel)
        if tree is None:
            continue
        for node in getattr(tree, "body", ()):
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    names = (
                        [elt.id for elt in tgt.elts if isinstance(elt, ast.Name)]
                        if isinstance(tgt, (ast.Tuple, ast.List))
                        else ([tgt.id] if isinstance(tgt, ast.Name) else [])
                    )
                    for nm in names:
                        if nm in banned:
                            found.append(f"{rel}:{node.lineno} defines hardcoded {nm}")

    srv = root / "transcription-pane" / "server.py"
    if srv.is_file():
        for lineno, line in enumerate(_read(srv).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            if re.search(r"""efforts\s*=\s*\[\s*['"]low['"]\s*,\s*['"]medium['"]""", line):
                found.append(f"transcription-pane/server.py:{lineno} hardcodes inline efforts list")
            if re.search(r"""['"]/api/models(?:/|['"])""", line):
                found.append(f"transcription-pane/server.py:{lineno} defines forbidden second /api/models* route")
    return found


# ---------------------------------------------------------------------------
# G08: Browser JS hardcoded tables in refine-settings.js & refine-core.js
# ---------------------------------------------------------------------------

def check_g08(root: Path) -> list[str]:
    found: list[str] = []
    checks: list[tuple[str, str, str]] = [
        (
            "transcription-pane/static/refine-settings.js",
            r"\bconst\s+(?:PROVIDERS|DEFAULT_MODELS|WRITER_MODEL_OPTIONS|WRITER_THINKING_OPTIONS|WRITER_DEFAULTS)\s*=",
            "hardcoded Refine/Writer constant table",
        ),
        (
            "transcription-pane/static/refine-settings.js",
            r"\|\|\s*\[\s*['\"]low['\"]|\|\|\s*\{\s*defaultTokens:\s*8192",
            "inline Refine fallback literal",
        ),
        (
            "transcription-pane/static/refine-core.js",
            r"\bconst\s+(?:ANTHROPIC_PRICING|THINK_LEVELS|COSTLY_THINKING)\s*=",
            "hardcoded ANTHROPIC_PRICING / THINK_LEVELS / COSTLY_THINKING",
        ),
        (
            "transcription-pane/static/refine-core.js",
            r"kimi\[-_.\]\?k3|glm-5\\.\[34\]|/\^?\(?.*qwen",
            "hardcoded thinkClampFor regex",
        ),
    ]
    for rel, pattern, desc in checks:
        p = root / rel
        if not p.is_file():
            continue
        rx = re.compile(pattern)
        for lineno, line in enumerate(_read(p).splitlines(), 1):
            if line.strip().startswith("//"):
                continue
            if rx.search(line):
                found.append(f"{rel}:{lineno} retains {desc}")
    return found


# ---------------------------------------------------------------------------
# G09: Browser JS parse-time snapshots, PROVIDER_LABEL & hardcoded launch fallbacks
# ---------------------------------------------------------------------------

def check_g09(root: Path) -> list[str]:
    found: list[str] = []
    checks: list[tuple[str, str, str]] = [
        ("transcription-pane/static/note-editor.js", r"\bconst\s+WRITER_(?:MODELS|THINKING)\s*=", "parse-time WRITER_* snapshot"),
        ("transcription-pane/static/app.js", r"\bconst\s+PROVIDERS\s*=\s*opcRefineResolver\.PROVIDERS\b", "parse-time PROVIDERS snapshot"),
        ("transcription-pane/static/app.js", r"""\[\s*['"]claude-opus-5-5['"]|['"]gemini-4-neon['"]""", "hardcoded launch model fallback literal"),
        ("transcription-pane/static/m.js", r"\bconst\s+DEFAULT_MODELS\s*=\s*opcRefineResolver\.DEFAULT_MODELS\b", "parse-time DEFAULT_MODELS snapshot"),
        ("transcription-pane/static/m.js", r"""\|\|\s*\(?\s*(?:launchBackend\s*===\s*['"]antigravity['"]\s*\?\s*)?['"](?:gemini-4-neon|claude-opus-5-5)['"]""", "hardcoded phone launch model fallback literal"),
        ("transcription-pane/static/read-aloud.js", r"\bconst\s+DEFAULT_MODELS\s*=\s*opcRefineResolver\.DEFAULT_MODELS\b", "parse-time DEFAULT_MODELS snapshot"),
        ("transcription-pane/static/read-aloud.js", r"\bconst\s+PROVIDER_LABEL\s*=\s*\{", "hardcoded PROVIDER_LABEL table"),
    ]
    for rel, pattern, desc in checks:
        p = root / rel
        if not p.is_file():
            continue
        rx = re.compile(pattern)
        for lineno, line in enumerate(_read(p).splitlines(), 1):
            if line.strip().startswith("//"):
                continue
            if rx.search(line):
                found.append(f"{rel}:{lineno} retains {desc}")
    return found


# ---------------------------------------------------------------------------
# G10: Plugin single GPT match owner (readable-prose.ts + prompt_rules.json)
# ---------------------------------------------------------------------------

def check_g10(root: Path) -> list[str]:
    found: list[str] = []
    rp = root / "plugins" / "readable-prose.ts"
    if rp.is_file():
        for lineno, line in enumerate(_read(rp).splitlines(), 1):
            if line.strip().startswith("//"):
                continue
            if re.search(r"\b(?:GPT_FAMILIES|GPT_MODEL_IDS)\s*=\s*new\s+Set\(\s*\[", line):
                found.append(f"plugins/readable-prose.ts:{lineno} hardcodes inline GPT_FAMILIES/GPT_MODEL_IDS")
    pr = root / "config" / "prompt_rules.json"
    if pr.is_file():
        try:
            data = json.loads(_read(pr))
        except ValueError:
            data = {}
        if isinstance(data, dict):
            if "gpt_match" in data or (
                isinstance(data.get("readable_prose"), dict) and "gpt_match" in data["readable_prose"]
            ):
                found.append("config/prompt_rules.json must NOT carry gpt_match (A1: owned solely by config/models.json)")
    return found


GUARDS = {
    "G01": check_g01,
    "G02": check_g02,
    "G03": check_g03,
    "G04": check_g04,
    "G05": check_g05,
    "G06": check_g06,
    "G07": check_g07,
    "G08": check_g08,
    "G09": check_g09,
    "G10": check_g10,
}
ALL_GUARDS = tuple(GUARDS.keys())


def violations(root: Path, guard: str) -> list[str]:
    return GUARDS[guard](Path(root))


# ---------------------------------------------------------------------------
# Part 1 · Synthetic planted-violation detection tests (MUST PASS 100% at erd/ap-base!)
# ---------------------------------------------------------------------------

def _write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_synthetic_planted_violation_g01(tmp_path):
    assert violations(tmp_path, "G01") == []
    for rel in (
        "config/models.toml",
        "config/native-quick-workers.json",
        "agents/agent/foo.md",
        "agents/AGENTS.md",
        "scripts/build_manager_gpt_agent.py",
        "scripts/build_manager_quick_agent.py",
    ):
        sub = tmp_path / rel.replace("/", "_")
        _write(sub, rel, "planted\n")
        assert violations(sub, "G01"), f"G01 missed planted {rel}"


def test_synthetic_planted_violation_g02(tmp_path):
    _write(tmp_path, "config/agents.toml", 'schema_version = 1\n[body_templates.conductor]\nprompt_profile = "opencode_conductor"\n')
    _write(tmp_path, "scripts/agent_catalog.py", "def ok(): return True\n")
    _write(tmp_path, "scripts/claude_manager_interim.sh", "python3 -I -c 'import prompt_composer'\n")
    assert violations(tmp_path, "G02") == []

    sub1 = tmp_path / "c1"
    _write(sub1, "config/agents.toml", 'schema_version = 1\n[body_templates.manager_gpt]\nbridge_anchor = "### X"\n')
    assert violations(sub1, "G02")

    sub2 = tmp_path / "c2"
    _write(sub2, "config/agents.toml", 'schema_version = 1\n[body_templates.conductor]\npath = "agents/prompts/conductor.md"\n')
    assert violations(sub2, "G02")

    sub3 = tmp_path / "c3"
    _write(sub3, "scripts/claude_manager_interim.sh", "cat agents/prompts/manager.md > prompt.md\n")
    assert violations(sub3, "G02")


def test_synthetic_planted_violation_g03(tmp_path):
    _write(tmp_path, "agents/prompts/manager.md", "# Manager\n<!-- @slot:native_context -->ok<!-- @end:native_context -->\n")
    _write(tmp_path, "agents/prompts/worker_doctrine.md", "<!-- @slot:worker_only_1 -->ok<!-- @end:worker_only_1 -->\n")
    _write(tmp_path, "rendered_agents_check/conductor.md", "---\nmode: primary\n---\nClean body.\n")
    assert violations(tmp_path, "G03") == []

    _write(tmp_path, "agents/prompts/manager.md", "<!-- opencode-only: x -->bad<!-- /opencode-only -->\n")
    assert violations(tmp_path, "G03")

    sub2 = tmp_path / "leaked"
    _write(sub2, "rendered_agents_check/conductor.md", "---\nmode: primary\n---\n<!-- @slot:native_context -->x<!-- @end:native_context -->\n")
    assert violations(sub2, "G03")


def test_synthetic_planted_violation_g04_and_replay_box_exemption(tmp_path):
    # Tier 2 exemption: replay_box/kit.py reading frozen historical git blobs MUST produce 0 violations
    _write(tmp_path, "replay_box/kit.py", 'def build_home():\n    return _git_blob("agents/agent/foo.md")\n')
    assert violations(tmp_path, "G04") == [], "replay_box/kit.py must be Tier-2 exempt"

    sub1 = tmp_path / "scraper1"
    _write(sub1, "scripts/opencode_server.py", "def claude_code_only(path):\n    return False\n")
    assert violations(sub1, "G04")

    sub2 = tmp_path / "scraper2"
    _write(sub2, "transcription-pane/boom_bridge.py", "def _description_pointer(name):\n    return None\n")
    assert violations(sub2, "G04")

    sub3 = tmp_path / "scraper3"
    _write(sub3, "scripts/claude_headless/seat_prompt.py", "def without_frontmatter(s, p):\n    return s\n")
    assert violations(sub3, "G04")

    sub4 = tmp_path / "scraper4"
    _write(sub4, "scripts/random_reader.py", 'p = REPO / "agents/agent" / "foo.md"\n')
    assert violations(sub4, "G04")


def test_synthetic_planted_violation_g05(tmp_path):
    _write(tmp_path, "scripts/claude_headless/seat_prompt.py", "def compose(): return {}\n")
    _write(tmp_path, "scripts/oc_pocock.py", "import json\n")
    assert violations(tmp_path, "G05") == []

    sub1 = tmp_path / "ov1"
    _write(sub1, "scripts/claude_headless/seat_prompt.py", "QUICK_OVERRIDES = (('a', 'b', 'c'),)\n")
    assert violations(sub1, "G05")

    sub2 = tmp_path / "ov2"
    _write(sub2, "scripts/claude_headless/manager.py", "BODY_OVERRIDES = ()\n")
    assert violations(sub2, "G05")

    sub3 = tmp_path / "ov3"
    _write(sub3, "scripts/oc_pocock.py", "from claude_headless.seat_prompt import apply_overrides\n")
    assert violations(sub3, "G05")


def test_synthetic_planted_violation_g06(tmp_path):
    _write(tmp_path, "scripts/usage_db_login.py", "import model_catalog\n")
    _write(tmp_path, "scripts/claude_headless/agy_context.py", "def context_report(s, r, d):\n    return model_catalog.neon_context_reference()\n")
    assert violations(tmp_path, "G06") == []

    sub1 = tmp_path / "m1"
    _write(sub1, "scripts/usage_db_login.py", "PUBLIC_MODELS = frozenset({'gpt-6-sol'})\n")
    assert violations(sub1, "G06")

    sub2 = tmp_path / "m2"
    _write(sub2, "scripts/oc_usage_neon.py", "MODELS = frozenset({'gemini-4-neon'})\n")
    assert violations(sub2, "G06")

    sub3 = tmp_path / "m3"
    _write(sub3, "scripts/claude_headless/agy_context.py", "def context_report(s, r, d):\n    ref = 498303\n    return ref\n")
    assert violations(sub3, "G06")

    sub4 = tmp_path / "m4"
    _write(sub4, "scripts/claude_headless/launch.py", "EFFORT_LEVELS = ('low', 'ultracode')\n")
    assert violations(sub4, "G06")


def test_synthetic_planted_violation_g07(tmp_path):
    _write(tmp_path, "transcription-pane/server.py", "ROUTE = '/api/app/metadata'\n")
    assert violations(tmp_path, "G07") == []

    sub1 = tmp_path / "p1"
    _write(sub1, "transcription-pane/read_aloud.py", "FALLBACK_TTS_MODELS = [{'id': 'x'}]\n")
    assert violations(sub1, "G07")

    sub2 = tmp_path / "p2"
    _write(sub2, "transcription-pane/server.py", "if path == '/api/models/list': pass\n")
    assert violations(sub2, "G07")

    sub3 = tmp_path / "p3"
    _write(sub3, "transcription-pane/server.py", "efforts=['low', 'medium', 'high']\n")
    assert violations(sub3, "G07")


def test_synthetic_planted_violation_g08(tmp_path):
    _write(tmp_path, "transcription-pane/static/refine-settings.js", "const getP = () => globalThis.opcModelDescriptors?.models;\n")
    _write(tmp_path, "transcription-pane/static/refine-core.js", "const getT = () => globalThis.opcModelDescriptors?.models?.efforts?.canonical || [];\n")
    assert violations(tmp_path, "G08") == []

    sub1 = tmp_path / "j1"
    _write(sub1, "transcription-pane/static/refine-settings.js", "const PROVIDERS = { anthropic: {} };\n")
    assert violations(sub1, "G08")

    sub2 = tmp_path / "j2"
    _write(sub2, "transcription-pane/static/refine-settings.js", "const pol = refineOutputPolicy(p, m) || { defaultTokens: 8192, maxTokens: 65536 };\n")
    assert violations(sub2, "G08")

    sub3 = tmp_path / "j3"
    _write(sub3, "transcription-pane/static/refine-core.js", "const ANTHROPIC_PRICING = {};\n")
    assert violations(sub3, "G08")


def test_synthetic_planted_violation_g09(tmp_path):
    _write(tmp_path, "transcription-pane/static/note-editor.js", "const writerModels = () => opcRefineResolver.WRITER_MODEL_OPTIONS;\n")
    _write(tmp_path, "transcription-pane/static/read-aloud.js", "const defaultModels = () => opcRefineResolver.DEFAULT_MODELS;\n")
    assert violations(tmp_path, "G09") == []

    sub1 = tmp_path / "s1"
    _write(sub1, "transcription-pane/static/note-editor.js", "const WRITER_MODELS = opcRefineResolver.WRITER_MODEL_OPTIONS;\n")
    assert violations(sub1, "G09")

    sub2 = tmp_path / "s2"
    _write(sub2, "transcription-pane/static/read-aloud.js", "const PROVIDER_LABEL = { anthropic: 'Anthropic' };\n")
    assert violations(sub2, "G09")

    sub3 = tmp_path / "s3"
    _write(sub3, "transcription-pane/static/m.js", "const model = val || 'claude-opus-5-5';\n")
    assert violations(sub3, "G09")


def test_synthetic_planted_violation_g10(tmp_path):
    _write(tmp_path, "plugins/readable-prose.ts", "const cfg = loadModelsCatalog().gpt_readable_prose;\n")
    _write(tmp_path, "config/prompt_rules.json", '{"schema":"prompt-rules/1","readable_prose":{"rule":"a","reminder":"b"}}\n')
    assert violations(tmp_path, "G10") == []

    sub1 = tmp_path / "pl1"
    _write(sub1, "plugins/readable-prose.ts", 'export const GPT_FAMILIES = new Set(["gpt"]);\n')
    assert violations(sub1, "G10")

    sub2 = tmp_path / "pl2"
    _write(sub2, "config/prompt_rules.json", '{"schema":"prompt-rules/1","readable_prose":{"rule":"a","reminder":"b","gpt_match":["gpt"]}}\n')
    assert violations(sub2, "G10")


# ---------------------------------------------------------------------------
# Part 2 · Real-repository C23 checks (red at erd/ap-base; 0 violations post-AP-P8)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("guard", ALL_GUARDS)
def test_at_ap14_real_repo_guard(guard):
    """AT-AP14: real repository carries zero C23 / Deletion Test violations for each guard G01..G10."""
    found = violations(REPO, guard)
    assert found == [], f"{guard} found {len(found)} violation(s):\n" + "\n".join(found[:30])
