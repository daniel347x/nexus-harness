"""Source-data checks for usage teaching; no live meter or native client calls."""

import ast
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent


def test_usage_documentation_names_the_shared_claude_memo():
    source = (SCRIPTS / "oc_usage.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    module_doc = ast.get_docstring(tree)
    assert "60 s disk memo per exact token" in module_doc
    assert "including failures" in module_doc
    assert "injected fetches bypass" in module_doc
    assert "zero local caches" not in module_doc
    assert "zero flocks" not in module_doc
    for name in ("claude_usage", "account_usage", "claude_accounts_usage"):
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        if name == "claude_usage":
            assert "typed access" in ast.get_docstring(function)
        else:
            assert "60 s memo" in ast.get_docstring(function)
        prefix = "\n".join(source.splitlines()[function.lineno - 8:function.lineno - 1])
        assert "60 s memo" in prefix
        assert "zero caches" not in prefix
        assert "zero detached renewals, caches" not in prefix


def test_usage_help_names_the_shared_claude_read_boundary():
    source = (SCRIPTS / "oc_usage.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    epilog = next(
        keyword.value.value
        for node in ast.walk(main) if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "epilog" and isinstance(keyword.value, ast.Constant)
    )
    assert "60 s memo" in epilog
    assert "zero local caches" not in epilog
    assert "--provider grok --renew" in epilog
    assert "subscription owner's one quota reply" in ast.get_docstring(main)
    prefix = "\n".join(source.splitlines()[main.lineno - 8:main.lineno - 1])
    assert "oc_subscriptions.readings" in prefix
    assert "zero caches" not in prefix


def test_usage_account_help_names_the_explicit_provider_override():
    tree = ast.parse((SCRIPTS / "oc_usage.py").read_text(encoding="utf-8"))
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    help_text = next(
        keyword.value.value
        for node in ast.walk(main)
        if isinstance(node, ast.Call)
        and any(isinstance(arg, ast.Constant) and arg.value == "--account" for arg in node.args)
        for keyword in node.keywords if keyword.arg == "help"
    )
    assert "without --provider" in help_text
    assert "P:LABEL" in help_text
    assert "--provider P --account LABEL" in help_text


def test_manager_guide_names_the_one_normalized_usage_reply():
    guide = (ROOT / "docs/claude-headless-manager.md").read_text(encoding="utf-8")
    section = guide.split("Check any enrolled account's room", 1)[1].split(
        "Claude quota reads", 1
    )[0]
    for field in ("generated_at", "registry", "providers", "accounts", "saved_error"):
        assert f"`{field}`" in section
    for value in ("schemaVersion: 1", 'backend: "usage"', "oc_subscriptions.readings",
                  "account.label", "account.active", "providers[].active", "status: registry_error"):
        assert value in section
    assert "`saved`" in section and "read before that reset" in section
    assert "live-only" in section and "without saved fallback" in section
    for obsolete in ("`claude_accounts`", "`chatgpt_accounts`", "`neon_accounts`", "raw key"):
        assert obsolete not in section
    assert "subscriptions snapshot [--provider P] [--all]" in section


def test_compact_usage_heading_describes_reported_not_guaranteed_live_values():
    source = (SCRIPTS / "oc_usage.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_render_readings"
    )
    constants = [node.value for node in ast.walk(function) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    assert any("saved" in text for text in constants)
    assert "one reply" in ast.get_docstring(function)
    assert "attaching fallback" in ast.get_docstring(function)
    for name in ("render", "render_claude_accounts"):
        owner = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        assert "supplied" in ast.get_docstring(owner)


def test_manager_guide_distinguishes_read_time_stamps_from_bound_memo_age():
    guide = (ROOT / "docs/claude-headless-manager.md").read_text(encoding="utf-8")
    section = guide.split("Claude quota reads", 1)[1].split(
        "The current restart command", 1
    )[0]
    assert "`observed_at` is this call's chosen read time" in section
    assert "`age_seconds` is 0" in section
    assert "`stale` is false" in section
    assert "`memo_age_seconds` is not forwarded" in section
    assert "not a new provider request" in section


def test_reference_usage_summary_names_actual_default_and_focused_shapes():
    guide = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    section = guide.split("- **Usage account readings:**", 1)[1].split(
        "- **Grok subscription quota:**", 1
    )[0]
    for field in ("generated_at", "registry", "providers", "accounts", "saved_error"):
        assert f"`{field}`" in section
    assert "subscriptions snapshot [--provider P] [--all]" in section
    for value in ("schemaVersion: 1", 'backend: "usage"', "oc_subscriptions.readings",
                  "account.label", "account.active", "providers[].active", "status: registry_error"):
        assert value in section
    assert "`saved`" in section and "read before that reset" in section
    assert "Filters do not change the reply shape" in section
    assert "live-only" in section and "without saved fallback" in section
    assert "60 s memo" in section
    for obsolete in ("`claude_accounts`", "`chatgpt_accounts`", "`neon_accounts`",
                     "raw provider key", "`providers.kimi`", "`providers.zai`"):
        assert obsolete not in section


def test_reference_chatgpt_switch_uses_current_operands_and_observation_limits():
    guide = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    section = guide.split("- **ChatGPT accounts:**", 1)[1].split(
        "- **", 1
    )[0]
    assert "--expected-active ID" in section
    assert "--model" in section and "--json" in section
    assert "no verification turn" in section
    assert "no automatic retry or rollback" in section
    assert "`GET /api/integration`" in section
    assert "recorded Room proxy exchanges" in section
    assert "--probe-timeout" not in section and "--timeout" not in section


def test_reference_sampling_names_the_normalized_snapshot_and_import_choice():
    text = (ROOT / "docs/REFERENCE.md").read_text()
    section = text.split("## Usage database:", 1)[1].split("## Telemetry:", 1)[0]
    sample = section.split("`usage_db sample`", 1)[1].split("`oc.sh posture`", 1)[0]
    assert "`oc.sh subscriptions snapshot`" in sample
    assert "`--import-file PATH`" in sample
    assert "ledger account" not in sample


def test_reference_posture_distinguishes_live_readings_from_derived_bands():
    text = (ROOT / "docs/REFERENCE.md").read_text()
    section = text.split("## Usage database:", 1)[1].split("## Telemetry:", 1)[0]
    posture = section.split("`oc.sh posture`", 1)[1].split("`usage_db query", 1)[0]
    assert "direct provider meter readings" in posture
    assert "Room" in posture
    assert "six-hour" in posture
    assert "does not compute family bands" in posture
    assert "older than 15 minutes" not in posture
    assert "helper starts rank unknown" not in posture


def test_reference_pace_names_latest_stored_readings_and_optional_target():
    text = (ROOT / "docs/REFERENCE.md").read_text()
    section = text.split("## Usage database:", 1)[1].split("## Telemetry:", 1)[0]
    pace = section.split("`usage_db pace", 1)[1].split("`usage_db timers", 1)[0]
    assert "latest stored reading" in pace
    assert "`used_percent`" in pace
    assert "`resets_at`" in pace
    assert "100 percent" in pace
    assert "not known" in pace
    assert "own-calls estimate" not in pace
    assert "burn (1/6/24 h" not in pace


def test_pool_diagram_filter_names_actual_closures_not_a_cash_route_rule():
    text = (ROOT / "docs/architecture/opc-pool-choice.md").read_text()
    candidate_filter = text.split('FILT["', 1)[1].split('"]', 1)[0]
    assert "Room.allocator(program).closed_families" in candidate_filter
    assert "OpenRouter retains its declared pool identity" in candidate_filter
    assert "cash_route_closed at C7" not in candidate_filter


def test_posture_module_scopes_record_writes_and_preserves_the_claude_memo():
    tree = ast.parse((SCRIPTS / "oc_posture.py").read_text())
    doc = ast.get_docstring(tree)
    assert "shared 60 s memo" in doc
    assert "no allocator state or usage spend" in doc
    assert "including failed bound reads" in doc
    assert "writes nothing" not in doc


def test_posture_selected_owner_docs_keep_provider_owned_memo_effects_explicit():
    source = (SCRIPTS / "oc_posture.py").read_text()
    tree = ast.parse(source)
    for name in ("_read_claude_meters", "read_provider_meters", "build_posture", "main"):
        owner = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        assert "60 s memo" in ast.get_docstring(owner), name
        if name in ("build_posture", "main"):
            prefix = "\n".join(source.splitlines()[owner.lineno - 8:owner.lineno - 1])
            assert "provider-owned memo" in prefix
            assert "zero writes" not in prefix
            assert "write-nothing" not in prefix


def test_posture_replay_heading_and_reference_name_current_room_facts():
    tree = ast.parse((SCRIPTS / "oc_posture.py").read_text())
    render = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "render")
    strings = [node.value for node in ast.walk(render) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    assert any("current Room facts" in value for value in strings)
    assert not any("nothing after this moment is read" in value for value in strings)
    guide = (ROOT / "docs/REFERENCE.md").read_text()
    section = guide.split("## Usage database:", 1)[1].split("## Telemetry:", 1)[0]
    assert "`posture --at TIME`" in section
    assert "not a historical Room snapshot" in section


def test_usage_guide_distinguishes_stored_window_pace_from_a_new_provider_read():
    guide = (ROOT / "docs/usage-db.md").read_text()
    paragraph = guide.split("Quota samples preserve", 1)[1].split("\n\n", 1)[0]
    assert "latest stored quota reading" in paragraph
    assert "`--aim`" in paragraph
    assert "not a new provider request" in paragraph
    assert "choose_seat" in paragraph


def test_allocator_diagram_provider_edge_preserves_declared_cash_pool_identity():
    guide = (ROOT / "docs/architecture/opc-allocator.md").read_text()
    edge = guide.split('CS -->|"A3/A4', 1)[1].split('| PV["', 1)[0]
    assert "declared OpenRouter pool identity" in edge
    assert "R5 pooled groups" in edge
    assert "cash closed at C7" not in edge


def test_usage_cli_teaches_declared_schema_and_explicit_migration():
    store = ast.parse((SCRIPTS / "usage_db_store.py").read_text())
    version = next(
        node.value.value for node in store.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "SCHEMA_VERSION" for target in node.targets)
    )
    source = (SCRIPTS / "oc_usage_db.py").read_text()
    tree = ast.parse(source)
    assert f"schema v{version}" in ast.get_docstring(tree)
    build = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "build")
    assert f"schema v{version}" in ast.get_docstring(build)
    prefix = "\n".join(source.splitlines()[build.lineno - 8:build.lineno - 1])
    assert f"PRAGMA user_version == {version}" in prefix
    assert "oc.sh usage_db migrate [--db PATH]" in ast.get_docstring(tree)
    assert "once at coordinated activation" in ast.get_docstring(tree)
    assert any(isinstance(node, ast.FunctionDef) and node.name == f"migrate_v{version}" for node in store.body)


