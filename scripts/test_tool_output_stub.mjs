// Offline tests for plugins/tool-output-stub.ts (foreground execute.after + background shell completion guard).
// node --test scripts/test_tool_output_stub.mjs
import assert from "node:assert/strict"
import { createHash } from "node:crypto"
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { basename, join } from "node:path"
import test from "node:test"
import Plugin, {
  GUARD_BYTES,
  SAMPLE_CHARS,
  guardBackgroundShells,
  saveFull,
  setupToolOutputStub,
  stubText,
} from "../plugins/tool-output-stub.ts"

const sha256 = (text) => createHash("sha256").update(Buffer.from(text, "utf8")).digest("hex")

function bgShellMessage({
  id = "msg_bg_1",
  shellID = "sh_1b9d66e20001Rfs25yXDxiNam1",
  command = "bash scripts/run_tests.sh scripts/test_foo.py",
  attrState = "completed",
  body = "ok",
  metadata = { source: "shell", shellID, jobID: shellID, state: "completed", truncated: false, exit: 0 },
  prefix = "",
  legacy = false,
  extraParts = [],
} = {}) {
  const xml = legacy
    ? `${prefix}<shell id="${shellID}" state="${attrState}" command="${command}">\n${body}\n</shell>`
    : `${prefix}<background-result kind="shell" id="${shellID}" state="${attrState}" command="${command}">\n${body}\n</background-result>`
  return {
    id,
    role: "user",
    content: [{ type: "text", text: xml }, ...extraParts],
    metadata,
  }
}

function makeTempDir(t) {
  const dir = mkdtempSync(join(tmpdir(), "tool-output-stub-test-"))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  return dir
}

function makeFakeContext() {
  const toolHooks = new Map()
  const sessionHooks = new Map()
  return {
    toolHooks,
    sessionHooks,
    ctx: {
      tool: {
        hook: async (name, cb) => {
          toolHooks.set(name, [...(toolHooks.get(name) ?? []), cb])
        },
      },
      session: {
        hook: async (name, cb) => {
          sessionHooks.set(name, [...(sessionHooks.get(name) ?? []), cb])
        },
      },
    },
  }
}

function unwrapStub(message) {
  const text = message.content[0].text
  const m = /^<background-result kind="shell" id="[^"]*" state="([^"]*)" command="[^"]*">\n([\s\S]*)\n<\/background-result>$/.exec(text)
  assert.ok(m, `expected <background-result> wrapper, got:\n${text.slice(0, 200)}`)
  return { attrState: m[1], stub: m[2], firstLine: m[2].split("\n")[0] }
}

test("default export registers execute.after and session context/compaction/generate hooks", async () => {
  assert.equal(Plugin.id, "opencode-companion.tool-output-guard")
  const { ctx, toolHooks, sessionHooks } = makeFakeContext()
  await Plugin.setup(ctx)
  assert.equal(toolHooks.get("execute.after")?.length, 1)
  assert.equal(sessionHooks.get("context")?.length, 1)
  assert.equal(sessionHooks.get("compaction")?.length, 1)
  assert.equal(sessionHooks.get("generate")?.length, 1)

  // Defensive: tool-only mock context without ctx.session still succeeds.
  const toolOnly = makeFakeContext()
  await setupToolOutputStub({ tool: toolOnly.ctx.tool })
  assert.equal(toolOnly.toolHooks.get("execute.after")?.length, 1)
})

test("completions at or under 51,200 bytes and non-shell messages pass through unchanged", (t) => {
  const dir = makeTempDir(t)
  const exact = "a".repeat(GUARD_BYTES)
  const smallMsg = bgShellMessage({ body: exact })
  const humanFake = {
    id: "msg_human",
    role: "user",
    content: [{ type: "text", text: `<background-result kind="shell" id="sh_x" state="completed" command="x">\n${"z".repeat(GUARD_BYTES + 100)}\n</background-result>` }],
  }
  const subagent = {
    id: "msg_sub",
    role: "user",
    content: [{ type: "text", text: "y".repeat(GUARD_BYTES + 500) }],
    metadata: { source: "subagent", state: "completed" },
  }
  const messages = Object.freeze([smallMsg, humanFake, subagent])
  const event = { messages }
  guardBackgroundShells(event, { dir })
  assert.equal(event.messages, messages, "array reference stays identical when nothing is stubbed")
  assert.equal(readdirSync(dir).length, 0, "no file written when nothing exceeds threshold")
})

