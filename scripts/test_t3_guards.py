"""Upfront immutable C23 planted-violation static guards for Tail Packet 3 (AT-T3-15 · N1–N14).

LOCKED contract: [ap:MBG56M] rev 4 (§5.2 N1–N14, §6.4, §8 T3-P9, §9 AT-T3-15, §11.2 Tier 4).
Exposes importable `violations(root, n)` and per-guard `check_n1(root)`..`check_n14(root)`
for per-piece spot checks, and proves BOTH:
1. Synthetic `tmp_path` planted-violation detection for EVERY single guard N1..N14
   (clean tree -> 0 violations; planted violation -> >=1 violation).
2. Real-repository check `violations(REPO, "N<k>") == []` for EVERY single guard N1..N14.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import re

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent

PRUNE_DIRS = frozenset({".git", "node_modules", "__pycache__", ".pytest_cache", ".venv", ".venv-wsl", "venv"})


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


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
# N1: Zero second frontend metadata routes in transcription-pane/server.py
# ---------------------------------------------------------------------------

FORBIDDEN_METADATA_ROUTES = ("/api/models", "/api/marks/metadata", "/api/app/descriptors")


def check_n1(root: Path) -> list[str]:
    server_py = root / "transcription-pane" / "server.py"
    if not server_py.is_file():
        return []
    found: list[str] = []
    for lineno, line in enumerate(_read(server_py).splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        for route in FORBIDDEN_METADATA_ROUTES:
            if route in line:
                found.append(f"transcription-pane/server.py:{lineno} defines forbidden metadata route {route!r}")
    return found


# ---------------------------------------------------------------------------
# N2: Zero hardcoded JS enum/mirror literals & duplicated skip-heading/NOTE_MAX
# ---------------------------------------------------------------------------

def check_n2(root: Path) -> list[str]:
    found: list[str] = []
    pane = root / "transcription-pane"
    static = pane / "static"

    checks: list[tuple[Path, str, str]] = [
        (static / "marks.js", r"\bconst\s+SHAPES\s*=\s*Object\.freeze\(\s*\{|\bconst\s+SHAPES\s*=\s*\{", "hardcoded SHAPES declarative map"),
        (static / "tokens-core.js", r"\bconst\s+FAMILY_NAMES\s*=\s*\{", "hardcoded FAMILY_NAMES"),
        (static / "standing-agents.js", r"\bconst\s+AGENTS\s*=\s*\[", "hardcoded AGENTS array"),
        (static / "standing-agents.js", r"\bconst\s+WORDS\s*=\s*\[", "hardcoded WORDS array"),
        (static / "conversation-row.js", r"\bconst\s+SEMANTIC_KINDS\s*=\s*(?:Object\.freeze\(\s*)?\[", "hardcoded SEMANTIC_KINDS"),
        (static / "browser-storage.js", r"\bconst\s+families\s*=\s*\[", "hardcoded browser-storage families array"),
        (static / "note-editor.js", r"\bconst\s+NOTE_PART_KINDS\s*=\s*\[", "hardcoded NOTE_PART_KINDS"),
        (static / "note-editor.js", r"\bNOTE_PART_SOURCES\s*=\s*\[", "hardcoded NOTE_PART_SOURCES"),
        (static / "note-editor.js", r"\bconst\s+NOTE_PARTS_SEPARATOR\s*=", "hardcoded NOTE_PARTS_SEPARATOR"),
        (static / "note-editor.js", r"\bNOTE_PARTS_HEADER\s*=", "hardcoded NOTE_PARTS_HEADER"),
        (static / "view-history.js", r"\bNOTE_MAX\s*=\s*16000\b", "hardcoded NOTE_MAX = 16000"),
        (static / "view-history.js", r"Task\|Purpose\|Result\|Overview", "hardcoded skip-heading regex literal"),
        (pane / "view_roots.py", r"Task\|Purpose\|Result\|Overview", "duplicated inline skip-heading regex literal"),
    ]
    for path, pat, desc in checks:
        if not path.is_file():
            continue
        rx = re.compile(pat, re.IGNORECASE)
        for lineno, line in enumerate(_read(path).splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(("//", "#", "*")):
                continue
            if rx.search(line):
                rel = path.relative_to(root).as_posix()
                found.append(f"{rel}:{lineno} {desc}")
    return found


# ---------------------------------------------------------------------------
# N3: Zero JS regex/heuristic scrapers (preserving seen-latest.js noteSummary)
# ---------------------------------------------------------------------------

def check_n3(root: Path) -> list[str]:
    found: list[str] = []
    static = root / "transcription-pane" / "static"

    checks: list[tuple[str, str, str]] = [
        ("sessions.js", r"\bWAIT_RECOGNISERS\b", "hardcoded WAIT_RECOGNISERS"),
        ("sessions.js", r"\bfunction\s+shortTitle\b", "hardcoded shortTitle regex/glyph sniffer"),
        ("conversation-presenter.js", r"\btaskLine\s*=", "taskLine prose scraper"),
        ("running-gauges.js", r"\bconst\s+ROLE_COLORS\s*=\s*\{", "hardcoded 30-entry ROLE_COLORS"),
        ("desk-history.js", r"/\^DR-\\d\{8\}-\\d\+\$/", "hardcoded /^DR-\\d{8}-\\d+$/ regex"),
        ("handle-links.js", r"\\\[ap:\[A-Za-z0-9\]\{3,16\}\\\]|/\^DR-\\d\{8\}-\\d\+\$/", "hardcoded handle/DR regex"),
        ("item-stars.js", r"Manager-Session-\)\?\(\\d\+", "hardcoded Manager-Session regex"),
        ("running-strip.js", r"/\^\\\[ap:\(\[A-Z0-9\]\{6\}\)\\\]\$/", "hardcoded [ap:XXXXXX] regex"),
        ("view-history.js", r"/\^\\\[ap:\(\[A-Z0-9\]\{6\}\)\\\]\$/|/\^\\\[ap:\(\[A-Za-z0-9\]\{3,16\}\)\\\]\$/", "hardcoded [ap:...] regex"),
    ]
    for fname, pat, desc in checks:
        path = static / fname
        if not path.is_file():
            continue
        rx = re.compile(pat)
        for lineno, line in enumerate(_read(path).splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(("//", "*")):
                continue
            if rx.search(line):
                found.append(f"transcription-pane/static/{fname}:{lineno} {desc}")
    return found


# ---------------------------------------------------------------------------
# N4: Zero serialized JS functions in app_metadata.py / marks.py descriptors
# ---------------------------------------------------------------------------

SERIALIZED_JS_RE = re.compile(r"\bfunction\s*\(|=>|\beval\s*\(|\bnew\s+Function\b")


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
                ids.add(id(node.body[0].value))
    return ids


def check_n4(root: Path) -> list[str]:
    found: list[str] = []
    for rel in ("transcription-pane/app_metadata.py", "transcription-pane/marks.py"):
        path = root / rel
        if not path.is_file():
            continue
        src = _read(path)
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        doc_ids = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                if SERIALIZED_JS_RE.search(node.value):
                    found.append(f"{rel}:{node.lineno} contains serialized JS token in string literal")
    return found


# ---------------------------------------------------------------------------
# N5: Zero duplicate DECIDER_KINDS, SEAT_ROLES/LAUNCH_ROLES, NOTE_LIMIT literals
# ---------------------------------------------------------------------------

def check_n5(root: Path) -> list[str]:
    found: list[str] = []

    def _has_literal_assign(rel: str, names: set[str], value_check) -> None:
        path = root / rel
        if not path.is_file():
            return
        tree = ast.parse(_read(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id in names and value_check(node.value):
                        found.append(f"{rel}:{node.lineno} defines duplicate literal {tgt.id}")

    _has_literal_assign(
        "scripts/engine/meta/holds.py",
        {"DECIDER_KINDS"},
        lambda v: isinstance(v, (ast.Tuple, ast.List, ast.Set)),
    )
    _has_literal_assign(
        "scripts/oc_backend.py",
        {"SEAT_ROLES", "LAUNCH_ROLES"},
        lambda v: isinstance(v, (ast.Tuple, ast.List, ast.Set)),
    )
    _has_literal_assign(
        "scripts/claude_headless/catalog/launch.py",
        {"SEAT_ROLES"},
        lambda v: isinstance(v, (ast.Tuple, ast.List, ast.Set)),
    )
    for rel in ("transcription-pane/item_stars.py", "transcription-pane/session_notes.py"):
        _has_literal_assign(
            rel,
            {"NOTE_LIMIT"},
            lambda v: isinstance(v, ast.Constant) and v.value == 16000,
        )
    return found


# ---------------------------------------------------------------------------
# N6: Zero speculative tables, JSON twins, or invented 'cheap' route on relay_pieces
# ---------------------------------------------------------------------------

SPECULATIVE_NAMES = ("seats_fork_requests", "seats_fork_events", "prog_bookkeeping_links")
CHEAP_ROUTE_RE = re.compile(
    r"(?:route\s*(?:=|==|IN)\s*(?:\([^)]*)?['\"]cheap['\"]|['\"]route['\"]\s*:\s*['\"]cheap['\"])",
    re.IGNORECASE,
)


def check_n6(root: Path) -> list[str]:
    found: list[str] = []
    for twin in ("config/seat_roles.json", "config/launch_modes.json"):
        if (root / twin).exists():
            found.append(f"{twin} forbidden JSON twin exists")

    for subdir in ("scripts", "transcription-pane"):
        for path in _iter_prod_py(root / subdir):
            rel = path.relative_to(root).as_posix()
            for lineno, line in enumerate(_read(path).splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                for spec_name in SPECULATIVE_NAMES:
                    if spec_name in line:
                        found.append(f"{rel}:{lineno} references speculative {spec_name}")
                if "repair: cheap" not in line and CHEAP_ROUTE_RE.search(line):
                    found.append(f"{rel}:{lineno} invents forbidden 'cheap' route on relay_pieces")
    return found


# ---------------------------------------------------------------------------
# N7: Zero fork/doorbell prose regexes in oc_seat.py / oc_manager_fork.py (A1)
# ---------------------------------------------------------------------------

def check_n7(root: Path) -> list[str]:
    found: list[str] = []
    for rel in ("scripts/oc_seat.py", "scripts/oc_manager_fork.py"):
        path = root / rel
        if not path.is_file():
            continue
        src = _read(path)
        for lineno, line in enumerate(src.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for pat, desc in (
                (r"\bRING_LINE\b", "retired RING_LINE regex"),
                (r"\bPROGRAMS_BLOCK\b", "retired PROGRAMS_BLOCK regex"),
                (r"\bFORK_REPORT\b", "retired FORK_REPORT regex"),
                (r"\^ROUTE:\\s\*\(?STEERED", "retired inline ROUTE: regex"),
                (r"\^Worker:.*forklift of", "retired ^Worker: forklift of regex"),
                (r"\^Worker:\\s\*\(\(\?:cc-\|ses_\)", "retired retitle_launched ^Worker: scraper"),
            ):
                if re.search(pat, line):
                    found.append(f"{rel}:{lineno} {desc}")

        # If ring_choice still exists in oc_seat.py, it must NOT regex-scrape prose
        if rel == "scripts/oc_seat.py":
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name == "ring_choice":
                    seg = ast.get_source_segment(src, node) or ""
                    if re.search(r"\bre\.(?:search|match|findall|finditer)\b|\bRING_LINE\b", seg):
                        found.append(f"{rel}:{node.lineno} ring_choice still regex-scrapes prose")
    return found


# ---------------------------------------------------------------------------
# N8: Zero Dan:/Manager:/SEAL_ONLY Owed regexes in live card/carry/engage scripts
# ---------------------------------------------------------------------------

def check_n8(root: Path) -> list[str]:
    found: list[str] = []
    rules: list[tuple[str, str, str]] = [
        ("scripts/program_cards.py", r"\bdef\s+_owed\b|\^\(Dan\|Manager\):", "retired _owed / ^(Dan|Manager): regex"),
        ("scripts/oc_carry_forward.py", r"\bSEAL_ONLY\b|\bdef\s+seal_only\b", "retired SEAL_ONLY / seal_only()"),
        ("scripts/oc_engage.py", r'startswith\(\s*["\']Dan:["\']\s*\)|\^Dan:\\s\*', "retired Dan: Owed prefix/regex"),
    ]
    for rel, pat, desc in rules:
        path = root / rel
        if not path.is_file():
            continue
        rx = re.compile(pat)
        for lineno, line in enumerate(_read(path).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            if rx.search(line):
                found.append(f"{rel}:{lineno} {desc}")
    return found


# ---------------------------------------------------------------------------
# N9: Zero live HTML report prose scraping in oc_html.py / program_cards.py
# ---------------------------------------------------------------------------

def check_n9(root: Path) -> list[str]:
    found: list[str] = []
    rules: list[tuple[str, str, str]] = [
        ("scripts/oc_html.py", r"\bdef\s+(?:read_head|link_human|_name_of)\b", "retired live HTML report scraper"),
        ("scripts/oc_html.py", r"re\.(?:compile|search|match|findall)\([^)]*(?:HTML report →|Also on →|Full record →|🖼️ HTML report)", "live HTML report regex scraper"),
        ("scripts/program_cards.py", r"re\.(?:compile|search|match|findall)\([^)]*(?:HTML report →|Also on →|Full record →|🖼️ HTML report)", "live HTML report regex scraper"),
    ]
    for rel, pat, desc in rules:
        path = root / rel
        if not path.is_file():
            continue
        rx = re.compile(pat)
        for lineno, line in enumerate(_read(path).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            if rx.search(line):
                found.append(f"{rel}:{lineno} {desc}")
    return found


# ---------------------------------------------------------------------------
# N10: Zero note.count(search) == 1 optimistic locking in conductor_bookkeeping.py
# ---------------------------------------------------------------------------

def check_n10(root: Path) -> list[str]:
    path = root / "scripts" / "conductor_bookkeeping.py"
    if not path.is_file():
        return []
    found: list[str] = []
    rx = re.compile(r"note\.count\([^)]*\)\s*(?:==|!=)\s*1\b")
    for lineno, line in enumerate(_read(path).splitlines(), 1):
        if line.strip().startswith("#"):
            continue
        if rx.search(line):
            found.append(f"scripts/conductor_bookkeeping.py:{lineno} retired note.count(...) == 1 lock")
    return found


# ---------------------------------------------------------------------------
# N11: Zero SQL json_extract and zero foreign-module writes in new T3 engine modules
# ---------------------------------------------------------------------------

T3_ENGINE_MODULE_OWNERS = {
    "scripts/engine/seats/forks.py": "seats",
    "scripts/engine/seats/forks_migrate.py": "seats",
    "scripts/engine/prog/cards.py": "prog",
    "scripts/engine/prog/reports.py": "prog",
    "scripts/engine/prog/rows.py": "prog",
    "scripts/engine/prog/cards_migrate.py": "prog",
}


def check_n11(root: Path) -> list[str]:
    found: list[str] = []
    targets: list[tuple[Path, str]] = []
    for rel, owner in T3_ENGINE_MODULE_OWNERS.items():
        p = root / rel
        if p.is_file():
            targets.append((p, owner))
    relay_dir = root / "scripts" / "engine" / "relay"
    if relay_dir.is_dir():
        for p in _iter_prod_py(relay_dir):
            targets.append((p, "relay"))

    for path, own in targets:
        rel = path.relative_to(root).as_posix()
        src = _read(path)
        for lineno, line in enumerate(src.splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            if "json_extract(" in line.lower():
                found.append(f"{rel}:{lineno} forbidden SQL json_extract(")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr == "schema" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    mod = arg.value.split(".")[0]
                    if mod != own:
                        found.append(f"{rel}:{node.lineno} foreign schema write as {mod!r} (owner {own!r})")
            elif node.func.attr == "write" and node.args:
                recv = node.func.value
                is_store = (
                    (isinstance(recv, ast.Name) and (recv.id == "store" or recv.id.endswith("_store")))
                    or (isinstance(recv, ast.Attribute) and (recv.attr == "store" or recv.attr.endswith("_store")))
                )
                if not is_store:
                    continue
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    if arg.value.split(".")[0] != own:
                        found.append(f"{rel}:{node.lineno} foreign store.write({arg.value!r}) (owner {own!r})")
    return found


# ---------------------------------------------------------------------------
# N12: Zero live SeriesStore / owner_alive / relay scrapers / relay-leg-guard JSON
# ---------------------------------------------------------------------------

def _ast_has_series_store_or_owner_alive(src: str, rel: str) -> list[str]:
    found: list[str] = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return found
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "SeriesStore":
            found.append(f"{rel}:{node.lineno} live SeriesStore class outside relay/migrate.py")
        elif isinstance(node, ast.Name) and node.id == "SeriesStore":
            found.append(f"{rel}:{node.lineno} live SeriesStore reference outside relay/migrate.py")
        elif isinstance(node, ast.Attribute) and node.attr == "SeriesStore":
            found.append(f"{rel}:{node.lineno} live SeriesStore attribute outside relay/migrate.py")
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "SeriesStore":
                    found.append(f"{rel}:{node.lineno} live SeriesStore import outside relay/migrate.py")
                if node.module == "oc_relay" and alias.name == "owner_alive":
                    found.append(f"{rel}:{node.lineno} retired oc_relay.owner_alive import")
    return found


def check_n12(root: Path) -> list[str]:
    found: list[str] = []
    scripts_dir = root / "scripts"
    for path in _iter_prod_py(scripts_dir):
        rel = path.relative_to(root).as_posix()
        if rel == "scripts/engine/relay/migrate.py":
            continue  # Quarantined one-time migrator
        found.extend(_ast_has_series_store_or_owner_alive(_read(path), rel))

    # Specific retired symbols in oc_relay.py and relay_piece_checks.py
    oc_relay = scripts_dir / "oc_relay.py"
    if oc_relay.is_file():
        for lineno, line in enumerate(_read(oc_relay).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            for pat, desc in (
                (r"\bdef\s+process_start\b", "retired /proc/<pid>/stat process_start"),
                (r"\bdef\s+verdict_title\b|⚖️.*GO\|AMEND", "retired verdict_title / ⚖️ GO|AMEND scraper"),
                (r"\bdef\s+work_order_count\b", "retired work_order_count scraper"),
                (r"\bRUNNER_TOTAL_LINE\b|\bRUNNER_FAILURE_LINE\b", "retired RUNNER_* regex scraper"),
            ):
                if re.search(pat, line):
                    found.append(f"scripts/oc_relay.py:{lineno} {desc}")

    rpc = scripts_dir / "relay_piece_checks.py"
    if rpc.is_file():
        for lineno, line in enumerate(_read(rpc).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            if re.search(r"\bdef\s+parse_piece_check\b", line):
                found.append(f"scripts/relay_piece_checks.py:{lineno} retired parse_piece_check regex scraper")

    # plugins/relay-leg-guard.ts: zero legacy relay/*.json scan and zero silent `if (roots)` bypass
    guard_ts = root / "plugins" / "relay-leg-guard.ts"
    if guard_ts.is_file():
        ts_src = _read(guard_ts)
        for lineno, line in enumerate(ts_src.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//"):
                continue
            if ".local/state/opencode-companion/relay" in line:
                found.append(f"plugins/relay-leg-guard.ts:{lineno} legacy relay/*.json state dir read")
            if re.search(r"\bif\s*\(\s*roots\s*\)\s*for\s*\(", line):
                found.append(f"plugins/relay-leg-guard.ts:{lineno} silent `if (roots)` bypass on recursive rm")
            if re.search(r"\bif\s*\(\s*roots\s*&&\s*git\.repo\b", line):
                found.append(f"plugins/relay-leg-guard.ts:{lineno} silent `if (roots && git.repo)` bypass on git branch/push delete")
    return found


# ---------------------------------------------------------------------------
# N13: Zero internal engine-down / absent-row prose or JSON fallback paths
# ---------------------------------------------------------------------------

def check_n13(root: Path) -> list[str]:
    found: list[str] = []
    targets: list[tuple[str, str, str]] = [
        ("scripts/oc_seat.py", r"no RING line in its final message: this doorbell rings now", "absent-row fork_wait prose fallback"),
        ("scripts/oc_seat.py", r"RING_LINE\.search\(", "live prose RING_LINE fallback"),
        ("scripts/program_cards.py", r"program-cards/.*\.json", "live JSON card fallback in program_cards.py"),
        ("scripts/oc_html.py", r"\bread_head\(", "live Workflowy head scrape fallback in oc_html.py"),
        ("scripts/oc_relay.py", r"\.local/state/opencode-companion/relay", "legacy relay JSON fallback in oc_relay.py"),
        ("plugins/relay-leg-guard.ts", r"\.local/state/opencode-companion/relay", "legacy relay JSON fallback in relay-leg-guard.ts"),
        ("transcription-pane/app_metadata.py", r"\bFALLBACK_METADATA\b|\bDEFAULT_METADATA\b", "hardcoded fallback metadata dict in app_metadata.py"),
    ]
    for rel, pat, desc in targets:
        path = root / rel
        if not path.is_file():
            continue
        src = _read(path)
        doc_lines: set[int] = set()
        if rel.endswith(".py"):
            try:
                tree = ast.parse(src)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                        if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
                            for ln in range(node.body[0].lineno, (node.body[0].end_lineno or node.body[0].lineno) + 1):
                                doc_lines.add(ln)
            except SyntaxError:
                pass
        rx = re.compile(pat)
        for lineno, line in enumerate(src.splitlines(), 1):
            if lineno in doc_lines:
                continue
            stripped = line.strip()
            if stripped.startswith(("#", "//")):
                continue
            if rx.search(line):
                found.append(f"{rel}:{lineno} {desc}")
    for rel in (
        "scripts/relay_piece_checks.py",
        "scripts/engine/switchboard/return_lanes.py",
        "scripts/conductor_bookkeeping.py",
    ):
        path = root / rel
        if path.is_file():
            found.extend(_ast_has_series_store_or_owner_alive(_read(path), rel))
    return found


# ---------------------------------------------------------------------------
# N14: Zero writes to protected sibling tables from any new T3 module
# ---------------------------------------------------------------------------

PROTECTED_SIBLING_TABLES = (
    "prog_boom_",
    "prog_bookkeeping_meta",
    "prog_conductor_state",
    "prog_conductor_items",
    "prog_operation_journals",
    "prog_bookkeeping_reclaim",
    "seats_tenures",
    "seats_batches",
    "seats_items",
    "seats_findings",
    "meta_program_summaries",
)

SQL_WRITE_TABLE_RE = re.compile(
    r"\b(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM|REPLACE\s+INTO|ALTER\s+TABLE|DROP\s+TABLE|CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?)\s+([a-zA-Z_][a-zA-Z0-9_]*)",
    re.IGNORECASE,
)


def check_n14(root: Path) -> list[str]:
    found: list[str] = []
    t3_new_paths: list[Path] = [
        root / "scripts" / "seat_roles.py",
        root / "scripts" / "actors_vocab.py",
        root / "scripts" / "engine" / "seats" / "forks.py",
        root / "scripts" / "engine" / "seats" / "forks_migrate.py",
        root / "scripts" / "engine" / "prog" / "cards.py",
        root / "scripts" / "engine" / "prog" / "reports.py",
        root / "scripts" / "engine" / "prog" / "rows.py",
        root / "scripts" / "engine" / "prog" / "cards_migrate.py",
        root / "transcription-pane" / "app_metadata.py",
    ]
    relay_dir = root / "scripts" / "engine" / "relay"
    if relay_dir.is_dir():
        t3_new_paths.extend(_iter_prod_py(relay_dir))

    for path in t3_new_paths:
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        for lineno, line in enumerate(_read(path).splitlines(), 1):
            if line.strip().startswith("#"):
                continue
            for m in SQL_WRITE_TABLE_RE.finditer(line):
                tbl = m.group(1)
                if any(tbl == prot or (prot.endswith("_") and tbl.startswith(prot)) for prot in PROTECTED_SIBLING_TABLES):
                    found.append(f"{rel}:{lineno} forbidden write to sibling table {tbl!r}")
    return found


GUARDS = {
    "N1": check_n1,
    "N2": check_n2,
    "N3": check_n3,
    "N4": check_n4,
    "N5": check_n5,
    "N6": check_n6,
    "N7": check_n7,
    "N8": check_n8,
    "N9": check_n9,
    "N10": check_n10,
    "N11": check_n11,
    "N12": check_n12,
    "N13": check_n13,
    "N14": check_n14,
}


def violations(root: Path, n: int | str) -> list[str]:
    """Importable per-guard entry point for per-piece spot checks: violations(root, 'N7') or violations(root, 7)."""
    key = f"N{n}" if isinstance(n, int) else str(n).upper()
    if key not in GUARDS:
        raise ValueError(f"Unknown Tail Packet 3 guard {n!r}; expected N1..N14")
    return GUARDS[key](Path(root))


# ---------------------------------------------------------------------------
# Planted-violation negative tests (ALL 14 MUST PASS on tmp_path even at @230c89ff!)
# ---------------------------------------------------------------------------

def _write(root: Path, rel: str, content: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def test_n01_planted_violation(tmp_path):
    _write(tmp_path, "transcription-pane/server.py", "ROUTE = '/api/app/metadata'\n")
    assert violations(tmp_path, "N1") == []
    _write(tmp_path, "transcription-pane/server.py", "if path == '/api/models': pass\n")
    assert violations(tmp_path, "N1")


def test_n02_planted_violation(tmp_path):
    _write(tmp_path, "transcription-pane/static/marks.js", "const kinds = opcAppMetadata.get().marks.kinds;\n")
    _write(tmp_path, "transcription-pane/static/note-editor.js", "const np = opcAppMetadata.get().note_parts;\n")
    _write(tmp_path, "transcription-pane/view_roots.py", "VIEW_SUMMARY_SKIP_HEADINGS = ('task',)\n")
    assert violations(tmp_path, "N2") == []
    _write(tmp_path, "transcription-pane/static/marks.js", "const SHAPES = Object.freeze({'stars': {shape: 'document'}});\n")
    _write(tmp_path, "transcription-pane/static/note-editor.js", "const NOTE_PART_KINDS = ['dan'];\n")
    _write(tmp_path, "transcription-pane/static/view-history.js", "const NOTE_MAX = 16000;\n")
    assert len(violations(tmp_path, "N2")) >= 3


def test_n03_planted_violation(tmp_path):
    _write(tmp_path, "transcription-pane/static/sessions.js", "const wait = row.wait;\n")
    _write(tmp_path, "transcription-pane/static/seen-latest.js", "function noteSummary(text) { return text.split('---'); }\n")
    assert violations(tmp_path, "N3") == []
    _write(tmp_path, "transcription-pane/static/sessions.js", "const WAIT_RECOGNISERS = [];\n")
    _write(tmp_path, "transcription-pane/static/desk-history.js", "const ok = /^DR-\\d{8}-\\d+$/.test(id);\n")
    assert len(violations(tmp_path, "N3")) >= 2


def test_n04_planted_violation(tmp_path):
    _write(tmp_path, "transcription-pane/app_metadata.py", "def build_metadata():\n    return {'schema_version': 1}\n")
    assert violations(tmp_path, "N4") == []
    _write(tmp_path, "transcription-pane/app_metadata.py", "JS = 'function (x) { return x; }'\n")
    assert violations(tmp_path, "N4")


def test_n05_planted_violation(tmp_path):
    _write(tmp_path, "scripts/engine/meta/holds.py", "from session_card import DECIDER_KINDS\n")
    _write(tmp_path, "scripts/oc_backend.py", "from seat_roles import SEAT_ROLES, LAUNCH_ROLES\n")
    _write(tmp_path, "transcription-pane/item_stars.py", "NOTE_LIMIT = note_saves.NOTE_LIMIT\n")
    assert violations(tmp_path, "N5") == []
    _write(tmp_path, "scripts/engine/meta/holds.py", "DECIDER_KINDS = ('dan',)\n")
    _write(tmp_path, "scripts/claude_headless/catalog/launch.py", "SEAT_ROLES = ('worker',)\n")
    _write(tmp_path, "transcription-pane/session_notes.py", "NOTE_LIMIT = 16000\n")
    assert len(violations(tmp_path, "N5")) == 3


def test_n06_planted_violation(tmp_path):
    _write(tmp_path, "scripts/engine/relay/schema.py", "SQL = \"CHECK(verdict IN ('accept', 'repair: cheap'))\"\n")
    assert violations(tmp_path, "N6") == []
    _write(tmp_path, "config/seat_roles.json", "{}\n")
    _write(tmp_path, "scripts/engine/seats/forks.py", "SQL = 'CREATE TABLE seats_fork_requests(id TEXT)'\n")
    _write(tmp_path, "scripts/engine/relay/schema.py", "SQL = \"CHECK(route = 'cheap')\"\n")
    assert len(violations(tmp_path, "N6")) == 3


def test_n07_planted_violation(tmp_path):
    _write(tmp_path, "scripts/oc_seat.py", "def ring_choice(record):\n    return ('end', '') if record['ring_mode'] == 'at_end' else ('now', '')\n")
    assert violations(tmp_path, "N7") == []
    _write(tmp_path, "scripts/oc_seat.py", "RING_LINE = re.compile(r'RING')\ndef ring_choice(txt):\n    return re.search('RING', txt)\n")
    assert len(violations(tmp_path, "N7")) >= 2


def test_n08_planted_violation(tmp_path):
    _write(tmp_path, "scripts/program_cards.py", "def surface_group(status):\n    return status\n")
    _write(tmp_path, "scripts/oc_carry_forward.py", "def carry():\n    return []\n")
    _write(tmp_path, "scripts/oc_engage.py", "def owed_question(c):\n    return None\n")
    assert violations(tmp_path, "N8") == []
    _write(tmp_path, "scripts/program_cards.py", "def _owed(v):\n    return v\n")
    _write(tmp_path, "scripts/oc_carry_forward.py", "SEAL_ONLY = re.compile(r'seal')\n")
    _write(tmp_path, "scripts/oc_engage.py", 'if item.startswith("Dan:"):\n    pass\n')
    assert len(violations(tmp_path, "N8")) == 3


def test_n09_planted_violation(tmp_path):
    _write(tmp_path, "scripts/oc_html.py", "def open_report():\n    return 'HTML report → [ap:REP001]'\n")
    assert violations(tmp_path, "N9") == []
    _write(tmp_path, "scripts/oc_html.py", "def read_head(note):\n    return re.search(r'HTML report →', note)\n")
    assert len(violations(tmp_path, "N9")) >= 2


def test_n10_planted_violation(tmp_path):
    _write(tmp_path, "scripts/conductor_bookkeeping.py", "def record_row():\n    return True\n")
    assert violations(tmp_path, "N10") == []
    _write(tmp_path, "scripts/conductor_bookkeeping.py", "assert note.count(search) == 1\n")
    assert violations(tmp_path, "N10")


def test_n11_planted_violation(tmp_path):
    _write(tmp_path, "scripts/engine/relay/store.py", "def save(store):\n    with store.write('relay') as tx:\n        tx.execute('SELECT 1')\n")
    assert violations(tmp_path, "N11") == []
    _write(
        tmp_path,
        "scripts/engine/relay/store.py",
        "def bad(store):\n    with store.write('prog') as tx:\n        tx.execute('SELECT json_extract(a, \"$.x\")')\n",
    )
    assert len(violations(tmp_path, "N11")) == 2


def test_n12_planted_violation(tmp_path):
    # Quarantined relay/migrate.py may reference legacy SeriesStore; live modules may NOT
    _write(tmp_path, "scripts/engine/relay/migrate.py", "# legacy migrator\nLEGACY = 'SeriesStore'\n")
    _write(tmp_path, "scripts/engine/switchboard/return_lanes.py", "def _series_state(s, *, store=None):\n    return {}\n")
    _write(tmp_path, "plugins/relay-leg-guard.ts", "export async function relayRoots() { return null }\n")
    assert violations(tmp_path, "N12") == []
    _write(tmp_path, "scripts/engine/switchboard/return_lanes.py", "from oc_relay import SeriesStore, owner_alive\n")
    _write(tmp_path, "scripts/conductor_bookkeeping.py", "from oc_relay import SeriesStore\n")
    _write(tmp_path, "scripts/oc_relay.py", "def process_start(pid): return None\nRUNNER_TOTAL_LINE = None\n")
    _write(tmp_path, "scripts/relay_piece_checks.py", "def parse_piece_check(line): return None\n")
    _write(tmp_path, "plugins/relay-leg-guard.ts", "const d = '.local/state/opencode-companion/relay'\nif (roots) for (const t of []) {}\n")
    assert len(violations(tmp_path, "N12")) >= 7


def test_n13_planted_violation(tmp_path):
    _write(tmp_path, "scripts/oc_seat.py", "def fork_wait():\n    return 4\n")
    _write(tmp_path, "transcription-pane/app_metadata.py", "def build_metadata():\n    return {}\n")
    assert violations(tmp_path, "N13") == []
    _write(tmp_path, "scripts/oc_seat.py", 'msg = "no RING line in its final message: this doorbell rings now"\n')
    _write(tmp_path, "transcription-pane/app_metadata.py", "FALLBACK_METADATA = {}\n")
    assert len(violations(tmp_path, "N13")) == 2


def test_n14_planted_violation(tmp_path):
    _write(tmp_path, "scripts/engine/prog/cards.py", "SQL = 'INSERT INTO prog_cards VALUES (?)'\n")
    assert violations(tmp_path, "N14") == []
    _write(tmp_path, "scripts/engine/prog/rows.py", "SQL = 'UPDATE prog_conductor_state SET x=1'\n")
    _write(tmp_path, "scripts/engine/seats/forks.py", "SQL = 'DELETE FROM seats_tenures'\n")
    assert len(violations(tmp_path, "N14")) == 2


# ---------------------------------------------------------------------------
# Real-repo checks (N1..N14 — RED on @230c89ff where pre-cutover code lives; GREEN after T3-P1..P9)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("guard_id", list(GUARDS.keys()))
def test_real_repo_guard_clean(guard_id):
    hits = violations(REPO, guard_id)
    assert hits == [], f"C23 guard {guard_id} found {len(hits)} violation(s) on repo:\n" + "\n".join(hits[:30])
