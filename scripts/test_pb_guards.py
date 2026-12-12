"""Immutable C23 planted-violation static/AST guards for Tail Packet 1 PB-P6 (AT-PB13).

Contract: LOCKED UnitBrief [ap:98DI74] rev 4 §6.4 Deletion Test & §5 AT-PB13.
Every scanner is proven to BITE on a planted violation in a temporary copy, then asserted
to return 0 violations on the real repository.

Strictly honors rev 4 Folds 3-8 + Grok A1:
- Forbids any `gpt_match` key in `config/prompt_rules.json` (and forbids `.toml` twins
  `config/providers.toml`, `config/transport_routes.toml`, `config/role_codes.toml`).
- Does NOT forbid `GPT_FAMILIES` or `GPT_MODEL_IDS` in `plugins/readable-prose.ts`
  (Tail Packet 2 AP-P4 / AT-AP14 owns their deletion and guard).
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import re

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent


# ------------------------------------------------------------------ scanner helpers (pure over any repo root)

def scan_deleted_and_forbidden_files(root: Path) -> list[str]:
    """§6.4 #1 & #2: deleted tt04/tt05 YAMLs and forbidden .toml twins."""
    banned = (
        "scripts/usage_db_tooltime_tt04.yaml",
        "scripts/usage_db_tooltime_tt05.yaml",
        "config/providers.toml",
        "config/transport_routes.toml",
        "config/role_codes.toml",
    )
    return [rel for rel in banned if (root / rel).exists()]


