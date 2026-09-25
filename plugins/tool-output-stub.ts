/**
 * tool-output-stub.ts — OpenCode plugin: THE tool-output guard.
 *
 * Since Manager-Session-059 (2026-09-25) this plugin IS the guard. OpenCode's own
 * truncator (src/tool/truncate.ts) is switched off in practice by a very high
 * `tool_output.max_bytes` in config/opencode.json, because it has ONE global limit
 * (no per-tool or per-server setting) and it was cropping Workflowy results, which
 * cost agents extra tool calls and long deliberation every time a large Anchor Point
 * was read. Policy, decided by Dan:
 *
 *   • Workflowy MCP tools (`workflowy_*`) pass through WHOLE, up to a 2 MB backstop,
 *     EXCEPT `workflowy_node` with verb `scry` or `export`, which keep the 50 KB guard.
 *   • Every other MCP tool (ssh-gpu1 …) keeps the 50 KB guard.
 *   • Built-in tools (bash, grep, glob, webfetch, task …) keep a 50 KB guard, now applied
 *     HERE because OpenCode no longer truncates them. `read` is exempt: it has its own
 *     hardcoded 50 KB page cap and continuation hint (src/tool/read.ts).
 *
 * The guard threshold is a constant in this file, deliberately NOT read from
 * opencode.json (which now holds the effectively-off OpenCode limit).
 *
 * Why the hook works (session/tools.ts, v1.18.30 — the clone, [ap:JCTC02]):
 *
 *  PATH A — MCP tools: `tool.execute.after` receives the RAW MCP result
 *    ({content:[{type:"text",text},...]}, mutable) BEFORE OpenCode's truncate.output.
 *    Oversized → the full text is saved to OpenCode's tool-output dir ("tool_" prefix →
 *    its 7-day cleanup) and content is replaced by a compact stub (~200 tokens).
 *
 *  PATH B — built-in/plugin tools: truncation (if any) runs INSIDE execute (tool.ts wrap),
 *    so the hook receives the final {output, metadata}. Two cases:
 *      B1  OpenCode still truncated it (e.g. a tool with its own limits) → replace the
 *          mammoth preview with a stub carrying true totals and a continuation range.
 *      B2  not truncated but over the guard → save and stub it ourselves
 *          (tail sample for bash, whose errors are at the end; head for the rest).
 *
 * Never throws. Untouched when within limits. Upgrading OpenCode: oc_upgrade.sh checks
 * that the hook still fires before truncation for MCP tools.
 */
import { mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"
import type { Plugin } from "@opencode-ai/plugin"

const GUARD_BYTES = 51_200 // the guard for everything that is guarded (≈ OpenCode's old default)
const WORKFLOWY_BACKSTOP_BYTES = 2 * 1024 * 1024 // runaway protection for Workflowy results only
const WORKFLOWY_PREFIX = "workflowy_"
// Workflowy tool → verbs that keep the ordinary guard (bulk dumps an agent should not swallow whole).
const GUARDED_WORKFLOWY_VERBS: Record<string, Set<string>> = {
  workflowy_node: new Set(["scry", "export"]),
}
const EXEMPT_BUILTINS = new Set(["read"]) // has its own 50 KB page cap + continuation hint
const TAIL_TOOLS = new Set(["bash"])

const SAMPLE_CHARS = 600
const STUB_MIN_PREVIEW = 2000
const TOOL_OUTPUT_DIR = join(homedir(), ".local", "share", "opencode", "tool-output")

function countLines(s: string): number {
  if (!s.length) return 0
  return s.split("\n").length
}

function fmt(n: number): string {
  return n.toLocaleString("en-US")
}

function saveFull(prefix: string, text: string): string {
  mkdirSync(TOOL_OUTPUT_DIR, { recursive: true })
  const fname = `tool_${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}.txt`
  const fpath = join(TOOL_OUTPUT_DIR, fname)
  writeFileSync(fpath, text, "utf8")
  return fpath
}

/** The byte limit for an MCP tool result, and a short reason for the stub. */
function mcpLimit(tool: string, args: unknown): { limit: number; why: string } {
  if (!tool.startsWith(WORKFLOWY_PREFIX)) return { limit: GUARD_BYTES, why: `guard ${fmt(GUARD_BYTES)} bytes` }
  const verb = args && typeof args === "object" ? (args as Record<string, unknown>).verb : undefined
  const guarded = GUARDED_WORKFLOWY_VERBS[tool]
  if (typeof verb === "string" && guarded?.has(verb)) {
    return { limit: GUARD_BYTES, why: `${tool} ${verb} is guarded at ${fmt(GUARD_BYTES)} bytes` }
  }
  return { limit: WORKFLOWY_BACKSTOP_BYTES, why: `Workflowy backstop ${fmt(WORKFLOWY_BACKSTOP_BYTES)} bytes` }
}

// @beacon[
//   id=auto-beacon@ToolOutputStubPlugin-an7u,
//   role=ToolOutputStubPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
// ]
export const ToolOutputStubPlugin: Plugin = async () => {
  return {
    "tool.execute.after": async (input, output) => {
      try {
        if (!output || typeof output !== "object") return
        const anyOut = output as Record<string, any>
        const tool = String((input as any)?.tool ?? "")

        // ---------- PATH A: raw MCP result ({content: [...]}) ----------
        if (Array.isArray(anyOut.content)) {
          const texts: string[] = []
          const others: unknown[] = []
          for (const item of anyOut.content) {
            if (item && typeof item === "object" && (item as any).type === "text" && typeof (item as any).text === "string") {
              texts.push((item as any).text)
            } else {
              others.push(item)
            }
          }
          if (!texts.length) return
          const full = texts.join("\n")
          const totalBytes = Buffer.byteLength(full, "utf8")
          const { limit, why } = mcpLimit(tool, (input as any)?.args)
          if (totalBytes <= limit) return

          const fpath = saveFull("mcpstub", full)
          const totalLines = countLines(full)
          const sample = full.slice(0, SAMPLE_CHARS)
          const stub =
            `[OVERSIZED MCP TOOL OUTPUT — ${tool}] Full output: ${fmt(totalBytes)} bytes / ${fmt(totalLines)} lines (${why}).\n` +
            `Saved to: ${fpath}\n` +
            `Nothing beyond this stub entered your context. Read the file SELECTIVELY: Grep it first, or Read with offset/limit, or \`sed -n 'A,Bp' ${fpath}\`. A human-directed full read of this file is pre-authorized by the context regime if ≤200K tokens.\n` +
            `Do NOT re-run the producing call. Sample (first ${fmt(Math.min(SAMPLE_CHARS, full.length))} chars):\n` +
            `---\n${sample}${full.length > SAMPLE_CHARS ? "\n…" : ""}\n---`
          anyOut.content = [{ type: "text", text: stub }, ...others]
          return
        }

        // ---------- PATH B: built-in/plugin tools ----------
        if (typeof anyOut.output !== "string") return
        const text = anyOut.output
        const meta = (anyOut.metadata ?? {}) as Record<string, unknown>

        const markerIdx = text.indexOf("...output truncated...")
        const numbered = text.match(/\.\.\.([\d,]+) (bytes|lines) truncated\.\.\./)
        const hintIdx = text.indexOf("Full output saved to:")
        const truncated = meta.truncated === true || markerIdx >= 0 || !!numbered || hintIdx >= 0

        // ---- B2: not truncated upstream, but over our guard → we are the guard ----
        if (!truncated) {
          if (EXEMPT_BUILTINS.has(tool)) return
          const totalBytes = Buffer.byteLength(text, "utf8")
          if (totalBytes <= GUARD_BYTES) return
          const fpath = saveFull("stub", text)
          const totalLines = countLines(text)
          const tail = TAIL_TOOLS.has(tool)
          const sample = tail ? text.slice(-SAMPLE_CHARS) : text.slice(0, SAMPLE_CHARS)
          const cut = text.length > SAMPLE_CHARS
          anyOut.output =
            `[OVERSIZED TOOL OUTPUT — ${tool}] Full output: ${fmt(totalBytes)} bytes / ${fmt(totalLines)} lines (guard ${fmt(GUARD_BYTES)} bytes).\n` +
            `Saved to: ${fpath}\n` +
            `Nothing beyond this stub entered your context. Read the file SELECTIVELY: Grep it first, or Read with offset/limit, or \`sed -n 'A,Bp' ${fpath}\`` +
            (tail ? ` (the END is usually what matters for a command: \`tail -n 80 ${fpath}\`)` : "") +
            `.\nDo NOT re-run the producing command. Sample (${tail ? "last" : "first"} ${fmt(Math.min(SAMPLE_CHARS, text.length))} chars):\n` +
            `---\n${tail && cut ? "…\n" : ""}${sample}${!tail && cut ? "\n…" : ""}\n---`
          anyOut.metadata = {
            ...meta,
            truncated: true,
            outputPath: fpath,
            stubbed: true,
            stubTotalBytes: totalBytes,
            stubTotalLines: totalLines,
            stubDirection: tail ? "tail" : "head",
          }
          return
        }

        // ---- B1: OpenCode (or the tool itself) truncated it → compact, honest stub ----
        let savedPath = typeof meta.outputPath === "string" && meta.outputPath ? meta.outputPath : ""
        if (!savedPath && hintIdx >= 0) {
          const m = text.slice(hintIdx).match(/Full output saved to:\s*(\S+)/)
          if (m) savedPath = m[1]
        }

        let totalBytes = 0
        let totalLines = 0
        if (savedPath) {
          try {
            totalBytes = statSync(savedPath).size
            totalLines = countLines(readFileSync(savedPath, "utf8"))
          } catch {
            /* saved file unreadable; totals stay unknown */
          }
        }

        let preview = text
        let tailDirection = false
        const anchorIdx = markerIdx >= 0 ? markerIdx : numbered ? (numbered.index ?? -1) : -1
        if (anchorIdx >= 0 && anchorIdx <= 2) {
          tailDirection = true
          const afterHint = hintIdx >= 0 ? text.indexOf("\n\n", hintIdx) : -1
          preview = afterHint >= 0 ? text.slice(afterHint + 2) : text
        } else if (anchorIdx > 2) {
          preview = text.slice(0, anchorIdx).replace(/\s+$/, "")
        } else if (hintIdx >= 0) {
          tailDirection = true
          const afterHint = text.indexOf("\n\n", hintIdx)
          preview = afterHint >= 0 ? text.slice(afterHint + 2) : text
        }

        if (preview.length < STUB_MIN_PREVIEW && totalBytes <= 0) return

        const previewLines = countLines(preview)
        const sample = preview.slice(0, SAMPLE_CHARS)
        const sampleNote = preview.length > SAMPLE_CHARS ? `\n…(sample cut at ${SAMPLE_CHARS} chars)` : ""

        const totals = totalBytes > 0 ? `Full output: ${fmt(totalBytes)} bytes / ${fmt(totalLines)} lines.` : "Full output size unknown (saved file unreadable)."
        let continuation: string
        if (tailDirection) {
          const earlierEnd = totalLines > 0 ? totalLines - previewLines : -1
          continuation = earlierEnd > 0
            ? `Preview showed the LAST ${fmt(previewLines)} lines (${fmt(earlierEnd + 1)}–${fmt(totalLines)}). Earlier content = lines 1–${fmt(earlierEnd)} of the saved file (Read with limit, or \`sed -n '1,${earlierEnd}p' <path>\`).`
            : `Preview showed the tail (last ${fmt(previewLines)} lines). Read the saved file from the start for earlier content.`
        } else {
          continuation = `Preview covered lines 1–${fmt(previewLines)}. CONTINUE at line ${fmt(previewLines + 1)}: Read with offset=${previewLines + 1}, or \`sed -n '${previewLines + 1},$p' <path>\`, or Grep the saved file.`
        }

        anyOut.output =
          `[OVERSIZED TOOL OUTPUT — ${tool}] ${totals}\n` +
          `Saved to: ${savedPath || "(path unavailable — see metadata)"}\n` +
          `${continuation}\n` +
          `Do NOT re-run the producing command. Sample (first ${fmt(Math.min(SAMPLE_CHARS, preview.length))} chars of preview):\n` +
          `---\n${sample}${sampleNote}\n---`

        anyOut.metadata = {
          ...meta,
          stubbed: true,
          stubTotalBytes: totalBytes || undefined,
          stubTotalLines: totalLines || undefined,
          stubPreviewLines: previewLines,
          stubDirection: tailDirection ? "tail" : "head",
          stubContinueAtLine: tailDirection ? 1 : previewLines + 1,
        }
      } catch {
        // never break a tool call over stub cosmetics
      }
    },
  }
}

export default ToolOutputStubPlugin