def test_usage_diagram_current_ledger_labels_match_declared_schema():
    store = ast.parse((SCRIPTS / "usage_db_store.py").read_text())
    version = next(
        node.value.value for node in store.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "SCHEMA_VERSION" for target in node.targets)
    )
    diagram = (ROOT / "docs/architecture/opc-usage-store.md").read_text()
    ledger = diagram.split('subgraph LEDGER["', 1)[1].split('"]', 1)[0]
    assert f"usage.sqlite · v{version} Ingest" in ledger
    database = diagram.split('DB[("', 1)[1].split('")]', 1)[0]
    assert f"usage.sqlite (v{version})" in database


def test_usage_guide_names_migration_as_an_explicit_activation_step():
    guide = (ROOT / "docs/usage-db.md").read_text()
    assert "oc.sh usage_db migrate [--db PATH]" in guide
    paragraph = guide.split("The declared ledger schema", 1)[1].split("\n\n", 1)[0]
    assert "`user_version` 9" in paragraph  # Lifecycle §2.3: the declared ledger is version 9.
    assert "`usage_db_store.migrate_v9`" in paragraph
    assert "coordinated activation" in paragraph
    assert "do not silently migrate" in paragraph
    assert "`--db PATH`" in paragraph and "optional" in paragraph


def test_usage_guide_build_window_is_not_a_retention_cutoff():
    guide = (ROOT / "docs/usage-db.md").read_text()
    paragraph = guide.split("`--since` accepts", 1)[1].split("\n\n", 1)[0]
    assert "not a retention cutoff" in paragraph
    assert "`retire_tap_files`" in paragraph
    assert "`usage_db_horizon.run_daily`" in paragraph
    assert "after commit" in paragraph
    assert "A narrow build does not delete older records" not in paragraph