test("oversized completed exit 0 completion saves full bytes, matching SHA-256, tail sample, and stays deterministic", (t) => {
  const dir = makeTempDir(t)
  // Multibyte UTF-8 characters ensure byte length (not UTF-16 code units) drives the guard and digest.
  const tailMarker = "TAIL_MARKER_END_LINE_✓"
  const body = `${"line-α-0123456789\n".repeat(3200)}${tailMarker}\n`
  const expectedBytes = Buffer.byteLength(body, "utf8")
  assert.ok(expectedBytes > GUARD_BYTES)
  const expectedDigest = sha256(body)

  const original = bgShellMessage({ body })
  const beforeMessages = Object.freeze([original])
  const event1 = { messages: beforeMessages }
  guardBackgroundShells(event1, { dir })

  assert.notEqual(event1.messages, beforeMessages, "copies messages array without mutating input")
  assert.equal(beforeMessages[0], original, "original message object untouched")

  const { attrState, stub, firstLine } = unwrapStub(event1.messages[0])
  assert.equal(attrState, "completed")
  assert.match(firstLine, /^\[OVERSIZED BACKGROUND SHELL OUTPUT — completed, exit 0\] Full output: /)
  assert.ok(firstLine.includes(`${expectedBytes.toLocaleString("en-US")} bytes`))
  assert.ok(stub.includes(`SHA-256: ${expectedDigest}`))
  assert.ok(stub.includes("State: completed | Exit: 0"))
  assert.ok(stub.includes("Command: bash scripts/run_tests.sh scripts/test_foo.py"))
  assert.ok(stub.includes("Read the file SELECTIVELY"))
  assert.ok(stub.includes("tail -n 80"))
  assert.ok(stub.includes("Do NOT re-run the background command."))
  assert.ok(stub.includes(tailMarker), "tail sample shows end of output")

  const pathMatch = /^Saved to: (.+)$/m.exec(stub)
  assert.ok(pathMatch)
  const savedPath = pathMatch[1]
  assert.match(basename(savedPath), /^tool_[0-9a-f]{12}/, "filename matches OpenCode 7-day cleanup regex")
  const diskBytes = readFileSync(savedPath)
  assert.equal(diskBytes.length, expectedBytes)
  assert.equal(diskBytes.toString("utf8"), body, "retained file holds every original byte")
  assert.equal(createHash("sha256").update(diskBytes).digest("hex"), expectedDigest)

  // Deterministic across subsequent turns / server restarts (prompt-cache & continuation stability).
  const event2 = { messages: [bgShellMessage({ body })] }
  guardBackgroundShells(event2, { dir })
  assert.equal(event2.messages[0].content[0].text, event1.messages[0].content[0].text)
  assert.equal(readdirSync(dir).length, 1, "reuses existing content-addressed file without duplicating")

  // Idempotent if run again on the already-stubbed event.
  const stubbedMessages = event1.messages
  guardBackgroundShells(event1, { dir })
  assert.equal(event1.messages, stubbedMessages)
})

test("non-zero exit puts failure on the stub's first line in plain words", (t) => {
  const dir = makeTempDir(t)
  const body = `${"ok line\n".repeat(64000)}FAILED scripts/test_foo.py::test_bar - AssertionError: expected 200, got 500\n\nExit code: 1`
  assert.ok(Buffer.byteLength(body, "utf8") > 500_000)
  const event = {
    messages: [
      bgShellMessage({
        body,
        metadata: { source: "shell", shellID: "sh_fail", jobID: "sh_fail", state: "completed", truncated: false, exit: 1 },
      }),
    ],
  }
  guardBackgroundShells(event, { dir })
  const { attrState, stub, firstLine } = unwrapStub(event.messages[0])
  assert.equal(attrState, "completed")
  assert.match(firstLine, /^\[OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: completed, exit 1\]/)
  assert.ok(stub.includes("State: completed | Exit: 1"))
  assert.ok(stub.includes("AssertionError: expected 200, got 500"))
  assert.ok(stub.includes(`SHA-256: ${sha256(body)}`))
})

