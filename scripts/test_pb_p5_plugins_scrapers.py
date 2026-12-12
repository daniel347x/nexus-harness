"""Immutable acceptance tests for Tail Packet 1 PB-P5 (AT-PB11, AT-PB12).

Contract: LOCKED UnitBrief [ap:98DI74] rev 4 §3 & §5 (Folds 3-8 + Grok A1):
- AT-PB11: anthropic-cache-role.ts stamps x-oc-lifetime-class from session.metadata.lifetime_class
  (manager_fork job on agent 'manager' -> 'job', manager-quick -> 'manager', NEVER caches 'base'
  or absent metadata so warm-base promotion flips on the very next turn, direct URLs untouched,
  x-oc-agent NEVER emitted, fail-open on session.get error); billing-identity.ts hooks equal
  allocator_providers.billed_providers() with zero secret leakage.
- AT-PB12: companion-schema.ts fail-closed CompanionSchemaError, session_metadata.schema.json
  lifetime_classes == list(session_card.LIFETIME_CLASSES), plugins/index.ts exact 12 expected IDs,
  all 8 plugins & Python readers (oc_common, claude_headless/context, oc_prose_probe,
  oc_provider_check) cut over with zero scrapers; config/prompt_rules.json has rule & reminder
  ONLY (NO gpt_match key) while GPT_FAMILIES/GPT_MODEL_IDS remain active in plugins/readable-prose.ts
  passing scripts/test_readable_prose.mjs until Tail Packet 2 AP-P4.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def test_at_pb11_anthropic_cache_role_lifetime_class_and_no_base_caching():
    """AT-PB11 (C3/C13/C17): anthropic-cache-role.ts stamps x-oc-lifetime-class (never x-oc-agent),
    fixes manager_fork & manager-quick, NEVER caches 'base' or absent metadata (warm-base promotion
    flips on the very next turn), caches immutable non-base classes, skips direct URLs, fails open."""
    plugin_url = (REPO / "plugins" / "anthropic-cache-role.ts").as_uri()
    js = (
        f"import * as mod from {json.dumps(plugin_url)};\n"
        "const Plugin = mod.default;\n"
        "if ('PROXY_AGENT_HEADER' in mod) throw new Error('PROXY_AGENT_HEADER must be retired');\n"
        "const hooks = [];\n"
        "const store = new Map([\n"
        "  ['ses_mfork', { metadata: { lifetime_class: 'job' } }],\n"
        "  ['ses_mquick', { metadata: { lifetime_class: 'manager' } }],\n"
        "  ['ses_warm', { metadata: { lifetime_class: 'base' } }],\n"
        "  ['ses_unstamped', { metadata: {} }],\n"
        "]);\n"
        "const getCounts = new Map();\n"
        "await Plugin.setup({\n"
        "  session: {\n"
        "    hook: async (name, fn, filter) => { hooks.push({ name, fn, filter }); },\n"
        "    get: async (arg) => {\n"
        "      const id = typeof arg === 'string' ? arg : (arg?.sessionID ?? arg?.id ?? arg?.path?.id);\n"
        "      getCounts.set(id, (getCounts.get(id) || 0) + 1);\n"
        "      if (id === 'ses_err') throw new Error('simulated session.get failure');\n"
        "      return { data: store.get(id) };\n"
        "    },\n"
        "  },\n"
        "});\n"
        "if (hooks.length !== 1 || hooks[0].name !== 'model.request' || hooks[0].filter?.providerID !== 'anthropic') {\n"
        "  throw new Error('unexpected hook registration: ' + JSON.stringify(hooks.map(h => [h.name, h.filter])));\n"
        "}\n"
        "const hook = hooks[0].fn;\n"
        "const mk = (sessionID, agent, baseURL = 'http://127.0.0.1:4097/v1') => ({\n"
        "  sessionID, agent, baseURL, model: { providerID: 'anthropic', id: 'claude-opus-5-5' }, headers: {},\n"
        "});\n"
        "// 1. manager_fork (lifetime_class='job', agent='manager') -> 'job'\n"
        "const eFork = mk('ses_mfork', 'manager');\n"
        "await hook(eFork);\n"
        "// 2. manager-quick (lifetime_class='manager', agent='manager-quick') -> 'manager'\n"
        "const eQuick = mk('ses_mquick', 'manager-quick');\n"
        "await hook(eQuick);\n"
        "// 3. warm-base promotion: turn 1 'base' -> promote to 'conductor' -> turn 2 'conductor' -> turn 3 cached\n"
        "const eWarm1 = mk('ses_warm', 'conductor');\n"
        "await hook(eWarm1);\n"
        "store.set('ses_warm', { metadata: { lifetime_class: 'conductor' } });\n"
        "const eWarm2 = mk('ses_warm', 'conductor');\n"
        "await hook(eWarm2);\n"
        "const warmGetsAfter2 = getCounts.get('ses_warm') || 0;\n"
        "const eWarm3 = mk('ses_warm', 'conductor');\n"
        "await hook(eWarm3);\n"
        "const warmGetsAfter3 = getCounts.get('ses_warm') || 0;\n"
        "// 4. absent metadata fallback -> unstamped_agent_lifetime_class, NOT cached\n"
        "const eUn1 = mk('ses_unstamped', 'manager');\n"
        "await hook(eUn1);\n"
        "store.set('ses_unstamped', { metadata: { lifetime_class: 'job' } });\n"
        "const eUn2 = mk('ses_unstamped', 'manager');\n"
        "await hook(eUn2);\n"
        "// 5. direct non-proxy URL untouched\n"
        "const eDirect = mk('ses_mquick', 'manager', 'https://api.anthropic.com/v1');\n"
        "await hook(eDirect);\n"
        "// 6. session.get error fails open (no throw, no header)\n"
        "const eErr = mk('ses_err', 'quick-opus55-high');\n"
        "await hook(eErr);\n"
        "console.log(JSON.stringify({\n"
        "  fork: eFork.headers,\n"
        "  quick: eQuick.headers,\n"
        "  warm1: eWarm1.headers,\n"
        "  warm2: eWarm2.headers,\n"
        "  warm3: eWarm3.headers,\n"
        "  warmGetsAfter2,\n"
        "  warmGetsAfter3,\n"
        "  un1: eUn1.headers,\n"
        "  un2: eUn2.headers,\n"
        "  direct: eDirect.headers,\n"
        "  err: eErr.headers,\n"
        "}));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"anthropic-cache-role.ts probe failed: {proc.stderr}\n{proc.stdout}"
    res = json.loads(proc.stdout.strip())

    assert res["fork"].get("x-oc-lifetime-class") == "job"
    assert res["quick"].get("x-oc-lifetime-class") == "manager"
    assert res["warm1"].get("x-oc-lifetime-class") == "base"
    assert res["warm2"].get("x-oc-lifetime-class") == "conductor", "warm-base promotion must flip on the very next turn"
    assert res["warm3"].get("x-oc-lifetime-class") == "conductor"
    assert res["warmGetsAfter2"] >= 2, "'base' must never be cached across turns"
    assert res["warmGetsAfter3"] == res["warmGetsAfter2"], "immutable non-base 'conductor' should be cached on turn 3"
    assert res["un1"].get("x-oc-lifetime-class") == "manager"
    assert res["un2"].get("x-oc-lifetime-class") == "job", "absent metadata must never be cached"
    assert res["direct"] == {}, f"direct non-proxy URL must stay untouched, got {res['direct']}"
    assert "x-oc-lifetime-class" not in res["err"], "session.get error must fail open with no header"
    for key in ("fork", "quick", "warm1", "warm2", "warm3", "un1", "un2", "direct", "err"):
        assert "x-oc-agent" not in res[key], f"x-oc-agent must never be emitted (seen in {key}: {res[key]})"


def test_at_pb11_billing_identity_hooks_match_billed_providers_and_no_secret_leak(tmp_path):
    """AT-PB11: plugins/billing-identity.ts registers hooks from allocator_providers.billed_providers()
    with zero secret leakage."""
    import allocator_providers as ap

    expected = list(ap.billed_providers())
    assert set(expected) == {"openai", "xai", "opencode-go", "openrouter"}

    plugin_url = (REPO / "plugins" / "billing-identity.ts").as_uri()
    billing_root = tmp_path / "billing"
    js = (
        f"import Plugin from {json.dumps(plugin_url)};\n"
        "import { readdir, readFile } from 'node:fs/promises';\n"
        "import { join } from 'node:path';\n"
        "const hooks = [];\n"
        "await Plugin.setup({\n"
        "  session: { hook: async (name, fn, filter) => { hooks.push({ name, fn, filter }); } },\n"
        "  integration: { connection: { active: async () => ({\n"
        "    type: 'credential', id: 'cred_safe01', method: 'oauth',\n"
        "    label: 'SECRET_LABEL@example.com', status: { message: 'SECRET_TOKEN_XYZ' },\n"
        "  }) } },\n"
        "});\n"
        "const oai = hooks.find(h => h.filter?.providerID === 'openai');\n"
        "await oai.fn({ sessionID: 'ses_b1', agent: 'quick-sol62-high', kind: 'primary',\n"
        "  model: { providerID: 'openai', id: 'gpt-6.2-sol' }, headers: { Authorization: 'Bearer SECRET_HDR' } });\n"
        "const root = process.env.OC_BILLING_IDENTITY_ROOT;\n"
        "let text = '';\n"
        "for (let i = 0; i < 100; i++) {\n"
        "  try {\n"
        "    const files = (await readdir(root)).filter(f => f.endsWith('.jsonl'));\n"
        "    if (files.length) { text = await readFile(join(root, files[0]), 'utf8'); if (text.trim()) break; }\n"
        "  } catch {}\n"
        "  await new Promise(r => setTimeout(r, 20));\n"
        "}\n"
        "console.log(JSON.stringify({ providers: hooks.map(h => h.filter?.providerID), text }));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        env={**os.environ, "OC_BILLING_IDENTITY_ROOT": str(billing_root)},
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"billing-identity.ts probe failed: {proc.stderr}\n{proc.stdout}"
    data = json.loads(proc.stdout.strip())
    assert data["providers"] == expected
    assert "cred_safe01" in data["text"]
    for secret in ("SECRET_LABEL", "SECRET_TOKEN_XYZ", "SECRET_HDR", "example.com"):
        assert secret not in data["text"], f"secret {secret!r} leaked into billing-identity JSONL"


def test_at_pb12_companion_schema_fail_closed_session_card_and_exact_12_plugins(tmp_path):
    """AT-PB12: companion-schema.ts throws CompanionSchemaError on corrupt/missing/wrong-schema
    JSON, session_metadata.schema.json:lifetime_classes == list(session_card.LIFETIME_CLASSES),
    and plugins/index.ts loads the exact 12 COMPANION_EXPECTED_PLUGIN_IDS (companion-schema.ts is
    NOT a 13th plugin)."""
    import opencode_server
    import session_card

    sm_path = REPO / "config" / "session_metadata.schema.json"
    assert sm_path.is_file(), f"missing {sm_path}"
    sm = json.loads(sm_path.read_text(encoding="utf-8"))
    assert sm["lifetime_classes"] == list(session_card.LIFETIME_CLASSES), (
        f"session_metadata.schema.json lifetime_classes drifted from session_card.LIFETIME_CLASSES"
    )

    # Fail-closed check for companion-schema.ts on a temp broken config root.
    staged = tmp_path / "broken_repo"
    (staged / "config").mkdir(parents=True)
    shutil.copytree(REPO / "plugins", staged / "plugins")
    (staged / "config" / "prompt_rules.json").write_text("{corrupt-json", encoding="utf-8")
    (staged / "config" / "command_memory_cap.json").write_text(
        json.dumps({"schema": "wrong-schema/99"}), encoding="utf-8"
    )

    cs_url = (staged / "plugins" / "companion-schema.ts").as_uri()
    js_fail = (
        f"import {{ CompanionSchemaError, resetSchemaCache, loadPromptRules, loadCommandMemoryCap, loadContextProfiles }} from {json.dumps(cs_url)};\n"
        "const results = {};\n"
        "for (const [label, fn] of [['corrupt', loadPromptRules], ['wrong_schema', loadCommandMemoryCap], ['missing', loadContextProfiles]]) {\n"
        "  resetSchemaCache();\n"
        "  try {\n"
        "    fn();\n"
        "    results[label] = 'NO_ERROR';\n"
        "  } catch (err) {\n"
        "    results[label] = err instanceof CompanionSchemaError ? 'CompanionSchemaError' : err?.name || String(err);\n"
        "  }\n"
        "}\n"
        "console.log(JSON.stringify(results));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_fail],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"companion-schema fail-closed probe failed: {proc.stderr}\n{proc.stdout}"
    assert json.loads(proc.stdout.strip()) == {
        "corrupt": "CompanionSchemaError",
        "wrong_schema": "CompanionSchemaError",
        "missing": "CompanionSchemaError",
    }

    # plugins/index.ts registers exact 12 COMPANION_EXPECTED_PLUGIN_IDS (companion-schema.ts is NOT a 13th plugin).
    index_url = (REPO / "plugins" / "index.ts").as_uri()
    js_bundle = (
        f"import Bundle from {json.dumps(index_url)};\n"
        "let statusHandler;\n"
        "const cleanup = await Bundle.setup({\n"
        "  session: { hook: async () => {}, get: async () => ({ data: {} }), context: async () => ({ data: [] }) },\n"
        "  tool: { transform: async () => {}, hook: async () => {} },\n"
        "  permission: { hook: async () => {} },\n"
        "  mcp: { transform: async () => {} },\n"
        "  shell: { hook: async () => {} },\n"
        "  model: { list: async () => ({ data: [] }) },\n"
        "  integration: { connection: { active: async () => undefined } },\n"
        "  event: { subscribe: () => ({ [Symbol.asyncIterator]: () => ({ next: async () => ({ done: true }) }) }) },\n"
        "  rpc: { register: async (def, impl) => { if (def.id === 'opencode-companion.source') statusHandler = impl.status; return { events: { emit: async () => {} }, emit: async () => {}, dispose: async () => {} }; } },\n"
        "});\n"
        "const st = await statusHandler();\n"
        "if (typeof cleanup === 'function') await cleanup();\n"
        "console.log(JSON.stringify(st.plugins));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_bundle],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "OC_BILLING_IDENTITY_ROOT": str(tmp_path / "billing-bundle"),
            "OC_STREAM_NATIVE_ROOT": str(tmp_path / "stream-bundle"),
        },
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"plugins/index.ts bundle load failed: {proc.stderr}\n{proc.stdout}"
    loaded_ids = json.loads(proc.stdout.strip())
    assert len(loaded_ids) == 12
    assert set(loaded_ids) == set(opencode_server.COMPANION_EXPECTED_PLUGIN_IDS)


def test_at_pb12_plugins_and_python_readers_cutover_and_readable_prose_boundary(tmp_path):
    """AT-PB12 (rev 4 Folds 3-7 + Grok A1):
    - config/prompt_rules.json owns readable_prose.{rule, reminder} ONLY (NO gpt_match key).
    - plugins/readable-prose.ts keeps GPT_FAMILIES/GPT_MODEL_IDS active and passes test_readable_prose.mjs.
    - scripts/oc_prose_probe.py reads config/prompt_rules.json directly.
    - oc_common.context_profiles, claude_headless/context.py, oc_provider_check.py read JSON configs directly.
    - context-status.ts, relay-leg-guard.ts, retired-conductor-guard.ts, command-memory-cap.ts run on JSON configs."""
    import oc_common
    import oc_prose_probe
    import oc_provider_check
    import transport_routes as tr

    assert oc_prose_probe is not None

    # 1. readable-prose.ts + prompt_rules.json + oc_prose_probe.py (rev 4 Fold 7 / Grok A1).
    pr_path = REPO / "config" / "prompt_rules.json"
    assert pr_path.is_file(), f"missing {pr_path}"
    pr = json.loads(pr_path.read_text(encoding="utf-8"))
    assert pr.get("schema") == "prompt-rules/1"
    assert "gpt_match" not in pr and "gpt_match" not in (pr.get("readable_prose") or {}), (
        "config/prompt_rules.json must NOT contain gpt_match"
    )
    rule_text = pr["readable_prose"]["rule"]
    reminder_text = pr["readable_prose"]["reminder"]
    assert isinstance(rule_text, str) and "WORD SPACING IS REQUIRED" in rule_text
    assert isinstance(reminder_text, str) and "WORD BOUNDARY AUDIT" in reminder_text

    # plugins/readable-prose.ts keeps inline GPT_FAMILIES/GPT_MODEL_IDS intact through PB-P5 (AP-P4 owns their deletion).
    rp_src = (REPO / "plugins" / "readable-prose.ts").read_text(encoding="utf-8")
    assert "GPT_FAMILIES" in rp_src and "GPT_MODEL_IDS" in rp_src, (
        "PB-P5 must keep GPT_FAMILIES/GPT_MODEL_IDS active in plugins/readable-prose.ts until AP-P4"
    )
    assert "companion-schema" in rp_src, "plugins/readable-prose.ts must load rule/reminder via companion-schema.ts"

    # scripts/test_readable_prose.mjs must pass cleanly!
    rp_test = subprocess.run(
        ["node", "--test", str(SCRIPTS / "test_readable_prose.mjs")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert rp_test.returncode == 0, f"test_readable_prose.mjs failed: {rp_test.stderr}\n{rp_test.stdout}"

    # oc_prose_probe.py reads config/prompt_rules.json directly (no export const regex scraper).
    probe_src = (SCRIPTS / "oc_prose_probe.py").read_text(encoding="utf-8")
    assert "export const" not in probe_src, "oc_prose_probe.py must retire its export const regex scraper"
    assert "prompt_rules.json" in probe_src

    # 2. oc_common.context_profiles + claude_headless/context.py + oc_provider_check.py.
    cp_path = REPO / "config" / "context_profiles.json"
    assert cp_path.is_file(), f"missing {cp_path}"
    cp_data = json.loads(cp_path.read_text(encoding="utf-8"))
    profiles = oc_common.context_profiles()
    expected_profiles = cp_data["profiles"] if isinstance(cp_data, dict) and "profiles" in cp_data else cp_data
    assert profiles == expected_profiles and len(profiles) >= 10

    ctx_src = (SCRIPTS / "claude_headless" / "context.py").read_text(encoding="utf-8")
    assert "context_profiles.json" in ctx_src, (
        "scripts/claude_headless/context.py profile_authority must point to config/context_profiles.json"
    )

    pchk_src = (SCRIPTS / "oc_provider_check.py").read_text(encoding="utf-8")
    assert "ast.parse" not in pchk_src, "oc_provider_check.py must delete its AST proxy scraper"
    assert "<context-profiles>" not in pchk_src, "oc_provider_check.py must delete its TS profile scraper"
    assert not hasattr(oc_provider_check, "DIRECT_ON_PURPOSE"), "oc_provider_check.DIRECT_ON_PURPOSE must be deleted"
    assert tr.direct_on_purpose_map()["xai"] == "direct on purpose: a used-up Grok pool must reach the Sol fallback at once"

    # 3. Remaining plugins execute cleanly via companion-schema.ts in Node v24.
    js_plugins = (
        f"import ContextStatus from {json.dumps((REPO / 'plugins' / 'context-status.ts').as_uri())};\n"
        f"import {{ serviceRefusal, relayScope }} from {json.dumps((REPO / 'plugins' / 'relay-leg-guard.ts').as_uri())};\n"
        f"import {{ mutatingVerb, conductorProgram }} from {json.dumps((REPO / 'plugins' / 'retired-conductor-guard.ts').as_uri())};\n"
        f"import {{ setupCommandMemoryCap }} from {json.dumps((REPO / 'plugins' / 'command-memory-cap.ts').as_uri())};\n"
        "let ctxTool;\n"
        "await ContextStatus.setup({\n"
        "  tool: { transform: async (fn) => fn({ add: (def) => { ctxTool = def; } }) },\n"
        "  session: { get: async () => ({ data: { model: { providerID: 'openai', id: 'gpt-6.2-sol' }, metadata: {} } }),\n"
        "             context: async () => ({ data: [{ type: 'assistant', tokens: { input: 100000 }, model: { providerID: 'openai', id: 'gpt-6.2-sol' } }] }) },\n"
        "  model: { list: async () => ({ data: [{ providerID: 'openai', id: 'gpt-6.2-sol', limit: { context: 872000 } }] }) },\n"
        "});\n"
        "const csOut = await ctxTool.execute({}, { sessionID: 'ses_cs1', agent: 'quick-sol62-high' });\n"
        "const refRestart = serviceRefusal('bash scripts/restart_oc_server.sh --activate');\n"
        "const refSystemctl = serviceRefusal('systemctl --user restart oc-engine');\n"
        "const refSafe = serviceRefusal('pytest scripts/test_pb_p5_plugins_scrapers.py');\n"
        "const mutEdit = mutatingVerb('workflowy_node', { verb: 'edit' });\n"
        "const mutRead = mutatingVerb('workflowy_node', { verb: 'read' });\n"
        "const prog = conductorProgram({ lifetime_class: 'conductor', program: '[ap:TE5SN4]' });\n"
        "const badProg = conductorProgram({ lifetime_class: 'job', program: '[ap:TE5SN4]' });\n"
        "let capHooked = false;\n"
        "await setupCommandMemoryCap({ shell: { hook: async () => { capHooked = true; } } });\n"
        "console.log(JSON.stringify({\n"
        "  csOk: csOut?.metadata?.effectiveWindow === 872000 && typeof csOut?.content === 'string',\n"
        "  refRestart: Boolean(refRestart),\n"
        "  refSystemctl: Boolean(refSystemctl),\n"
        "  refSafe,\n"
        "  mutEdit,\n"
        "  mutRead,\n"
        "  prog,\n"
        "  badProg,\n"
        "  capHooked,\n"
        "}));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_plugins],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"plugin runtime check failed: {proc.stderr}\n{proc.stdout}"
    res = json.loads(proc.stdout.strip())
    assert res["csOk"] is True
    assert res["refRestart"] is True and res["refSystemctl"] is True and res["refSafe"] is None
    assert res["mutEdit"] == {"family": "node", "verb": "edit"} and res["mutRead"] is None
    assert res["prog"] == "[ap:TE5SN4]" and res["badProg"] is None
    assert res["capHooked"] is True