def test_usage_diagram_distinguishes_explicit_sql_from_readers():
    guide = (ROOT / "docs/architecture/opc-usage-store.md").read_text()
    consumers = guide.split('READ["', 1)[1].split('"]', 1)[0]
    assert "query may write" in consumers
    assert "Read-only consumers" not in consumers
    assert "report | pace (display-only) | speed | rates | query" in consumers


def test_usage_guide_query_names_the_supplied_sql_commit():
    guide = (ROOT / "docs/usage-db.md").read_text()
    paragraph = guide.split("`calls`, `turns`, `tool_calls`", 1)[1].split("\n\n", 1)[0]
    assert "commits the supplied SQL" in paragraph
    assert "can write the ledger" in paragraph
    assert "not a SELECT-only reader" in paragraph
    assert "not permission to read the managed store directly" in paragraph


def test_allocator_diagram_current_usage_labels_match_declared_schema():
    store = ast.parse((SCRIPTS / "usage_db_store.py").read_text())
    version = next(
        node.value.value for node in store.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "SCHEMA_VERSION" for target in node.targets)
    )
    guide = (ROOT / "docs/architecture/opc-allocator.md").read_text()
    assert f"allocator_telemetry.py (v{version} usage.sqlite" in guide
    assert f"reads v{version} `usage.sqlite`" in guide