test("error, cancelled, killed, signal, and timeout states all announce failure on line 1", (t) => {
  const dir = makeTempDir(t)
  const body = "x".repeat(GUARD_BYTES + 10)
  const cases = [
    {
      name: "error state",
      attrState: "error",
      metadata: { source: "shell", shellID: "sh_e", state: "error" },
      expectAttr: "error",
      expectFirst: /^\[OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: error, exit unknown\]/,
      expectStateLine: "State: error | Exit: unknown",
    },
    {
      name: "cancelled job",
      attrState: "cancelled",
      metadata: { source: "shell", shellID: "sh_c", state: "cancelled" },
      expectAttr: "killed",
      expectFirst: /^\[OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: killed \(cancelled\), exit unknown\]/,
      expectStateLine: "State: killed (cancelled) | Exit: unknown",
    },
    {
      name: "killed by signal (OpenCode marks job state completed with signal)",
      attrState: "completed",
      metadata: { source: "shell", shellID: "sh_s", state: "completed", signal: "SIGKILL" },
      expectAttr: "killed",
      expectFirst: /^\[OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: killed \(signal SIGKILL\), exit unknown\]/,
      expectStateLine: "State: killed (signal SIGKILL) | Exit: unknown",
    },
    {
      name: "timed out with signal",
      attrState: "completed",
      metadata: { source: "shell", shellID: "sh_t", state: "completed", timeout: true, signal: "SIGTERM" },
      expectAttr: "killed",
      expectFirst: /^\[OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: killed \(timed out, signal SIGTERM\), exit unknown\]/,
      expectStateLine: "State: killed (timed out, signal SIGTERM) | Exit: unknown",
    },
    {
      name: "process daemon stopped (killed: true)",
      attrState: "completed",
      metadata: { source: "shell", shellID: "sh_k", state: "completed", killed: true },
      expectAttr: "killed",
      expectFirst: /^\[OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: killed, exit unknown\]/,
      expectStateLine: "State: killed | Exit: unknown",
    },
  ]

  for (const tc of cases) {
    const event = { messages: [bgShellMessage({ body, attrState: tc.attrState, metadata: tc.metadata })] }
    guardBackgroundShells(event, { dir })
    const { attrState, stub, firstLine } = unwrapStub(event.messages[0])
    assert.equal(attrState, tc.expectAttr, tc.name)
    assert.match(firstLine, tc.expectFirst, tc.name)
    assert.ok(stub.includes(tc.expectStateLine), tc.name)
  }
})

test("unknown exit, missing metadata fields, and intermediate states are surfaced on line 1 and never shown as final", (t) => {
  const dir = makeTempDir(t)
  const body = "u".repeat(GUARD_BYTES + 20)

  // 1. Restart-recovered completed shell where OpenCode omits metadata.exit: never assumed exit 0.
  const recovered = {
    messages: [
      bgShellMessage({
        body,
        metadata: { source: "shell", shellID: "sh_rec", jobID: "sh_rec", state: "completed" },
      }),
    ],
  }
  guardBackgroundShells(recovered, { dir })
  {
    const { stub, firstLine } = unwrapStub(recovered.messages[0])
    assert.match(firstLine, /^\[OVERSIZED BACKGROUND SHELL OUTPUT — STATUS UNKNOWN: completed, exit unknown\]/)
    assert.ok(stub.includes("State: completed | Exit: unknown"))
  }

  // 2. Intermediate state ("running"): never presented as final, even if exit is missing or 0.
  const intermediate = {
    messages: [
      bgShellMessage({
        body,
        attrState: "running",
        metadata: { source: "shell", shellID: "sh_run", state: "running" },
      }),
    ],
  }
  guardBackgroundShells(intermediate, { dir })
  {
    const { attrState, stub, firstLine } = unwrapStub(intermediate.messages[0])
    assert.equal(attrState, "unknown", "outer XML attribute never claims running is final")
    assert.match(firstLine, /^\[OVERSIZED BACKGROUND SHELL OUTPUT — STATUS UNKNOWN: state unknown \(intermediate "running"\), exit unknown\]/)
    assert.ok(stub.includes('State: unknown (intermediate "running") | Exit: unknown'))
  }

  // 3. Intermediate state paired with non-zero exit still announces failure on line 1.
  const intermediateFail = {
    messages: [
      bgShellMessage({
        body,
        attrState: "running",
        metadata: { source: "shell", shellID: "sh_run2", state: "running", exit: 2 },
      }),
    ],
  }
  guardBackgroundShells(intermediateFail, { dir })
  {
    const { attrState, firstLine } = unwrapStub(intermediateFail.messages[0])
    assert.equal(attrState, "unknown")
    assert.match(firstLine, /^\[OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: state unknown \(intermediate "running"\), exit 2\]/)
  }

  // 4. Unwrapped synthetic shell message with no state/exit/command metadata still guards cleanly.
  const unwrapped = {
    messages: [{ id: "msg_raw", role: "user", content: body, metadata: { source: "shell" } }],
  }
  guardBackgroundShells(unwrapped, { dir })
  const rawStub = unwrapped.messages[0].content[0].text
  assert.match(rawStub.split("\n")[0], /^\[OVERSIZED BACKGROUND SHELL OUTPUT — STATUS UNKNOWN: state unknown, exit unknown\]/)
  assert.ok(rawStub.includes("Command: unknown"))
  assert.ok(rawStub.includes(`SHA-256: ${sha256(body)}`))
})

