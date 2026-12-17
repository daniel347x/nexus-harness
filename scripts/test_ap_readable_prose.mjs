// Upfront immutable Node acceptance tests for Tail Packet 2 · AP-P4 (AT-AP07 plugin seam).
// LOCKED contract: [ap:TYHEJP] rev 5 (§0 AP-Q1 A1, §1.1, §1.3 H11, §4 AP-P4, §5 AT-AP07).
// Standalone file beside existing scripts/test_readable_prose.mjs (zero merge conflict with PB-P5).
import test from "node:test"
import assert from "node:assert/strict"
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath, pathToFileURL } from "node:url"

const REPO = fileURLToPath(new URL("..", import.meta.url))
const MODELS_JSON = join(REPO, "config", "models.json")
const PROMPT_RULES_JSON = join(REPO, "config", "prompt_rules.json")
const PLUGINS_DIR = join(REPO, "plugins")

async function stagePlugins(modelsObj, promptRulesObj) {
  const dir = await mkdtemp(join(tmpdir(), "ap-readable-prose-"))
  await mkdir(join(dir, "config"), { recursive: true })
  await cp(PLUGINS_DIR, join(dir, "plugins"), { recursive: true })
  await writeFile(
    join(dir, ".published-source.json"),
    JSON.stringify({
      schema: 1,
      repository: "opencode-companion",
      remote: "origin",
      branch: "main",
      commit: "0".repeat(40),
      tree: "1".repeat(40),
      root: dir,
      checkout: dir,
      mode: "published",
    }) + "\n",
    "utf8",
  )
  if (modelsObj !== undefined) {
    const raw = typeof modelsObj === "string" ? modelsObj : JSON.stringify(modelsObj, null, 2) + "\n"
    await writeFile(join(dir, "config", "models.json"), raw, "utf8")
  }
  if (promptRulesObj !== undefined) {
    const raw = typeof promptRulesObj === "string" ? promptRulesObj : JSON.stringify(promptRulesObj, null, 2) + "\n"
    await writeFile(join(dir, "config", "prompt_rules.json"), raw, "utf8")
  }
  return dir
}

test("AT-AP07: companion-schema.ts exports loadModelsCatalog() reading config/models.json and fails closed on bad schema", async () => {
  const modelsRaw = JSON.parse(await readFile(MODELS_JSON, "utf8"))
  const rulesRaw = JSON.parse(await readFile(PROMPT_RULES_JSON, "utf8"))
  assert.equal(modelsRaw.schema, "models-catalog/1")

  const okDir = await stagePlugins(modelsRaw, rulesRaw)
  try {
    const schemaMod = await import(pathToFileURL(join(okDir, "plugins", "companion-schema.ts")).href)
    assert.equal(typeof schemaMod.loadModelsCatalog, "function", "companion-schema.ts must export loadModelsCatalog()")
    const cat = schemaMod.loadModelsCatalog()
    assert.equal(cat.schema, "models-catalog/1")
    assert.equal(cat.gpt_readable_prose.provider_id, "openai")
    assert.ok(Array.isArray(cat.gpt_readable_prose.families) && cat.gpt_readable_prose.families.length > 0)
    assert.ok(Array.isArray(cat.gpt_readable_prose.model_ids) && cat.gpt_readable_prose.model_ids.length > 0)
  } finally {
    await rm(okDir, { recursive: true, force: true })
  }

  const badDir = await stagePlugins({ ...modelsRaw, schema: "models-catalog/999" }, rulesRaw)
  try {
    const badSchemaMod = await import(pathToFileURL(join(badDir, "plugins", "companion-schema.ts")).href)
    assert.throws(
      () => badSchemaMod.loadModelsCatalog(),
      (err) => err && err.name === "CompanionSchemaError",
      "loadModelsCatalog() must fail closed with CompanionSchemaError on wrong schema",
    )
  } finally {
    await rm(badDir, { recursive: true, force: true })
  }
})

test("AT-AP07: readable-prose.ts reads gpt_readable_prose strictly from config/models.json (zero inline literals, zero gpt_match in prompt_rules.json)", async () => {
  const modelsRaw = JSON.parse(await readFile(MODELS_JSON, "utf8"))
  const rulesRaw = JSON.parse(await readFile(PROMPT_RULES_JSON, "utf8"))

  // A1: config/prompt_rules.json owns rule and reminder ONLY — zero gpt_match copy
  assert.equal("gpt_match" in rulesRaw, false, "config/prompt_rules.json must not carry top-level gpt_match")
  assert.equal(
    "gpt_match" in (rulesRaw.readable_prose || {}),
    false,
    "config/prompt_rules.json:readable_prose must not carry gpt_match",
  )

  // Static check: no inline hardcoded GPT_FAMILIES / GPT_MODEL_IDS literals in plugins/readable-prose.ts
  const src = await readFile(join(PLUGINS_DIR, "readable-prose.ts"), "utf8")
  assert.doesNotMatch(
    src,
    /GPT_FAMILIES\s*=\s*new\s+Set\(\s*\[/,
    "plugins/readable-prose.ts must not keep inline hardcoded GPT_FAMILIES literal",
  )
  assert.doesNotMatch(
    src,
    /GPT_MODEL_IDS\s*=\s*new\s+Set\(\s*\[/,
    "plugins/readable-prose.ts must not keep inline hardcoded GPT_MODEL_IDS literal",
  )
  assert.match(src, /loadModelsCatalog/, "plugins/readable-prose.ts must read gpt_readable_prose via loadModelsCatalog()")

  // Single-edit synthetic propagation witness: add synthetic family + model_id to temp config/models.json ONLY
  const synthModels = structuredClone(modelsRaw)
  synthModels.gpt_readable_prose.families = ["gpt-synth-fam"]
  synthModels.gpt_readable_prose.model_ids = ["gpt-9-synth"]

  const staged = await stagePlugins(synthModels, rulesRaw)
  try {
    const mod = await import(pathToFileURL(join(staged, "plugins", "readable-prose.ts")).href)
    assert.equal(mod.isGptModel({ providerID: "openai", id: "gpt-9-synth" }), true)
    assert.equal(mod.isGptModel({ providerID: "openai", id: "any-id", family: "gpt-synth-fam" }), true)
    // Old hardcoded IDs must NOT match once removed from temp models.json!
    assert.equal(mod.isGptModel({ providerID: "openai", id: "gpt-6.1-sol" }), false)
    assert.equal(mod.isGptModel({ providerID: "openai", id: "any-id", family: "gpt-sol" }), false)
    // Non-openai provider stays rejected
    assert.equal(mod.isGptModel({ providerID: "openrouter", id: "gpt-9-synth" }), false)
  } finally {
    await rm(staged, { recursive: true, force: true })
  }
})
