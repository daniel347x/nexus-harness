"""Immutable acceptance tests for Tail Packet 1 PB-P2 (AT-PB04 & posture/allocator consumers).

Contract: LOCKED UnitBrief [ap:98DI74] rev 4 (Provider & Billing Family: H06-H10 consumers).
- AT-PB04: Preserved deliberate policies (Neon background exclusion, rules.no_chinese,
  oc_allocator_compile cash-route filtering, peak_families == {"glm", "go"}, LIST_PRICES
  never consulted by oc_seat_posture.step_down) and config/opencode.json parity via
  transport_routes.check_opencode_config_parity.
- Consumer cutovers across oc_posture, oc_seat_posture, oc_view_usage, allocator_status,
  engine.room, engine.switchboard.admission, oc_seat, oc_relay, oc_view_research.
"""
from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
import sqlite3
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

OPENCODE_JSON = REPO / "config" / "opencode.json"


def _parity_failed(check_fn, path: Path) -> bool:
    """Interpret parity check whether it raises or returns error list / {ok: False}."""
    try:
        res = check_fn(path)
    except Exception:
        return True
    if res is None or res is True:
        return False
    if res is False:
        return True
    if isinstance(res, dict):
        if "ok" in res:
            return not bool(res["ok"])
        if "errors" in res:
            return bool(res["errors"])
    if isinstance(res, (list, tuple, set)):
        return len(res) > 0
    return False


def test_at_pb04_opencode_config_parity_and_direct_on_purpose(tmp_path):
    """AT-PB04: check_opencode_config_parity passes on live config/opencode.json (incl.
    moonshotai, xai direct_on_purpose=true, unprefixed Anthropic /v1) and rejects drift."""
    import transport_routes as tr

    tr.load_routes.cache_clear()
    assert not _parity_failed(tr.check_opencode_config_parity, OPENCODE_JSON), (
        "live config/opencode.json must pass check_opencode_config_parity"
    )

    assert tr.route_for_path("/moonshotai/v1/chat/completions") == (
        "moonshotai",
        "https://api.moonshot.ai",
        "/v1/chat/completions",
    )
    assert tr.route_for_path("/v1/messages") == (
        "anthropic",
        "https://api.anthropic.com",
        "/v1/messages",
    )
    assert tr.direct_on_purpose_map() == {
        "xai": "direct on purpose: a used-up Grok pool must reach the Sol fallback at once"
    }

    live = json.loads(OPENCODE_JSON.read_text(encoding="utf-8"))

    # Bad timeout must fail parity.
    bad_timeout = copy.deepcopy(live)
    bad_timeout["providers"]["opencode-go"]["settings"]["headerTimeout"] = 1234
    p_timeout = tmp_path / "opencode_bad_timeout.json"
    p_timeout.write_text(json.dumps(bad_timeout), encoding="utf-8")
    assert _parity_failed(tr.check_opencode_config_parity, p_timeout), "wrong headerTimeout must fail parity"

    # Unknown proxy route prefix must fail parity.
    bad_prefix = copy.deepcopy(live)
    bad_prefix["providers"]["opencode-go"]["settings"]["baseURL"] = "http://127.0.0.1:4097/unknown-prefix/v1"
    p_prefix = tmp_path / "opencode_bad_prefix.json"
    p_prefix.write_text(json.dumps(bad_prefix), encoding="utf-8")
    assert _parity_failed(tr.check_opencode_config_parity, p_prefix), "unknown proxy prefix must fail parity"

    # Omitted baseURL on a non-direct_on_purpose provider must fail parity.
    bad_direct = copy.deepcopy(live)
    bad_direct["providers"]["opencode-go"]["settings"].pop("baseURL", None)
    p_direct = tmp_path / "opencode_bad_direct.json"
    p_direct.write_text(json.dumps(bad_direct), encoding="utf-8")
    assert _parity_failed(tr.check_opencode_config_parity, p_direct), (
        "omitted baseURL on non-direct_on_purpose provider must fail parity"
    )