test("handles commands with quotes/redirects/newlines, embedded closing tags, user prefix, legacy tag, and non-text parts", (t) => {
  const dir = makeTempDir(t)
  const trickyCommand = 'bash -lc "echo \'hi\' > /tmp/x\nprintf done"'
  const body = `prefix </background-result> mid\n${"q".repeat(GUARD_BYTES + 50)}\nfinal-line`
  const extraPart = { type: "media", filename: "shot.png" }

  const event = {
    messages: [
      bgShellMessage({
        command: trickyCommand,
        body,
        prefix: "The following shell command was executed by the user:\n",
        extraParts: [extraPart],
      }),
      bgShellMessage({
        id: "msg_legacy",
        body,
        legacy: true,
        metadata: { source: "shell", shellID: "sh_old", state: "completed", exit: 0 },
      }),
    ],
  }
  guardBackgroundShells(event, { dir })

  const firstText = event.messages[0].content[0].text
  assert.ok(firstText.startsWith("The following shell command was executed by the user:\n<background-result kind=\"shell\""))
  assert.ok(firstText.includes(`SHA-256: ${sha256(body)}`))
  assert.ok(firstText.includes("final-line"))
  assert.deepEqual(event.messages[0].content[1], extraPart, "non-text parts preserved")

  const secondText = event.messages[1].content[0].text
  assert.ok(secondText.startsWith("<shell id=\""))
  assert.ok(secondText.endsWith("\n</shell>"))
  assert.ok(secondText.includes(`SHA-256: ${sha256(body)}`))
})

test("guard failure fails open and passes original completion through unchanged", (t) => {
  const dir = makeTempDir(t)
  const body = "f".repeat(GUARD_BYTES + 100)
  const msg = bgShellMessage({ body })
  const originalText = msg.content[0].text

  // 1. Explicit saver failure (e.g. ENOSPC).
  const event1 = { messages: [msg] }
  guardBackgroundShells(event1, {
    save: () => {
      throw new Error("ENOSPC: no space left on device")
    },
  })
  assert.equal(event1.messages[0].content[0].text, originalText)

  // 2. Real filesystem failure (target dir is an existing regular file).
  const notADir = join(dir, "blocker-file")
  writeFileSync(notADir, "block")
  const event2 = { messages: [msg] }
  guardBackgroundShells(event2, { dir: notADir })
  assert.equal(event2.messages[0].content[0].text, originalText)

  // 3. Compaction and generate hooks also run the guard and fail open.
  const fake = makeFakeContext()
  return setupToolOutputStub(fake.ctx, { dir }).then(() => {
    for (const hookName of ["context", "compaction", "generate"]) {
      const ev = { messages: [bgShellMessage({ body })] }
      fake.sessionHooks.get(hookName)[0](ev)
      assert.ok(ev.messages[0].content[0].text.includes(`SHA-256: ${sha256(body)}`), hookName)
    }
  })
})

