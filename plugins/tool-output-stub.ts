/**
 * tool-output-stub.ts — THE tool-output guard (OpenCode plugin).
 *
 * Policy, decided by Dan:
 *   • Workflowy MCP tools (`workflowy_*`) pass through WHOLE, up to a 2 MB backstop,
 *     EXCEPT `workflowy_node` with verb `scry` or `export`, which keep the 50 KB guard.
 *   • Every other MCP tool (ssh-gpu1 …) keeps the 50 KB guard.
 *   • Built-in tools keep the 50 KB guard. `read` is exempt: it pages itself (offset/limit).
 *   • Background shell completions (synthetic messages with `metadata.source === "shell"`)
 *     keep the same 50 KB guard: saved byte-for-byte to our own file in `tool-output` with
 *     SHA-256 digest, final state, exit status (never hiding a failure or unknown status),
 *     command, and a tail sample.
 * An oversized result is saved to OpenCode's tool-output directory, under OpenCode's own
 * file naming so its 7-day cleanup removes it, and replaced by a compact stub: the totals,
 * the path, and a sample (the tail for `shell`, whose errors are at the end; the head for
 * the rest). Nothing else of it enters the agent's context.
 *
 * How it works:
 *   • Foreground tools: the `execute.after` hook receives each completed tool result, mutable,
 *     BEFORE OpenCode's own truncation (ToolOutput.truncate in session/runner/step.ts), and
 *     that truncation leaves alone any result whose `metadata.truncated` is set. The guard
 *     decides by size alone, whatever a tool reported about itself, and always sets the flag:
 *     `false` (or the tool's own value) when the result passes, `true` with `outputPath` when
 *     it stubs. OpenCode's limits in config/opencode.json (`tool_output`) are set high on
 *     purpose: they apply only where this guard does not (`read`), and to `shell`'s own capture.
 *   • Background shell completions: `ShellTool.notify` admits a `synthetic` message directly
 *     (no `execute.after` or `session.prompt` hook runs), which `SessionModelRequest.baseTranscript`
 *     exposes to `session.context`, `session.compaction` and `session.generate` hooks with its
 *     stored `metadata` attached. Those hooks replace oversized shell notices before the model
 *     request is built, writing a content-addressed `tool_<sha256>_bg_guard.txt` copy so every
 *     turn, fork and restart emits the exact same stub and keeps prompt caches hitting.
 *
 * Never throws: a guard failure leaves the result or completion as OpenCode produced it.
 */
