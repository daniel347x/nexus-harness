"""Immutable acceptance tests for Tail Packet 1 PB-P3b (AT-PB03, AT-PB06 pane_tokens, AT-PB07, AT-PB08).

Contract: LOCKED UnitBrief [ap:98DI74] rev 4 §2 & §5:
- AT-PB03: 11-provider account filter proof (opencode-go:go, opencode-go:main, ollama:main,
  ollama-cloud:main, commandcode:main, opendesign:main, zai:main, zai-coding-plan:main,
  claude:personal, chatgpt:work, grok:main, openrouter:main, neon:host).
- AT-PB06 (PB-P3b): pane_tokens uses typed quota_readings columns + allocator_providers order.
- AT-PB07 (rev 4 Folds 1 & 2, C4): W6-Host-Store direct promoted receipts columns (zero json_extract)
  + wording_kind prose-only retirement on engine.sqlite3:msg_counters.cutover_flipped_at in
  production units (epoch seconds in msg_counters.value vs epoch milliseconds in fact t["at"]).
- AT-PB08 (PB-Q3 dropped): config/tool_taxonomy.toml (tt0.6, zero cli_event_classes, zero PyYAML,
  tt04/tt05 YAML deleted) & config/repo_path_kinds.toml driving oc_telemetry.path_kind.
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tomllib

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _iso_utc(epoch_s: float) -> str:
    return datetime.fromtimestamp(epoch_s, timezone.utc).isoformat().replace("+00:00", "Z")


def test_at_pb03_eleven_provider_account_filter_and_make_report(tmp_path):
    """AT-PB03: parse_account_filter and usage_db_report.make_report(--account ...) resolve all
    13 filter specs across all 11 non-ledger providers to exact matching calls (never 0 rows)."""
    import allocator_providers as ap
    import usage_db_report as report
    import usage_db_store as store

    db_path = tmp_path / "report_accounts.sqlite"
    t0 = 1_797_000_000.0
    planted_calls = [
        ("c_go_go", "opencode-go", "deepseek-v4.1-flash", "go", "credential_key"),
        ("c_go_main", "opencode-go", "deepseek-v4.1-flash", "main", "single_account"),
        ("c_oll", "ollama-cloud", "deepseek-v4.1-flash", "main", "single_account"),
        ("c_cmd", "commandcode", "deepseek/deepseek-v4.1-flash", "main", "single_account"),
        ("c_od", "opendesign", "deepseek-v4.1-flash", "main", "single_account"),
        ("c_zai", "zai-coding-plan", "glm-5.3", "main", "single_account"),
        ("c_claude", "anthropic", "claude-opus-5-5", "personal", "multi_login"),
        ("c_chatgpt", "openai", "gpt-6.2-sol", "work", "multi_login"),
        ("c_grok", "xai", "grok-4.7", "main", "credential_key"),
        ("c_or", "openrouter", "deepseek/deepseek-v4.1-flash-1017", "main", "credential_key"),
        ("c_neon", "antigravity", "gemini-4-neon", "host", "multi_login"),
    ]

    with store.connect(db_path) as db:
        store.migrate_v6(db)
        db.execute("INSERT INTO programs(id, name, kind, attribution) VALUES ('[ap:FLT001]', 'Filter', 'program', 'stamp')")
        db.execute(
            "INSERT INTO sessions(id, backend, program_root, seat_role, first_call, last_call, call_count) "
            "VALUES ('ses_flt', 'opencode', '[ap:FLT001]', 'implementer', ?, ?, ?)",
            (t0, t0 + 100, len(planted_calls)),
        )
        for idx, (cid, prov, model, label, kind) in enumerate(planted_calls):
            db.execute(
                "INSERT INTO calls("
                "id, session_id, timestamp, provider, model, input_uncached, cache_read, cache_write, "
                "output, reasoning, context_tokens, source, billing_account, billing_provider, "
                "billing_account_label, billing_account_kind, usage_known, api_proxy_usd"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cid, "ses_flt", t0 + idx, prov, model,
                    100, 200, 0, 50, 0, 300, "opencode", label, prov, label, kind, 1, 0.10,
                ),
            )
        db.commit()

        expected_filters = [
            ("opencode-go:go", "opencode-go", "go"),
            ("opencode-go:main", "opencode-go", "main"),
            ("ollama:main", "ollama-cloud", "main"),
            ("ollama-cloud:main", "ollama-cloud", "main"),
            ("commandcode:main", "commandcode", "main"),
            ("opendesign:main", "opendesign", "main"),
            ("zai:main", "zai-coding-plan", "main"),
            ("zai-coding-plan:main", "zai-coding-plan", "main"),
            ("claude:personal", "anthropic", "personal"),
            ("chatgpt:work", "openai", "work"),
            ("grok:main", "xai", "main"),
            ("openrouter:main", "openrouter", "main"),
            ("neon:host", "antigravity", "host"),
        ]
        for spec, exp_prov, exp_label in expected_filters:
            assert ap.parse_account_filter(spec) == [
                ("billing_provider", exp_prov),
                ("billing_account_label", exp_label),
            ], f"parse_account_filter({spec!r}) mismatch"
            rep = report.make_report(db, t0 - 60, t0 + 3600, account=spec)
            assert rep["total"].get("round_trips") == 1, (
                f"make_report(account={spec!r}) expected 1 call, got {rep['total']}"
            )
            assert len(rep["matrix"]) == 1 and rep["matrix"][0]["provider"] == exp_prov


def test_at_pb06_pane_tokens_typed_quota_and_allocator_order(tmp_path):
    """AT-PB06 (PB-P3b): pane_tokens deletes FAMILY_ORDER/ACCOUNT_ORDER/BURN_NAMES and reads
    typed quota_readings columns (meter_kind, rollup_kind, parent_window) without window slicing."""
    pane_dir = REPO / "transcription-pane"
    if str(pane_dir) not in sys.path:
        sys.path.insert(0, str(pane_dir))

    import oc_posture
    import pane_tokens
    import usage_db_store as store

    # Verify hardcoded module constants are deleted from pane_tokens.py.
    tree = ast.parse((pane_dir / "pane_tokens.py").read_text(encoding="utf-8"))
    top_names = {
        tgt.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for tgt in node.targets
        if isinstance(tgt, ast.Name)
    }
    assert not ({"FAMILY_ORDER", "ACCOUNT_ORDER", "BURN_NAMES"} & top_names), (
        "pane_tokens.py must delete FAMILY_ORDER, ACCOUNT_ORDER, and BURN_NAMES"
    )

    db_path = tmp_path / "pane_tokens.sqlite"
    t0 = 1_797_000_000.0
    with store.connect(db_path) as db:
        store.migrate_v6(db)
        # Note: window names deliberately do NOT rely on string slicing — typed columns are authoritative!
        db.executemany(
            "INSERT INTO quota_readings("
            "id, sampled_at, observed_at, provider, account, window, unit, used, limit_value, "
            "remaining, used_percent, resets_at, age_seconds, status, source, raw, "
            "meter_kind, window_kind, parent_window, rollup_kind, window_scope_model, budget_period_kind"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("pt_w1", t0, t0, "kimi", "main", "monthly", "percent", 10.0, 100.0, 90.0, 10.0,
                 t0 + 864000, 0.0, "ok", "oc.sh usage --json", json.dumps({"window": {"label": "monthly", "seconds": 2592000}}),
                 "window", "monthly", None, "general", None, "monthly"),
                ("pt_w2", t0 + 60, t0 + 60, "kimi", "main", "monthly", "percent", 12.0, 100.0, 88.0, 12.0,
                 t0 + 864000, 0.0, "ok", "oc.sh usage --json", json.dumps({"window": {"label": "monthly", "seconds": 2592000}}),
                 "window", "monthly", None, "general", None, "monthly"),
                # product_alias window whose parent_window is 'monthly' — must be skipped as duplicate of parent.
                ("pt_prod", t0 + 60, t0 + 60, "kimi", "main", "monthly:code", "percent", 12.0, 100.0, 88.0, 12.0,
                 t0 + 864000, 0.0, "ok", "oc.sh usage --json", json.dumps({"window": {"label": "code", "scope": "product"}}),
                 "window", "monthly", "monthly", "product_alias", None, "monthly"),
                # Balance meter identified via meter_kind='balance'.
                ("pt_bal", t0, t0, "openrouter", "main", "balance:prepaid", "usd", 5.0, 100.0, 95.0, 5.0,
                 None, 0.0, "ok", "oc.sh usage --json", json.dumps({"balance": {"id": "prepaid", "kind": "prepaid"}}),
                 "balance", "prepaid", None, "balance", None, "lifetime"),
            ],
        )
        db.commit()

        class _Lib:
            posture = oc_posture

        meters = pane_tokens._burn_meters(db, _Lib(), t0 - 3600, t0 + 3600)
        accounts, _merged, skipped = pane_tokens._burn_accounts(_Lib(), meters)
        by_prov = {a["provider"]: a for a in accounts}
        assert "kimi" in by_prov and "monthly" in by_prov["kimi"]["windows"]
        assert "monthly:code" not in by_prov["kimi"]["windows"], "product_alias window must be deduplicated"
        assert any(s.get("window") == "monthly:code" for s in skipped)
        assert "openrouter" in by_prov and by_prov["openrouter"]["balance"] is not None


def test_at_pb07_host_receipts_promoted_columns_and_wording_kind_cutover_production_units(tmp_path, monkeypatch):
    """AT-PB07 (rev 4 Folds 1 & 2, C4):
    1. host_receipts reads W6-Host-Store promoted columns (mail_id, mail_kind, mail_origin,
       author_kind, stamp_row, recovery_id) directly with zero json_extract(body, ...).
    2. ingest_turns reads engine.sqlite3:msg_counters key='cutover_flipped_at' integer value
       in epoch SECONDS when key='cutover_state' has text_value='live' (never cutover_at).
    3. Flip-spanning live session in PRODUCTION UNITS (msg_counters.value in epoch seconds
       vs fact t['at'] in epoch milliseconds):
       - pre-flip live turn at (T_s - 60) * 1000 ms calls wording_kind -> steer/wording
       - post-flip live turn at (T_s + 60) * 1000 ms makes 0 wording_kind calls -> unknown/runtime
       - post-flip live ordinal==0 stays launch/structural (0 wording_kind calls)
       - post-flip live manager==True plain input stays human/structural (0 wording_kind calls)
       - post-flip non-live source='original' and source='history' at (T_s + 60) * 1000 ms STILL call wording_kind
       - cutover_flipped_at=None retains legacy wording_kind behavior.
    """
    import usage_db_store as store
    import usage_db_turns as T

    # --- Part A: W6-Host-Store promoted columns, zero json_extract(body, ...) ---
    turns_src = (SCRIPTS / "usage_db_turns.py").read_text(encoding="utf-8")
    assert "json_extract(body" not in turns_src.replace(" ", ""), (
        "usage_db_turns.py must read promoted receipts columns directly, never json_extract(body, ...)"
    )

    native = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    sid = f"cc-{native}"
    host_db = tmp_path / "host.sqlite3"
    hconn = sqlite3.connect(host_db)
    hconn.executescript(
        """
        CREATE TABLE receipts(
            sid TEXT, mid TEXT, body TEXT NOT NULL,
            status TEXT, mail_id INTEGER, mail_kind TEXT, mail_origin TEXT,
            author_kind TEXT, stamp_row TEXT, recovery_id TEXT,
            generation INTEGER, written INTEGER,
            PRIMARY KEY(sid, mid)
        );
        """
    )
    # body is deliberately '{}' so any json_extract(body, ...) returns NULL and fails!
    hconn.executemany(
        "INSERT INTO receipts(sid, mid, body, status, mail_id, mail_kind, mail_origin, author_kind, stamp_row, recovery_id, generation, written) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (native, "u_mail", "{}", "delivered", 77, "steer", "conductor", "conductor", None, None, 1, 1),
            (native, "u_rec", "{}", "delivered", None, None, None, None, None, "rec-001", 1, 1),
            (native, "u_stamp", "{}", "delivered", None, None, None, "human", "IMPL.primary", None, 1, 1),
        ],
    )
    hconn.commit()
    hconn.close()

    got = T.host_receipts(host_db, [native])
    assert native in got
    assert got[native]["u_mail"]["mail_id"] == 77
    assert got[native]["u_mail"]["mail_kind"] == "steer"
    assert got[native]["u_mail"]["mail_origin"] == "conductor"
    assert got[native]["u_mail"]["author_kind"] == "conductor"
    assert got[native]["u_rec"]["recovery_id"] == "rec-001"
    assert got[native]["u_stamp"]["stamp_row"] == "IMPL.primary"
    assert got[native]["u_stamp"]["author_kind"] == "human"

    # --- Part B: Production-unit flip-spanning session (T_s seconds vs t['at'] ms) ---
    T_s = 1_795_000_000  # epoch seconds (exact production unit of msg_counters.value)
    pre_ms_s = T_s - 60  # (T_s - 60) * 1000 ms in transcript
    post_ms_s = T_s + 60  # (T_s + 60) * 1000 ms in transcript

    def _u(at_s: float, text: str, uid: str) -> dict:
        return {
            "type": "user",
            "timestamp": _iso_utc(at_s),
            "uuid": uid,
            "message": {"role": "user", "content": text},
        }

    def _a(at_s: float, mid: str) -> dict:
        return {
            "type": "assistant",
            "timestamp": _iso_utc(at_s),
            "uuid": mid + "-u",
            "message": {"id": mid, "model": "claude-opus-5-5", "stop_reason": "end_turn", "content": []},
        }

    pre_prose = "Conductor -003 of [ap:ABCDEF] writes: pre-flip carry on"
    post_prose = "Conductor -003 of [ap:ABCDEF] writes: post-flip carry on"
    spanning_records = [
        _u(T_s - 120, "Initial worker prompt", "u0"),
        _a(T_s - 119, "m0"),
        _u(pre_ms_s, pre_prose, "u_pre"),
        _a(pre_ms_s + 1, "m_pre"),
        _u(post_ms_s, post_prose, "u_post"),
        _a(post_ms_s + 1, "m_post"),
    ]
    spanning_lines = [json.dumps(r).encode("utf-8") + b"\n" for r in spanning_records]

    # Spy on usage_db_turns.wording_kind to count EXACT calls per invocation!
    real_wording = T.wording_kind
    spy_calls: list[dict] = []

    def spy_wording(text, *, first=False, manager=False):
        spy_calls.append({"text": text, "first": first, "manager": manager})
        return real_wording(text, first=first, manager=manager)

    monkeypatch.setattr(T, "wording_kind", spy_wording)

    # 1. Direct live claude_facts spanning T_s (production units: T_s in seconds, t["at"] in ms).
    spy_calls.clear()
    live_facts = T.claude_facts(spanning_lines, sid, {}, {}, source="live", cutover_flipped_at=T_s)
    turns = live_facts["turns"]
    assert len(turns) == 3
    # Verify fixture timestamps are in epoch milliseconds (production units).
    assert turns[1]["at"] == pre_ms_s * 1000
    assert turns[2]["at"] == post_ms_s * 1000
    # Turn 0 (pre-flip ordinal==0) stays launch; Turn 1 (pre-flip) calls wording_kind -> steer/wording.
    assert turns[0]["kind"] == "launch" and turns[0]["kind_source"] in ("structural", "wording")
    assert turns[1]["kind"] == "steer" and turns[1]["kind_source"] == "wording"
    # Turn 2 (post-flip live) MUST NOT call wording_kind -> unknown/runtime.
    assert turns[2]["kind"] == "unknown" and turns[2]["kind_source"] == "runtime"
    # Spy proves pre-flip turn called wording_kind AND post-flip turn made 0 wording_kind calls.
    assert any("pre-flip carry on" in c["text"] for c in spy_calls), (
        f"pre-flip turn at (T_s - 60)*1000 ms must call wording_kind; calls={spy_calls}"
    )
    assert not any("post-flip carry on" in c["text"] for c in spy_calls), (
        f"post-flip live turn at (T_s + 60)*1000 ms must make 0 wording_kind calls; calls={spy_calls}"
    )

    # 2. Post-flip live Manager session: ordinal==0 -> launch/structural, manager plain input -> human/structural (0 wording_kind calls).
    mgr_records = [
        _u(T_s + 10, "Start manager session", "um0"),
        _a(T_s + 11, "mm0"),
        _u(post_ms_s, "next thing from Dan", "um1"),
        _a(post_ms_s + 1, "mm1"),
    ]
    mgr_lines = [json.dumps(r).encode("utf-8") + b"\n" for r in mgr_records]
    spy_calls.clear()
    mgr_facts = T.claude_facts(mgr_lines, sid, {"role": "Manager"}, {}, source="live", cutover_flipped_at=T_s)
    assert mgr_facts["turns"][0]["kind"] == "launch" and mgr_facts["turns"][0]["kind_source"] == "structural"
    assert mgr_facts["turns"][1]["kind"] == "human" and mgr_facts["turns"][1]["kind_source"] in ("structural", "host_receipt")
    assert len(spy_calls) == 0, f"post-flip structural launch/human turns must make 0 wording_kind calls, got {spy_calls}"

    # 3. Post-flip mail_id host receipt emits kind_source='mail' (0 wording_kind calls).
    mail_records = [
        _u(T_s + 10, "Start", "u_m0"),
        _a(T_s + 11, "m_m0"),
        _u(post_ms_s, "arbitrary body", "u_mail"),
        _a(post_ms_s + 1, "m_m1"),
    ]
    mail_lines = [json.dumps(r).encode("utf-8") + b"\n" for r in mail_records]
    spy_calls.clear()
    mail_facts = T.claude_facts(mail_lines, sid, {}, got[native], source="live", cutover_flipped_at=T_s)
    assert mail_facts["turns"][1]["kind_source"] == "mail"
    assert len(spy_calls) == 0

    # 4. Non-live sources ("original" and "history") at (T_s + 60) * 1000 ms STILL call wording_kind!
    post_only_records = [
        _u(T_s + 10, "Start", "uo0"),
        _a(T_s + 11, "mo0"),
        _u(post_ms_s, post_prose, "uo_post"),
        _a(post_ms_s + 1, "mo_post"),
    ]
    post_only_lines = [json.dumps(r).encode("utf-8") + b"\n" for r in post_only_records]
    for non_live in ("original", "history"):
        spy_calls.clear()
        nl_facts = T.claude_facts(post_only_lines, sid, {}, {}, source=non_live, cutover_flipped_at=T_s)
        assert nl_facts["turns"][1]["kind"] == "steer" and nl_facts["turns"][1]["kind_source"] == "wording", non_live
        assert any("post-flip carry on" in c["text"] for c in spy_calls), (
            f"source={non_live!r} post-flip turn must still call wording_kind"
        )

    # 5. cutover_flipped_at=None retains legacy wording_kind behavior on live turns.
    spy_calls.clear()
    legacy_facts = T.claude_facts(post_only_lines, sid, {}, {}, source="live", cutover_flipped_at=None)
    assert legacy_facts["turns"][1]["kind"] == "steer" and legacy_facts["turns"][1]["kind_source"] == "wording"
    assert any("post-flip carry on" in c["text"] for c in spy_calls)

    # 6. End-to-end ingest_turns reads engine.sqlite3:msg_counters (cutover_state='live' + cutover_flipped_at)
    # through Store.reader() + engine.msg.cutover.cutover_flipped_at_epoch (LG-338).
    from engine.msg.store import Mail
    from engine.store import Store as EngineStore

    eng_dir = tmp_path / "engine"
    eng_dir.mkdir()
    eng_db = eng_dir / "engine.sqlite3"
    with EngineStore.open(eng_db) as estore:
        Mail.ensure(estore)
        with estore.write("msg") as tx:
            tx.executemany(
                "INSERT INTO msg_counters(key, value, text_value, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, text_value=excluded.text_value, "
                "updated_at=excluded.updated_at",
                [
                    ("cutover_state", 1, "live", float(T_s)),
                    ("cutover_flipped_at", T_s, _iso_utc(T_s), float(T_s)),
                ],
            )
    monkeypatch.setenv("OC_ENGINE_DIR", str(eng_dir))

    projects_dir = tmp_path / "projects"
    proj_sub = projects_dir / "demo"
    proj_sub.mkdir(parents=True)
    transcript = proj_sub / f"{native}.jsonl"
    transcript.write_bytes(b"".join(spanning_lines))

    usage_db_path = tmp_path / "usage_turns.sqlite"
    spy_calls.clear()
    with store.connect(usage_db_path) as udb:
        store.migrate_v6(udb)
        T.ingest_turns(udb, None, {}, projects_dir, host_db, 0.0, float(T_s + 3600), everything=True)
        udb.commit()
        rows = {
            r["input_id"]: (r["kind"], r["kind_source"])
            for r in udb.execute("SELECT input_id, kind, kind_source FROM turns WHERE session_id=?", (sid,))
        }
    assert rows["u_pre"] == ("steer", "wording")
    assert rows["u_post"] == ("unknown", "runtime")
    assert any("pre-flip carry on" in c["text"] for c in spy_calls)
    assert not any("post-flip carry on" in c["text"] for c in spy_calls), (
        f"ingest_turns post-flip live turn must make 0 wording_kind calls; calls={spy_calls}"
    )


def test_at_pb08_toml_taxonomies_tt06_and_repo_path_kinds(monkeypatch):
    """AT-PB08 (PB-Q3 dropped): config/tool_taxonomy.toml (tt0.6, zero cli_event_classes,
    zero PyYAML, tt04/tt05 YAML deleted) & config/repo_path_kinds.toml driving oc_telemetry."""
    import oc_telemetry as tel
    import usage_db_turns as T

    tt_path = REPO / "config" / "tool_taxonomy.toml"
    rpk_path = REPO / "config" / "repo_path_kinds.toml"

    # 1. Deleted legacy YAML files & zero PyYAML in usage_db_turns.py.
    assert not (SCRIPTS / "usage_db_tooltime_tt04.yaml").exists(), "usage_db_tooltime_tt04.yaml must be deleted"
    assert not (SCRIPTS / "usage_db_tooltime_tt05.yaml").exists(), "usage_db_tooltime_tt05.yaml must be deleted"
    turns_src = (SCRIPTS / "usage_db_turns.py").read_text(encoding="utf-8")
    tree = ast.parse(turns_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(a.name != "yaml" for a in node.names), "usage_db_turns.py must not import yaml"
        if isinstance(node, ast.ImportFrom):
            assert node.module != "yaml", "usage_db_turns.py must not import from yaml"

    # 2. config/tool_taxonomy.toml schema & PB-Q3 (zero cli_event_classes).
    assert tt_path.is_file(), f"missing {tt_path}"
    tt_data = tomllib.loads(tt_path.read_text(encoding="utf-8"))
    assert tt_data.get("schema_version") == 1
    assert tt_data.get("rules_version") == "tt0.6"
    assert "cli_event_classes" not in tt_data, "PB-Q3 dropped cli_event_classes from tool_taxonomy.toml"
    assert "shell_tools" in tt_data and tt_data["shell_tools"]

    # ToolClasses works with PyYAML blocked in sys.modules.
    assert T.TT_VERSION == "tt0.6"
    monkeypatch.setitem(sys.modules, "yaml", None)
    tc = T.ToolClasses()
    assert tc.version == "tt0.6"
    assert tc.classify("bash", "pytest scripts/test_foo.py") == "tests"
    assert tc.classify("bash", "oc_seat.sh wait ses_abc12345678901234567") == "waiting_agent"
    assert tc.classify("bash", "wait $!") == "waiting_process"
    assert tc.classify("bash", "git status") == "git"
    assert tc.classify("Edit", "") == "code_edit"
    assert tc.classify("Read", "") == "code_read"
    assert tc.classify("mcp__workflowy__node", "") == "workflowy"

    # 3. config/repo_path_kinds.toml schema & oc_telemetry.path_kind / test_side_of parity.
    assert rpk_path.is_file(), f"missing {rpk_path}"
    rpk_data = tomllib.loads(rpk_path.read_text(encoding="utf-8"))
    assert rpk_data.get("schema_version") == 1
    for required_key in (
        "scratch_prefixes",
        "test_dir_names",
        "test_file_suffixes",
        "doc_extensions",
        "source_extensions",
        "code_extensions",
    ):
        assert required_key in rpk_data and rpk_data[required_key], f"repo_path_kinds.toml missing {required_key!r}"

    # Retired path regexes removed from oc_telemetry.py.
    tel_tree = ast.parse((SCRIPTS / "oc_telemetry.py").read_text(encoding="utf-8"))
    tel_assigns = {
        tgt.id
        for node in tel_tree.body
        if isinstance(node, ast.Assign)
        for tgt in node.targets
        if isinstance(tgt, ast.Name)
    }
    assert not ({"TEST_PATH_RX", "SCRATCH_PATH_RX", "PRODUCT_EXT_RX", "SHELL_PATH_TOKEN_RX"} & tel_assigns)

    # Functional parity of path_kind & test_side_of.
    assert tel.path_kind(str(REPO / "scripts" / "oc_telemetry.py")) == "repo-src"
    assert tel.path_kind(str(REPO / "docs" / "REFERENCE.md")) == "repo-doc"
    assert tel.path_kind("/mnt/c/tmp/scratch/probe.py") == "scratch"
    assert tel.path_kind("relative/file.py") == "other"
    assert tel.test_side_of([{"tool": "edit", "path": str(REPO / "scripts" / "test_sample.py")}]) == "test"
    assert tel.test_side_of([{"tool": "edit", "path": str(REPO / "scripts" / "oc_seat.py")}]) == "product"
    assert tel.test_side_of(
        [
            {"tool": "edit", "path": str(REPO / "scripts" / "test_sample.py")},
            {"tool": "edit", "path": str(REPO / "scripts" / "oc_seat.py")},
        ]
    ) == "mixed"