def scan_prompt_rules_no_gpt_match(root: Path) -> list[str]:
    """§6.4 #5 / rev 4 Fold 6 / Grok A1: config/prompt_rules.json must have NO gpt_match key."""
    path = root / "config" / "prompt_rules.json"
    if not path.is_file():
        return [f"{path.relative_to(root).as_posix()}: missing config/prompt_rules.json"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [f"config/prompt_rules.json: invalid JSON ({exc})"]
    found: list[str] = []

    def _walk(obj, prefix=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                here = f"{prefix}.{k}" if prefix else k
                if k == "gpt_match":
                    found.append(f"config/prompt_rules.json: forbidden key {here}")
                _walk(v, here)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                _walk(item, f"{prefix}[{idx}]")

    _walk(data)
    return found


def _top_level_assigned_names(tree: ast.Module) -> dict[str, ast.AST]:
    """Map top-level assigned variable name -> RHS AST node."""
    out: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    out[tgt.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            out[node.target.id] = node.value
    return out


def _is_literal_collection(node: ast.AST) -> bool:
    """True when node is a literal dict/tuple/list/set or frozenset({...}) / set({...})."""
    if isinstance(node, (ast.Dict, ast.Tuple, ast.List, ast.Set)):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("frozenset", "set", "tuple", "dict"):
        return all(_is_literal_collection(a) or isinstance(a, ast.Constant) for a in node.args)
    return False


def scan_hardcoded_provider_constants(root: Path) -> list[str]:
    """§6.4 #3: deleted hardcoded provider/family/pool constants & refusals.route_providers."""
    found: list[str] = []

    # 1. config/allocator-providers.json: refusals.route_providers retired.
    ap_path = root / "config" / "allocator-providers.json"
    if ap_path.is_file():
        try:
            ap_data = json.loads(ap_path.read_text(encoding="utf-8"))
            if isinstance(ap_data.get("refusals"), dict) and "route_providers" in ap_data["refusals"]:
                found.append("config/allocator-providers.json: refusals.route_providers still present")
        except ValueError as exc:
            found.append(f"config/allocator-providers.json: invalid JSON ({exc})")

    # 2. Hardcoded module-level provider/family/pool tables across Python modules.
    banned_tables = {
        "scripts/usage_db_report.py": ("ACCOUNT_PROVIDERS", "RATE_METERS"),
        "scripts/oc_posture.py": ("METER_FAMILIES", "CALL_FAMILIES", "PRIMARY_WINDOW", "PEAK_FAMILIES"),
        "scripts/oc_seat_posture.py": ("DEEPSEEK_POOLS", "FAMILY_WORDS"),
        "scripts/oc_running_accounts.py": ("PROVIDER_POOLS",),
        "scripts/oc_view_usage.py": ("FAMILY_NAMES",),
        "scripts/usage_db_sources.py": ("BILLED_PROVIDERS",),
        "scripts/usage_db_refusals.py": ("SINGLE_ACCOUNT",),
        "scripts/oc_subscriptions.py": ("PROVIDERS", "SOURCE", "ALLOWED_PROVIDER_DATA", "SWITCH_MODES", "UNSUPPORTED_SWITCH_REASONS"),
        "transcription-pane/pane_tokens.py": ("FAMILY_ORDER", "ACCOUNT_ORDER", "BURN_NAMES"),
    }
    for rel, names in banned_tables.items():
        path = root / rel
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assigns = _top_level_assigned_names(tree)
        for name in names:
            if name in assigns and _is_literal_collection(assigns[name]):
                found.append(f"{rel}: hardcoded literal {name}")

    # 3. Inline provider-name dict literals in scripts/usage_db_report.py (e.g. {"claude": "anthropic", "chatgpt": "openai", ...}).
    rep_path = root / "scripts" / "usage_db_report.py"
    if rep_path.is_file():
        tree = ast.parse(rep_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                pairs = {
                    k.value: v.value
                    for k, v in zip(node.keys, node.values)
                    if isinstance(k, ast.Constant) and isinstance(v, ast.Constant)
                    and isinstance(k.value, str) and isinstance(v.value, str)
                }
                if pairs.get("claude") == "anthropic" and pairs.get("chatgpt") == "openai":
                    found.append(f"scripts/usage_db_report.py:{node.lineno}: inline provider-name dict literal")

    # 4. Hardcoded SQL IN ('zai-coding-plan','kimi-code-plan-global') in scripts/oc_usage_db.py.
    udb_path = root / "scripts" / "oc_usage_db.py"
    if udb_path.is_file():
        text = udb_path.read_text(encoding="utf-8")
        if re.search(r"provider\s+IN\s*\(\s*['\"]zai-coding-plan['\"]", text, re.I):
            found.append("scripts/oc_usage_db.py: hardcoded single-account provider IN (...) SQL")

    return sorted(found)


def scan_usage_sql_and_prose_scrapers(root: Path) -> list[str]:
    """§6.4 #4: retired SQL LIKE/json_extract, window string slicing, PyYAML, oc_telemetry regexes."""
    found: list[str] = []

    def _str_literals(path: Path) -> list[tuple[int, str]]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        return [
            (n.lineno, n.value)
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        ]

    # 1. usage_db_sources.py: LIKE '%/agent-%' and LIKE 'tap:%'
    src_path = root / "scripts" / "usage_db_sources.py"
    if src_path.is_file():
        for lineno, text in _str_literals(src_path):
            if "%/agent-%" in text:
                found.append(f"scripts/usage_db_sources.py:{lineno}: retired LIKE '%/agent-%'")
            if "LIKE 'tap:%'" in text or 'LIKE "tap:%"' in text:
                found.append(f"scripts/usage_db_sources.py:{lineno}: retired LIKE 'tap:%'")

    # 2. oc_view_usage.py: json_extract(s.metadata, '$.launched_by')
    ovu_path = root / "scripts" / "oc_view_usage.py"
    if ovu_path.is_file():
        for lineno, text in _str_literals(ovu_path):
            if re.search(r"json_extract\s*\(\s*s\.metadata\s*,\s*['\"]\$\.launched_by['\"]\s*\)", text):
                found.append(f"scripts/oc_view_usage.py:{lineno}: retired json_extract(s.metadata, '$.launched_by')")

    # 3. usage_db_turns.py: json_extract(body, '$.stamp'|'$.recovery_id'), import yaml, TOOLTIME_RULES
    trn_path = root / "scripts" / "usage_db_turns.py"
    if trn_path.is_file():
        tree = ast.parse(trn_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(a.name == "yaml" for a in node.names):
                found.append(f"scripts/usage_db_turns.py:{node.lineno}: forbidden import yaml")
            if isinstance(node, ast.ImportFrom) and node.module == "yaml":
                found.append(f"scripts/usage_db_turns.py:{node.lineno}: forbidden from yaml import")
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if re.search(r"json_extract\s*\(\s*body\s*,\s*['\"]\$\.(?:stamp|recovery_id)['\"]\s*\)", node.value):
                    found.append(f"scripts/usage_db_turns.py:{node.lineno}: retired json_extract(body, ...)")
        assigns = _top_level_assigned_names(tree)
        if "TOOLTIME_RULES" in assigns:
            found.append("scripts/usage_db_turns.py: retired TOOLTIME_RULES YAML mapping")

    # 4. quota_readings window string slicing in usage_db_report, usage_db_quota, oc_posture, pane_tokens.
    for rel in (
        "scripts/usage_db_report.py",
        "scripts/usage_db_quota.py",
        "scripts/oc_posture.py",
        "transcription-pane/pane_tokens.py",
    ):
        path = root / rel
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                # window.startswith("balance:") or str(window).startswith("balance:")
                if (
                    node.func.attr == "startswith"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "balance:"
                ):
                    found.append(f"{rel}:{node.lineno}: retired startswith('balance:') window slicing")
                # window.split(":", 1)
                if (
                    node.func.attr == "split"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("window", "w")
                    and len(node.args) >= 2
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == ":"
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value == 1
                ):
                    found.append(f"{rel}:{node.lineno}: retired window.split(':', 1) slicing")
            # "month" in window.lower()
            if isinstance(node, ast.Compare) and isinstance(node.left, ast.Constant) and node.left.value == "month":
                for op, comp in zip(node.ops, node.comparators):
                    if (
                        isinstance(op, (ast.In, ast.NotIn))
                        and isinstance(comp, ast.Call)
                        and isinstance(comp.func, ast.Attribute)
                        and comp.func.attr == "lower"
                        and isinstance(comp.func.value, ast.Name)
                        and comp.func.value.id == "window"
                    ):
                        found.append(f"{rel}:{node.lineno}: retired 'month' in window.lower()")

    # 5. oc_telemetry.py: retired path regex literals.
    tel_path = root / "scripts" / "oc_telemetry.py"
    if tel_path.is_file():
        assigns = _top_level_assigned_names(ast.parse(tel_path.read_text(encoding="utf-8")))
        for rx_name in ("TEST_PATH_RX", "SCRATCH_PATH_RX", "PRODUCT_EXT_RX", "SHELL_PATH_TOKEN_RX"):
            if rx_name in assigns:
                found.append(f"scripts/oc_telemetry.py: retired regex {rx_name}")

    return sorted(found)


def scan_proxy_plugin_literals_and_scrapers(root: Path) -> list[str]:
    """§6.4 #5: retired proxy/plugin hardcoded literals & Python TS-source scrapers.
    Deliberately does NOT flag GPT_FAMILIES or GPT_MODEL_IDS in plugins/readable-prose.ts."""
    found: list[str] = []

    # 1. proxy/oc_payload_proxy.py
    proxy_path = root / "proxy" / "oc_payload_proxy.py"
    if proxy_path.is_file():
        tree = ast.parse(proxy_path.read_text(encoding="utf-8"))
        assigns = _top_level_assigned_names(tree)
        for name in ("ROUTES", "ROUTE_429_KIND", "ROUTE_ERROR_KIND", "PRIVATE_REQUEST_HEADERS"):
            if name in assigns and _is_literal_collection(assigns[name]):
                found.append(f"proxy/oc_payload_proxy.py: hardcoded literal {name}")
        if (
            "DEFAULT_UPSTREAM" in assigns
            and isinstance(assigns["DEFAULT_UPSTREAM"], ast.Constant)
            and assigns["DEFAULT_UPSTREAM"].value == "https://api.anthropic.com"
        ):
            found.append("proxy/oc_payload_proxy.py: hardcoded literal DEFAULT_UPSTREAM")
        if "RETRY_DEFAULTS" in assigns and isinstance(assigns["RETRY_DEFAULTS"], ast.Dict):
            keys = {
                k.value for k in assigns["RETRY_DEFAULTS"].keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            if keys & {"route_max_retries", "route_retry_budget_s"}:
                found.append("proxy/oc_payload_proxy.py: hardcoded RETRY_DEFAULTS route dicts")
        if "FEATURES" in assigns and isinstance(assigns["FEATURES"], ast.Dict):
            keys = {
                k.value for k in assigns["FEATURES"].keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            for retired in ("manager_agents", "conductor_agents"):
                if retired in keys:
                    found.append(f"proxy/oc_payload_proxy.py: FEATURES carries retired {retired}")

    # 2. proxy/stream_observation.py
    so_path = root / "proxy" / "stream_observation.py"
    if so_path.is_file():
        tree = ast.parse(so_path.read_text(encoding="utf-8"))
        assigns = _top_level_assigned_names(tree)
        if "OBSERVE_HEADERS" in assigns and isinstance(assigns["OBSERVE_HEADERS"], (ast.Set, ast.SetComp)):
            found.append("proxy/stream_observation.py: hardcoded OBSERVE_HEADERS literal")
        if (
            "KEEP_HEADERS" in assigns
            and isinstance(assigns["KEEP_HEADERS"], ast.Call)
            and isinstance(assigns["KEEP_HEADERS"].func, ast.Attribute)
            and assigns["KEEP_HEADERS"].func.attr == "compile"
            and assigns["KEEP_HEADERS"].args
            and isinstance(assigns["KEEP_HEADERS"].args[0], ast.Constant)
            and isinstance(assigns["KEEP_HEADERS"].args[0].value, str)
            and "x-ratelimit-" in assigns["KEEP_HEADERS"].args[0].value
        ):
            found.append("proxy/stream_observation.py: hardcoded KEEP_HEADERS regex")
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "responses_route":
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant) and sub.value == "/openai/v1/responses":
                        found.append(f"proxy/stream_observation.py:{sub.lineno}: hardcoded /openai/v1/responses literal")

    # 3. TS plugins (NOTE: GPT_FAMILIES & GPT_MODEL_IDS in readable-prose.ts are intentionally ALLOWED until AP-P4!)
    ts_checks = [
        ("plugins/anthropic-cache-role.ts", r"\bPROXY_AGENT_HEADER\b|['\"]x-oc-agent['\"]", "retired PROXY_AGENT_HEADER / x-oc-agent"),
        ("plugins/billing-identity.ts", r"\bconst\s+PROVIDERS\s*=\s*\[", "hardcoded PROVIDERS array"),
        ("plugins/context-status.ts", r"//\s*<context-profiles>|\bconst\s+CONTEXT_PROFILE_DATA\s*=\s*\[", "inline CONTEXT_PROFILE_DATA block"),
        ("plugins/relay-leg-guard.ts", r"\bconst\s+(?:LEG_ROWS|AUDIT_ROWS)\s*=\s*new\s+Set\s*\(|/\^restart_", "hardcoded LEG_ROWS/AUDIT_ROWS or /^restart_/ heuristic"),
        ("plugins/retired-conductor-guard.ts", r"\bexport\s+const\s+MUTATING_VERBS\b[^;]*new\s+Set\s*\(|\bconst\s+PROGRAM_RE\s*=\s*/", "hardcoded MUTATING_VERBS/PROGRAM_RE literal"),
        ("plugins/command-memory-cap.ts", r"\bconst\s+INSTALL\s*=\s*['\"]/usr/local/lib/oc-memory-cap['\"]|\bconst\s+NATIVE_NAMES\s*=\s*new\s+Set\s*\(", "hardcoded INSTALL/NATIVE_NAMES literal"),
        ("plugins/readable-prose.ts", r"(?m)^export\s+const\s+READABLE_PROSE_(?:RULE|REMINDER)\s*=\s*['\"]", "inline READABLE_PROSE_RULE/REMINDER literal"),
    ]
    for rel, pattern, label in ts_checks:
        path = root / rel
        if path.is_file() and re.search(pattern, path.read_text(encoding="utf-8")):
            found.append(f"{rel}: {label}")

    # 4. Python TS/proxy scrapers
    oc_common_path = root / "scripts" / "oc_common.py"
    if oc_common_path.is_file() and "<context-profiles>" in oc_common_path.read_text(encoding="utf-8"):
        found.append("scripts/oc_common.py: retired <context-profiles> regex scraper")

    pchk_path = root / "scripts" / "oc_provider_check.py"
    if pchk_path.is_file():
        text = pchk_path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        assigns = _top_level_assigned_names(tree)
        if "DIRECT_ON_PURPOSE" in assigns and _is_literal_collection(assigns["DIRECT_ON_PURPOSE"]):
            found.append("scripts/oc_provider_check.py: retired DIRECT_ON_PURPOSE dict")
        if "ast.parse" in text and "oc_payload_proxy.py" in text:
            found.append("scripts/oc_provider_check.py: retired AST proxy scraper")
        if "<context-profiles>" in text:
            found.append("scripts/oc_provider_check.py: retired <context-profiles> scraper")

    probe_path = root / "scripts" / "oc_prose_probe.py"
    if probe_path.is_file():
        text = probe_path.read_text(encoding="utf-8")
        if "export const" in text and "readable-prose.ts" in text:
            found.append("scripts/oc_prose_probe.py: retired export const regex scraper")

    return sorted(found)


# ------------------------------------------------------------------ C23 planted-violation + real-repo tests

def test_at_pb13_deleted_and_forbidden_files_guard(tmp_path):
    """AT-PB13: deleted tt04/tt05 YAMLs and forbidden .toml twins bite when planted, 0 on real repo."""
    (tmp_path / "scripts").mkdir(parents=True)
    (tmp_path / "config").mkdir(parents=True)
    assert scan_deleted_and_forbidden_files(tmp_path) == []
    for rel in (
        "scripts/usage_db_tooltime_tt04.yaml",
        "scripts/usage_db_tooltime_tt05.yaml",
        "config/providers.toml",
        "config/transport_routes.toml",
        "config/role_codes.toml",
    ):
        (tmp_path / rel).write_text("# planted\n", encoding="utf-8")
    assert len(scan_deleted_and_forbidden_files(tmp_path)) == 5
    assert scan_deleted_and_forbidden_files(REPO) == []


def test_at_pb13_prompt_rules_forbids_gpt_match_and_allows_readable_prose_gpt_lists(tmp_path):
    """AT-PB13 (rev 4 Fold 6 / Grok A1): gpt_match in config/prompt_rules.json bites when planted;
    GPT_FAMILIES / GPT_MODEL_IDS in plugins/readable-prose.ts are explicitly NOT forbidden."""
    (tmp_path / "config").mkdir(parents=True)
    (tmp_path / "plugins").mkdir(parents=True)
    pr = tmp_path / "config" / "prompt_rules.json"
    pr.write_text(
        json.dumps({"schema": "prompt-rules/1", "readable_prose": {"rule": "r", "reminder": "m"}}),
        encoding="utf-8",
    )
    assert scan_prompt_rules_no_gpt_match(tmp_path) == []

    # Planting gpt_match (nested or top-level) MUST bite.
    pr.write_text(
        json.dumps({"schema": "prompt-rules/1", "readable_prose": {"rule": "r", "reminder": "m", "gpt_match": ["gpt"]}}),
        encoding="utf-8",
    )
    assert scan_prompt_rules_no_gpt_match(tmp_path) == ["config/prompt_rules.json: forbidden key readable_prose.gpt_match"]

    # Planting inline GPT_FAMILIES / GPT_MODEL_IDS in plugins/readable-prose.ts MUST produce 0 violations (AP-P4 owns deletion).
    (tmp_path / "plugins" / "readable-prose.ts").write_text(
        'import { loadPromptRules } from "./companion-schema.ts"\n'
        'export const GPT_FAMILIES = new Set(["gpt"])\n'
        'export const GPT_MODEL_IDS = new Set(["gpt-6.2-sol"])\n',
        encoding="utf-8",
    )
    assert scan_proxy_plugin_literals_and_scrapers(tmp_path) == []

    # Real repo must pass with 0 violations.
    assert scan_prompt_rules_no_gpt_match(REPO) == []


def test_at_pb13_hardcoded_provider_constants_guard(tmp_path):
    """AT-PB13: every §6.4 #3 hardcoded provider/family/pool table bites when planted, 0 on real repo."""
    (tmp_path / "config").mkdir(parents=True)
    (tmp_path / "scripts").mkdir(parents=True)
    (tmp_path / "transcription-pane").mkdir(parents=True)
    assert scan_hardcoded_provider_constants(tmp_path) == []

    (tmp_path / "config" / "allocator-providers.json").write_text(
        json.dumps({"refusals": {"route_providers": {"go": "opencode-go"}}}), encoding="utf-8"
    )
    (tmp_path / "scripts" / "usage_db_report.py").write_text(
        'ACCOUNT_PROVIDERS = {"claude": "anthropic"}\n'
        'RATE_METERS = {"anthropic": ("claude", "weekly")}\n'
        'def f():\n    return {"claude": "anthropic", "chatgpt": "openai"}\n',
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "oc_posture.py").write_text(
        'METER_FAMILIES = {"claude": "claude"}\nCALL_FAMILIES = {"anthropic": "claude"}\n'
        'PRIMARY_WINDOW = {"claude": "weekly"}\nPEAK_FAMILIES = {"glm", "go"}\n',
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "oc_seat_posture.py").write_text(
        'DEEPSEEK_POOLS = frozenset(("go",))\nFAMILY_WORDS = {"gpt": "chatgpt"}\n', encoding="utf-8"
    )
    (tmp_path / "scripts" / "oc_running_accounts.py").write_text(
        'PROVIDER_POOLS = {"xai": (None, "grok")}\n', encoding="utf-8"
    )
    (tmp_path / "scripts" / "oc_view_usage.py").write_text('FAMILY_NAMES = {"go": "Go"}\n', encoding="utf-8")
    (tmp_path / "scripts" / "usage_db_sources.py").write_text('BILLED_PROVIDERS = ("openai",)\n', encoding="utf-8")
    (tmp_path / "scripts" / "usage_db_refusals.py").write_text('SINGLE_ACCOUNT = {"zai-coding-plan": "main"}\n', encoding="utf-8")
    (tmp_path / "scripts" / "oc_subscriptions.py").write_text(
        'PROVIDERS = ("claude",)\nSOURCE = {"claude": "x"}\nALLOWED_PROVIDER_DATA = {"claude": {"a"}}\n'
        'SWITCH_MODES = {"claude": ("new_work",)}\nUNSUPPORTED_SWITCH_REASONS = {"grok": "x"}\n',
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "oc_usage_db.py").write_text(
        'SQL = "UPDATE calls SET billing_account=\'main\' WHERE provider IN (\'zai-coding-plan\',\'kimi-code-plan-global\')"\n',
        encoding="utf-8",
    )
    (tmp_path / "transcription-pane" / "pane_tokens.py").write_text(
        'FAMILY_ORDER = ("claude",)\nACCOUNT_ORDER = ("personal",)\nBURN_NAMES = {"go": "Go"}\n', encoding="utf-8"
    )

    planted = scan_hardcoded_provider_constants(tmp_path)
    assert len(planted) >= 20, f"expected all planted §6.4 #3 violations to bite, got {planted}"
    assert scan_hardcoded_provider_constants(REPO) == []


def test_at_pb13_usage_sql_and_prose_scrapers_guard(tmp_path):
    """AT-PB13: every §6.4 #4 retired SQL LIKE/json_extract/window-slice/PyYAML/telemetry regex
    bites when planted, 0 on real repo."""
    (tmp_path / "scripts").mkdir(parents=True)
    (tmp_path / "transcription-pane").mkdir(parents=True)
    assert scan_usage_sql_and_prose_scrapers(tmp_path) == []

    (tmp_path / "scripts" / "usage_db_sources.py").write_text(
        'Q1 = "SELECT * FROM sessions WHERE id LIKE \'%/agent-%\'"\n'
        'Q2 = "SELECT * FROM tap_observations WHERE matched_call LIKE \'tap:%\'"\n',
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "oc_view_usage.py").write_text(
        'Q = "SELECT json_extract(s.metadata, \'$.launched_by\') FROM sessions s"\n', encoding="utf-8"
    )
    (tmp_path / "scripts" / "usage_db_turns.py").write_text(
        'import yaml\nTOOLTIME_RULES = {"tt0.5": "x.yaml"}\n'
        'Q = "SELECT json_extract(body, \'$.stamp\'), json_extract(body, \'$.recovery_id\') FROM receipts"\n',
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "usage_db_report.py").write_text(
        'def f(window):\n    return window.startswith("balance:"), window.split(":", 1), "month" in window.lower()\n',
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "oc_telemetry.py").write_text(
        'import re\nTEST_PATH_RX = re.compile("a")\nSCRATCH_PATH_RX = re.compile("b")\n'
        'PRODUCT_EXT_RX = re.compile("c")\nSHELL_PATH_TOKEN_RX = re.compile("d")\n',
        encoding="utf-8",
    )

    planted = scan_usage_sql_and_prose_scrapers(tmp_path)
    assert len(planted) >= 13, f"expected all planted §6.4 #4 violations to bite, got {planted}"
    assert scan_usage_sql_and_prose_scrapers(REPO) == []


def test_at_pb13_proxy_plugin_literals_and_scrapers_guard(tmp_path):
    """AT-PB13: every §6.4 #5 retired proxy/plugin literal and Python scraper bites when planted,
    0 on real repo."""
    for d in ("proxy", "plugins", "scripts"):
        (tmp_path / d).mkdir(parents=True)
    assert scan_proxy_plugin_literals_and_scrapers(tmp_path) == []

    (tmp_path / "proxy" / "oc_payload_proxy.py").write_text(
        'ROUTES = {"anthropic": "https://api.anthropic.com"}\n'
        'DEFAULT_UPSTREAM = "https://api.anthropic.com"\n'
        'RETRY_DEFAULTS = {"route_max_retries": {"kimi": 5}, "route_retry_budget_s": {"go": 150.0}}\n'
        'ROUTE_429_KIND = {"kimi": None}\n'
        'ROUTE_ERROR_KIND = {"go": None}\n'
        'PRIVATE_REQUEST_HEADERS = {"x-oc-agent"}\n'
        'FEATURES = {"manager_agents": ["manager"], "conductor_agents": ["conductor"]}\n',
        encoding="utf-8",
    )
    (tmp_path / "proxy" / "stream_observation.py").write_text(
        'import re\nOBSERVE_HEADERS = {"x-oc-observe-schema"}\n'
        'KEEP_HEADERS = re.compile(r"^(x-ratelimit-)")\n'
        'def responses_route(r, p): return p.startswith("/openai/v1/responses")\n',
        encoding="utf-8",
    )
    (tmp_path / "plugins" / "anthropic-cache-role.ts").write_text('export const PROXY_AGENT_HEADER = "x-oc-agent"\n', encoding="utf-8")
    (tmp_path / "plugins" / "billing-identity.ts").write_text('const PROVIDERS = ["openai"]\n', encoding="utf-8")
    (tmp_path / "plugins" / "context-status.ts").write_text('// <context-profiles>\nconst CONTEXT_PROFILE_DATA = []\n', encoding="utf-8")
    (tmp_path / "plugins" / "relay-leg-guard.ts").write_text('const LEG_ROWS = new Set(["IMPL.primary"])\n', encoding="utf-8")
    (tmp_path / "plugins" / "retired-conductor-guard.ts").write_text('export const MUTATING_VERBS = { node: new Set(["edit"]) }\n', encoding="utf-8")
    (tmp_path / "plugins" / "command-memory-cap.ts").write_text('const INSTALL = "/usr/local/lib/oc-memory-cap"\n', encoding="utf-8")
    (tmp_path / "plugins" / "readable-prose.ts").write_text('export const READABLE_PROSE_RULE = "rule"\n', encoding="utf-8")
    (tmp_path / "scripts" / "oc_common.py").write_text('X = "// <context-profiles>"\n', encoding="utf-8")
    (tmp_path / "scripts" / "oc_provider_check.py").write_text(
        'import ast\nDIRECT_ON_PURPOSE = {"xai": "direct"}\nX = "oc_payload_proxy.py"\nY = "<context-profiles>"\nast.parse("")\n',
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "oc_prose_probe.py").write_text(
        'P = "plugins/readable-prose.ts"\nR = "export const "\n', encoding="utf-8"
    )

    planted = scan_proxy_plugin_literals_and_scrapers(tmp_path)
    assert len(planted) >= 22, f"expected all planted §6.4 #5 violations to bite, got {planted}"
    assert scan_proxy_plugin_literals_and_scrapers(REPO) == []