import { createHash, randomBytes } from "node:crypto"
import { existsSync, mkdirSync, renameSync, statSync, unlinkSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

export const GUARD_BYTES = 51_200
const WORKFLOWY_BACKSTOP_BYTES = 2 * 1024 * 1024
const WORKFLOWY_PREFIX = "workflowy_"
// Workflowy tool → verbs that keep the ordinary guard (bulk dumps an agent should not swallow whole).
const GUARDED_WORKFLOWY_VERBS: Record<string, Set<string>> = {
  workflowy_node: new Set(["scry", "export"]),
}
const EXEMPT_TOOLS = new Set(["read"])
const TAIL_TOOLS = new Set(["shell"])
export const SAMPLE_CHARS = 600
const MAX_COMMAND_DISPLAY = 400
const MAX_COMMAND_ATTR = 500
const TOOL_OUTPUT_DIR = join(homedir(), ".local", "share", "opencode", "tool-output")
const BG_SHELL_NOTICE_RE =
  /^(The following shell command was executed by the user:\n)?<(background-result kind="shell"|shell) id="([^"\n]*)" state="([^"\n]*)" command="([\s\S]*?)">\n([\s\S]*)\n<\/(background-result|shell)>$/

type Content = { type: string; text?: string; [key: string]: unknown }
export type SavedOutput = { path: string; sha256: string; bytes: number }
export type SaveOptions = { dir?: string; deterministic?: boolean }
export type StubOptions = { label?: string; tail?: boolean; details?: string[]; rerunNote?: string }
export type GuardOptions = { dir?: string; limit?: number; save?: (text: string, options?: SaveOptions) => SavedOutput }
type ShellState = "completed" | "error" | "killed" | "unknown"
type ParsedShellNotice = { prefix: string; tag: string; closeTag: string; id: string; attrState: string; command: string; body: string }

function fmt(n: number): string {
  return n.toLocaleString("en-US")
}

function countLines(text: string): number {
  if (!text.length) return 0
  let lines = 1
  for (let i = text.indexOf("\n"); i !== -1; i = text.indexOf("\n", i + 1)) lines++
  return lines
}

function splitContent(raw: unknown): { texts: string[]; others: Content[] } {
  const items: Content[] = typeof raw === "string" ? [{ type: "text", text: raw }] : Array.isArray(raw) ? raw : []
  const texts: string[] = []
  const others: Content[] = []
  for (const item of items) {
    if (item?.type === "text" && typeof item.text === "string") texts.push(item.text)
    else others.push(item)
  }
  return { texts, others }
}

/** Saves under OpenCode's naming (`tool_` + ≥12 hex characters), which its 7-day mtime cleanup recognizes. */
export function saveFull(text: string, options: SaveOptions = {}): SavedOutput {
  const dir = options.dir ?? TOOL_OUTPUT_DIR
  const buf = Buffer.from(text, "utf8")
  const sha256 = createHash("sha256").update(buf).digest("hex")
  mkdirSync(dir, { recursive: true })
  if (options.deterministic) {
    const path = join(dir, `tool_${sha256.slice(0, 32)}_bg_guard.txt`)
    try {
      if (existsSync(path) && statSync(path).size === buf.length) return { path, sha256, bytes: buf.length }
    } catch {}
    const tmp = join(dir, `.tmp_${process.pid}_${randomBytes(6).toString("hex")}`)
    try {
      writeFileSync(tmp, buf)
      renameSync(tmp, path)
    } catch (error) {
      try { unlinkSync(tmp) } catch {}
      throw error
    }
    return { path, sha256, bytes: buf.length }
  }
  const stamp = Date.now().toString(16).padStart(12, "0").slice(-12)
  const path = join(dir, `tool_${stamp}${randomBytes(4).toString("hex")}_guard.txt`)
  writeFileSync(path, buf)
  return { path, sha256, bytes: buf.length }
}

/** The byte limit for one tool's result and the reason quoted in the stub; undefined = not guarded. */
function limitFor(tool: string, input: unknown): { limit: number; why: string } | undefined {
  if (EXEMPT_TOOLS.has(tool)) return undefined
  if (!tool.startsWith(WORKFLOWY_PREFIX)) return { limit: GUARD_BYTES, why: `guard ${fmt(GUARD_BYTES)} bytes` }
  const verb = input && typeof input === "object" ? (input as Record<string, unknown>).verb : undefined
  if (typeof verb === "string" && GUARDED_WORKFLOWY_VERBS[tool]?.has(verb))
    return { limit: GUARD_BYTES, why: `${tool} ${verb} is guarded at ${fmt(GUARD_BYTES)} bytes` }
  return { limit: WORKFLOWY_BACKSTOP_BYTES, why: `Workflowy backstop ${fmt(WORKFLOWY_BACKSTOP_BYTES)} bytes` }
}

export function stubText(
  tool: string,
  text: string,
  totalBytes: number,
  why: string,
  path: string,
  options: StubOptions = {},
): string {
  const tail = options.tail ?? TAIL_TOOLS.has(tool)
  const label = options.label ?? `OVERSIZED TOOL OUTPUT — ${tool}`
  const extra = options.details?.length ? `${options.details.join("\n")}\n` : ""
  const rerun = options.rerunNote ?? "Do NOT re-run the producing call."
  const cut = text.length > SAMPLE_CHARS
  const sample = tail ? text.slice(-SAMPLE_CHARS) : text.slice(0, SAMPLE_CHARS)
  return (
    `[${label}] Full output: ${fmt(totalBytes)} bytes / ${fmt(countLines(text))} lines (${why}).\n` +
    `Saved to: ${path}\n` +
    extra +
    `Nothing beyond this stub entered your context. Read the file SELECTIVELY: grep it first, or read it with offset/limit, or \`sed -n 'A,Bp' ${path}\`` +
    (tail ? ` (the END is usually what matters for a command: \`tail -n 80 ${path}\`)` : "") +
    `. A human-directed full read of this file is pre-authorized by the context regime if ≤200K tokens.\n` +
    `${rerun} Sample (${tail ? "last" : "first"} ${fmt(Math.min(SAMPLE_CHARS, text.length))} chars):\n` +
    `---\n${tail && cut ? "…\n" : ""}${sample}${!tail && cut ? "\n…" : ""}\n---`
  )
}

function parseShellNotice(text: string): ParsedShellNotice | null {
  const match = BG_SHELL_NOTICE_RE.exec(text)
  if (!match) return null
  const [, prefix = "", tag, id, attrState, command, body, closeTag] = match
  if ((tag === "shell") !== (closeTag === "shell")) return null
  return { prefix, tag, closeTag, id, attrState, command, body }
}

function formatCommand(command: string, max = MAX_COMMAND_DISPLAY): string {
  const oneLine = command.replace(/\r?\n/g, "\\n").trim()
  if (!oneLine) return "unknown"
  return oneLine.length <= max ? oneLine : `${oneLine.slice(0, max)}…`
}

function resolveShellStatus(meta: Record<string, unknown>) {
  // Status is decided strictly from OpenCode's typed message.metadata fields (never from XML text attributes).
  const rawState =
    typeof meta.state === "string" && meta.state.trim()
      ? meta.state.trim().toLowerCase()
      : undefined
  const signal = typeof meta.signal === "string" && meta.signal.trim() ? meta.signal.trim() : undefined
  const timedOut = meta.timeout === true
  const killed = meta.killed === true

  let finalState: ShellState = "unknown"
  let reason: string | undefined
  if (killed || timedOut || signal) {
    finalState = "killed"
    reason = timedOut ? (signal ? `timed out, signal ${signal}` : "timed out") : signal ? `signal ${signal}` : undefined
  } else if (rawState === "killed") {
    finalState = "killed"
  } else if (rawState === "cancelled" || rawState === "canceled") {
    finalState = "killed"
    reason = "cancelled"
  } else if (rawState === "error" || rawState === "failed") {
    finalState = "error"
  } else if (rawState === "completed" || rawState === "exited") {
    finalState = "completed"
  } else if (rawState === "running" || rawState === "pending" || rawState === "streaming") {
    finalState = "unknown"
    reason = `intermediate "${rawState}"`
  }

  const exitNum =
    typeof meta.exit === "number" && Number.isFinite(meta.exit)
      ? meta.exit
      : typeof meta.exitCode === "number" && Number.isFinite(meta.exitCode)
        ? meta.exitCode
        : undefined
  const exitText = exitNum !== undefined ? String(exitNum) : "unknown"
  const stateLabel = reason ? `${finalState} (${reason})` : finalState
  const failed = finalState === "error" || finalState === "killed" || (exitNum !== undefined && exitNum !== 0)
  const statusUnknown = !failed && (finalState === "unknown" || exitNum === undefined)
  const summary = `${finalState === "unknown" ? `state ${stateLabel}` : stateLabel}, exit ${exitText}`
  const label = failed
    ? `OVERSIZED BACKGROUND SHELL OUTPUT — FAILED: ${summary}`
    : statusUnknown
      ? `OVERSIZED BACKGROUND SHELL OUTPUT — STATUS UNKNOWN: ${summary}`
      : `OVERSIZED BACKGROUND SHELL OUTPUT — ${summary}`
  return { finalState, stateLabel, exitText, label }
}

// @beacon[
//   id=opc-tool-output-stub@guardBackgroundShells,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Replaces oversized background shell synthetic messages in prepared session requests with a deterministic tail-sampled stub pointing at our retained tool-output copy and its SHA-256, state/exit from typed message.metadata alone (never text attributes), and command; fails open on any error.,
// ]
export function guardBackgroundShells(event: any, options: GuardOptions = {}): void {
  try {
    if (!Array.isArray(event?.messages)) return
    const limit = options.limit ?? GUARD_BYTES
    const saver = options.save ?? saveFull
    let copied: any[] | undefined

    for (let i = 0; i < event.messages.length; i++) {
      const message = event.messages[i]
      if (message?.role !== "user" || message?.metadata?.source !== "shell") continue
      try {
        const { texts, others } = splitContent(message.content)
        if (!texts.length) continue
        const rawText = texts.join("\n")
        const parsed = parseShellNotice(rawText)
        const body = parsed ? parsed.body : rawText
        if (Buffer.byteLength(body, "utf8") <= limit) continue

        const meta = message.metadata as Record<string, unknown>
        const status = resolveShellStatus(meta)
        const saved = saver(body, { dir: options.dir, deterministic: true })
        const rawCommand =
          typeof meta.command === "string"
            ? meta.command
            : typeof message.description === "string"
              ? message.description
              : parsed?.command
        const command = rawCommand ? formatCommand(rawCommand) : "unknown"
        const shellId =
          typeof meta.jobID === "string"
            ? meta.jobID
            : typeof meta.shellID === "string"
              ? meta.shellID
              : parsed?.id ?? ""
        const stub = stubText("shell", body, saved.bytes, `guard ${fmt(limit)} bytes`, saved.path, {
          label: status.label,
          tail: true,
          details: [
            `SHA-256: ${saved.sha256}`,
            `State: ${status.stateLabel} | Exit: ${status.exitText}`,
            `Command: ${command}`,
          ],
          rerunNote: "Do NOT re-run the background command.",
        })
        const replaced = parsed
          ? `${parsed.prefix}<${parsed.tag} id="${shellId}" state="${status.finalState}" command="${formatCommand(rawCommand ?? "", MAX_COMMAND_ATTR)}">\n${stub}\n</${parsed.closeTag}>`
          : stub
        if (!copied) copied = event.messages.slice()
        copied[i] = { ...message, content: [{ type: "text", text: replaced }, ...others] }
      } catch {
        // fail open per message: leave this completion as OpenCode produced it
      }
    }
    if (copied) event.messages = copied
  } catch {
    // never break a session request over the guard
  }
}

export async function setupToolOutputStub(ctx: any, options: GuardOptions = {}): Promise<void> {
  const limitOverride = options.limit
  const saver = options.save ?? saveFull

  await ctx.tool.hook("execute.after", (event: any) => {
    try {
      if (event?.status !== "completed" || !event.result) return
      const tool = String(event.tool ?? "")
      const baseRule = limitFor(tool, event.input)
      if (!baseRule) return
      const rule = limitOverride !== undefined ? { limit: limitOverride, why: `guard ${fmt(limitOverride)} bytes` } : baseRule
      const result = event.result
      const meta = (result.metadata ?? {}) as Record<string, unknown>
      const { texts, others } = splitContent(result.content)
      if (!texts.length && result.output !== undefined)
        texts.push(typeof result.output === "string" ? result.output : JSON.stringify(result.output))
      const full = texts.join("\n")
      if (Buffer.byteLength(full, "utf8") <= rule.limit) {
        if (meta.truncated === undefined) result.metadata = { ...meta, truncated: false }
        return
      }
      const saved = saver(full, { dir: options.dir })
      result.content = [{ type: "text", text: stubText(tool, full, saved.bytes, rule.why, saved.path) }, ...others]
      delete result.output
      result.metadata = {
        ...meta,
        truncated: true,
        outputPath: saved.path,
        stubbed: true,
        stubTotalBytes: saved.bytes,
        stubTotalLines: countLines(full),
        stubDirection: TAIL_TOOLS.has(tool) ? "tail" : "head",
      }
    } catch {
      // never break a tool call over the guard
    }
  })

  if (ctx.session?.hook) {
    const onRequest = (event: any) => guardBackgroundShells(event, options)
    await ctx.session.hook("context", onRequest)
    await ctx.session.hook("compaction", onRequest)
    await ctx.session.hook("generate", onRequest)
  }
}

// @beacon[
//   id=auto-beacon@ToolOutputStubPlugin-an7u,
//   role=ToolOutputStubPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Guards oversized foreground tool results (execute.after) and background shell completions (session context/compaction/generate) at 51,200 bytes, saving full bytes under tool-output and replacing with a compact stub; fails open on errors.,
// ]
const ToolOutputStubPlugin = {
  id: "opencode-companion.tool-output-guard",
  setup: (ctx: any) => setupToolOutputStub(ctx),
}

export default ToolOutputStubPlugin