def test_at_pb04_preserved_deliberate_policies():
    """AT-PB04: Policies 1-4 preserved: Neon background exclusion, rules.no_chinese,
    oc_allocator_compile cash_routes, peak_families == {'glm', 'go'}, LIST_PRICES never
    consulted by oc_seat_posture.step_down."""
    import allocator_providers as ap
    import background_seat_policy as bsp
    import oc_allocator_compile as oac
    import oc_seat_posture as osp
    import oc_view_research as ovr

    # Policy 1: Neon background/standing exclusion untouched.
    with pytest.raises(ValueError, match="Neon is forbidden"):
        bsp.check_launch(model="antigravity/gemini-4-neon", standing_role="allocator")
    with pytest.raises(ValueError, match="Neon is forbidden"):
        # Dan L1 [ap:3GYGDH] lifted ANALYST.tower on main; MGR_TOOL stays forbidden as background work.
        bsp.check_launch(model="antigravity/gemini-4-neon", row="MGR_TOOL")
    # Ordinary program worker on Neon stays permitted.
    bsp.check_launch(model="antigravity/gemini-4-neon", row="IMPL.primary")

    # Policy 2: rules.no_chinese unchanged and company_facing preserved.
    assert ap.load_provider_data()["rules"]["no_chinese"] == [
        "deepseek",
        "glm",
        "kimi",
        "qwen",
        "mimo",
        "minimax",
        "stepfun",
        "hunyuan",
    ]
    assert callable(ovr.company_facing)

    # Policy 3: oc_allocator_compile cash-route admission untouched.
    ladders = {"helpers": {"preferred": ["ds41go-flash"], "acceptable": ["ds41-flash"], "last_resort": []}}
    no_cash = oac.ladder_policy({"seat_ladders": ladders, "rules": {}, "pools": {"openrouter_dollars_a_day": 20}})
    assert no_cash["cash_routes"] == frozenset()
    zero_budget = oac.ladder_policy(
        {"seat_ladders": ladders, "rules": {"cash_routes": ["ds41-flash"]}, "pools": {"openrouter_dollars_a_day": 0}}
    )
    assert zero_budget["cash_routes"] == frozenset()
    open_cash = oac.ladder_policy(
        {"seat_ladders": ladders, "rules": {"cash_routes": ["ds41-flash"]}, "pools": {"openrouter_dollars_a_day": 20}}
    )
    assert "ds41-flash" in open_cash["cash_routes"]

    # Peak families == {"glm", "go"}.
    assert ap.peak_families() == frozenset({"glm", "go"})

    # Policy 4: usage_db_prices.LIST_PRICES is never imported or consulted by oc_seat_posture.step_down.
    osp_source = (SCRIPTS / "oc_seat_posture.py").read_text(encoding="utf-8")
    assert "usage_db_prices" not in osp_source and "LIST_PRICES" not in osp_source
    # Exercise step_down directly without touching usage_db_prices.
    result = osp.step_down(
        "helpers",
        ladders={"helpers": {"preferred": ["ds41go-flash", "ds41ollama-flash"], "acceptable": [], "last_resort": []}},
        bands={"go": "wall", "ollama": "cold"},
        closed=frozenset(),
    )
    assert result is not None
    assert result[0] in ("ds41ollama-flash", "quick-ds41ollama-flash")


def test_at_pb04_pb_p2_consumers_use_allocator_providers_and_typed_launched_by(tmp_path):
    """PB-P2 consumers derive family/pool maps from allocator_providers (no hardcoded tables)
    and oc_view_usage.forklift_programs uses typed sessions.launched_by."""
    import allocator_providers as ap
    import allocator_status as astat
    import oc_seat_posture as osp
    import oc_view_usage as ovu

    # Deleted module-level hardcoded tables in PB-P2 consumer modules.
    forbidden_assigns = {
        "oc_posture.py": {"METER_FAMILIES", "CALL_FAMILIES", "PRIMARY_WINDOW", "PEAK_FAMILIES"},
        "oc_seat_posture.py": {"DEEPSEEK_POOLS", "FAMILY_WORDS"},
        "oc_view_usage.py": {"FAMILY_NAMES"},
    }
    for fname, banned in forbidden_assigns.items():
        tree = ast.parse((SCRIPTS / fname).read_text(encoding="utf-8"))
        top_names = set()
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        top_names.add(tgt.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                top_names.add(node.target.id)
        overlap = banned & top_names
        assert not overlap, f"{fname} still defines retired module constants: {sorted(overlap)}"

    # oc_seat_posture.call_families matches allocator_providers.call_families().
    assert osp.call_families() == ap.call_families()

    # allocator_status._call_pool resolves all coding plans (incl. ollama-cloud, commandcode, opendesign).
    accounts = [
        {"id": "ollama:main", "provider": "ollama", "provider_data": {}},
        {"id": "commandcode:main", "provider": "commandcode", "provider_data": {}},
        {"id": "opendesign:main", "provider": "opendesign", "provider_data": {}},
        {"id": "opencode-go:go", "provider": "opencode-go", "provider_data": {}},
    ]
    assert astat._call_pool({"provider": "ollama-cloud", "billing_account": "main"}, accounts) == "ollama:main"
    assert astat._call_pool({"provider": "commandcode", "billing_account": "main"}, accounts) == "commandcode:main"
    assert astat._call_pool({"provider": "opendesign", "billing_account": "main"}, accounts) == "opendesign:main"
    assert astat._call_pool({"provider": "opencode-go", "billing_account": "go"}, accounts) == "opencode-go:go"

    # oc_view_usage.forklift_programs reads promoted sessions.launched_by (zero json_extract on metadata).
    ovu_src = (SCRIPTS / "oc_view_usage.py").read_text(encoding="utf-8")
    assert "json_extract(s.metadata" not in ovu_src.replace(" ", "")
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE programs(id TEXT PRIMARY KEY, name TEXT, kind TEXT, attribution TEXT)"
    )
    db.execute(
        "CREATE TABLE sessions("
        "id TEXT PRIMARY KEY, program_root TEXT, stamp_program TEXT, seat_role TEXT, "
        "first_call REAL, conductor_number INTEGER, stamp_launcher TEXT, metadata TEXT, launched_by TEXT)"
    )
    db.execute("INSERT INTO programs VALUES ('[ap:PRG123]', 'Prog', 'program', 'stamp')")
    # metadata deliberately lacks launched_by; only typed sessions.launched_by holds it!
    db.execute(
        "INSERT INTO sessions VALUES "
        "('ses_c1', '[ap:PRG123]', '[ap:PRG123]', 'Conductor', 1700000000.0, 1, 'oc_launch', '{}', 'ses_fork_99')"
    )
    assert ovu.forklift_programs(db, {"ses_fork_99"}) == {"ses_fork_99": "[ap:PRG123]"}
    db.close()