test("foreground execute.after shares saveFull and stubText with unchanged policy", async (t) => {
  const dir = makeTempDir(t)
  const { ctx, toolHooks } = makeFakeContext()
  await setupToolOutputStub(ctx, { dir })
  const after = toolHooks.get("execute.after")[0]

  // Under threshold: unchanged, truncated=false.
  const small = { status: "completed", tool: "shell", result: { content: [{ type: "text", text: "ok" }] } }
  after(small)
  assert.equal(small.result.content[0].text, "ok")
  assert.equal(small.result.metadata.truncated, false)

  // Over threshold for foreground shell: tail sample, saved under tool_*_guard.txt, output deleted.
  const bigText = `${"row\n".repeat(15000)}FG_END_ERROR`
  const big = { status: "completed", tool: "shell", result: { content: [{ type: "text", text: bigText }], output: { raw: true } } }
  after(big)
  assert.equal(big.result.metadata.truncated, true)
  assert.equal(big.result.metadata.stubbed, true)
  assert.equal(big.result.metadata.stubDirection, "tail")
  assert.equal("output" in big.result, false)
  assert.match(basename(big.result.metadata.outputPath), /^tool_[0-9a-f]{12}.*_guard\.txt$/)
  assert.equal(readFileSync(big.result.metadata.outputPath, "utf8"), bigText)
  assert.ok(big.result.content[0].text.startsWith("[OVERSIZED TOOL OUTPUT — shell]"))
  assert.ok(big.result.content[0].text.includes("FG_END_ERROR"))

  // Exempt tool (`read`) and Workflowy `node.read` pass through; `workflowy_node scry` is guarded at 50 KB.
  const readEv = { status: "completed", tool: "read", result: { content: [{ type: "text", text: bigText }] } }
  after(readEv)
  assert.equal(readEv.result.content[0].text, bigText)

  const wfRead = { status: "completed", tool: "workflowy_node", input: { verb: "read" }, result: { content: [{ type: "text", text: bigText }] } }
  after(wfRead)
  assert.equal(wfRead.result.content[0].text, bigText)

  const wfScry = { status: "completed", tool: "workflowy_node", input: { verb: "scry" }, result: { content: [{ type: "text", text: bigText }] } }
  after(wfScry)
  assert.equal(wfScry.result.metadata.stubbed, true)
  assert.equal(wfScry.result.metadata.stubDirection, "head")

  // Shared helpers produce expected defaults directly.
  const directSaved = saveFull("hello", { dir })
  assert.equal(directSaved.sha256, sha256("hello"))
  assert.equal(directSaved.bytes, 5)
  assert.ok(stubText("shell", "a".repeat(SAMPLE_CHARS + 5), SAMPLE_CHARS + 5, "why", directSaved.path).includes("…\n"))

  // Foreground execute.after also fails open on save failure.
  const failing = makeFakeContext()
  await setupToolOutputStub(failing.ctx, {
    save: () => {
      throw new Error("disk full")
    },
  })
  const fgFailEv = { status: "completed", tool: "shell", result: { content: [{ type: "text", text: bigText }] } }
  failing.toolHooks.get("execute.after")[0](fgFailEv)
  assert.equal(fgFailEv.result.content[0].text, bigText)
})

test("multibyte UTF-8 threshold counts bytes, and composes identically in either order with readable-prose", async (t) => {
  const dir = makeTempDir(t)
  // 20,000 × 3-byte char = 60,000 UTF-8 bytes (> 51,200) while JS string length is only 20,000 (< 51,200).
  const body = "✓".repeat(20_000)
  assert.ok(body.length < GUARD_BYTES && Buffer.byteLength(body, "utf8") > GUARD_BYTES)

  const { applyReadableProse } = await import("../plugins/readable-prose.ts")
  const makeEvent = () => ({
    model: { providerID: "openai", id: "gpt-6.1-sol" },
    system: [],
    messages: [bgShellMessage({ body, metadata: { source: "shell", shellID: "sh_u8", state: "completed", exit: 1 } })],
  })

  const a = makeEvent()
  guardBackgroundShells(a, { dir })
  applyReadableProse(a)

  const b = makeEvent()
  applyReadableProse(b)
  guardBackgroundShells(b, { dir })

  assert.equal(a.messages.length, 2)
  assert.deepEqual(a.messages, b.messages, "identical result regardless of context-hook registration order")
  assert.match(unwrapStub(a.messages[1]).firstLine, /^\[OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: completed, exit 1\]/)
})