def test_stores_diagram_current_usage_label_matches_declared_schema():
    store = ast.parse((SCRIPTS / "usage_db_store.py").read_text())
    version = next(
        node.value.value for node in store.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "SCHEMA_VERSION" for target in node.targets)
    )
    guide = (ROOT / "docs/architecture/opc-stores.md").read_text()
    database = guide.split('UDB[("', 1)[1].split('")]', 1)[0]
    assert f"usage.sqlite (v{version})" in database


def test_allocator_telemetry_docs_name_current_ledger_facts():
    source = (SCRIPTS / "allocator_telemetry.py").read_text()
    tree = ast.parse(source)
    assert "schema version 9" in ast.get_docstring(tree)  # Lifecycle §2.3 and Conductor M-26605.
    for name in ("seat_rates", "role_blocks", "seat_speed", "program_daily_costs"):
        owner = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        prefix = "\n".join(source.splitlines()[owner.lineno - 8:owner.lineno - 1])
        assert "v7" not in prefix, name
        assert "Read-only" in prefix, name


def test_allocator_telemetry_snapshot_comment_keeps_migration_separate():
    source = (SCRIPTS / "allocator_telemetry.py").read_text()
    tree = ast.parse(source)
    owner = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_command")
    body = ast.get_source_segment(source, owner)
    assert "it migrates schema" not in body
    assert "mode=ro" in body
    assert "usage_db migrate" in body


def test_allocator_diagram_telemetry_synopsis_names_required_figure():
    guide = (ROOT / "docs/architecture/opc-allocator.md").read_text()
    paragraph = guide.split("- **Read-only telemetry", 1)[1].split("\n", 1)[0]
    assert "`oc.sh allocator telemetry FIGURE`" in paragraph
    assert "required" in paragraph
    tree = ast.parse((SCRIPTS / "allocator_telemetry.py").read_text())
    owner = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "add_verb")
    choices = next(
        keyword.value.elts for node in ast.walk(owner)
        if isinstance(node, ast.Call)
        and any(isinstance(arg, ast.Constant) and arg.value == "figure" for arg in node.args)
        for keyword in node.keywords if keyword.arg == "choices"
    )
    for choice in choices:
        assert f"`{choice.value}`" in paragraph


def test_stores_diagram_managed_versions_are_current_code_declarations():
    tree = ast.parse((SCRIPTS / "engine/store.py").read_text())
    declarations = {
        node.target.id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
        and node.target.id in ("MODULES", "SCHEMA_CODE_VERSIONS")
    }
    versions = declarations["SCHEMA_CODE_VERSIONS"]
    guide = (ROOT / "docs/architecture/opc-stores.md").read_text()
    database = guide.split('EDB[("', 1)[1].split('")]', 1)[0]
    assert f"state v{versions['state'][0]}" in database
    assert f"boom v{versions['prog.boom'][0]}" in database
    assert "declared versions" in database
    assert f"{len(declarations['MODULES'])} write modules" in database
    kept = sum(status == "kept" for _, status in versions.values())
    assert f"{kept} kept schemas" in database


def test_provider_diagram_summary_preserves_the_shared_claude_memo():
    guide = (ROOT / "docs/architecture/opc-provider-billing.md").read_text()
    summary = guide.split("\n\n", 2)[2].split("## 1.", 1)[0]
    assert "shared locked 60 s memo per exact token" in summary
    assert "including failures" in summary
    assert "Injected fetches bypass" in summary
    assert "native auth is checked separately" in summary
    assert "with zero local meter cache" not in summary


def test_provider_diagram_claude_node_does_not_promise_an_uncached_read():
    guide = (ROOT / "docs/architecture/opc-provider-billing.md").read_text()
    node = guide.split('CL_M["', 1)[1].split('"]', 1)[0]
    assert "60 s disk memo" in node
    assert "including failures" in node
    assert "injected fetches bypass" in node
    assert "separate native auth" in node
    assert "F1 stateless" not in node
    group = guide.split('subgraph METERS["', 1)[1].split('"]', 1)[0]
    assert "Provider-Owned Meter Readers" in group


def test_provider_diagram_preserves_declared_openrouter_route_and_preflight():
    guide = (ROOT / "docs/architecture/opc-provider-billing.md").read_text()
    node = guide.split('OR_M["', 1)[1].split('"]', 1)[0]
    assert "declared OpenRouter pool identity" in node
    assert "pool='openrouter'" in node
    assert "downstream preflight" in node
    assert "read_openrouter_preflight" in node
    assert "evaluate_openrouter_admission" in node
    assert "program exclusions / pool closures apply separately" in node
    assert "CLOSED at C7" not in node
    assert "ready if reopened" not in node
