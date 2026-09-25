/**
 * tool-output-stub.ts — OpenCode plugin: compact stubs for oversized tool output.
 *
 * Problem (Dan's Fix-21 parity): OpenCode's stock truncation hands the model a
 * MAMMOTH preview (sized by tool_output.max_bytes — ~50KB default ≈ 12K tokens)
 * plus an outputPath, with no continuation line numbers — agents must hunt for
 * their place.
 *
 * TWO code paths, because OpenCode wires tools differently (session/tools.ts, v1.18.30):
 *
 *  PATH A — MCP client tools (workflowy_* etc.): `tool.execute.after` receives the
 *    RAW MCP result ({content:[{type:"text",text},...]}) and fires BEFORE the
 *    server's truncation. So this hook does the whole job itself: if the joined
 *    text exceeds max_bytes, it saves the full text to the server's tool-output dir
 *    ("tool_" prefix → picked up by the 7-day cleanup) and replaces content with a
 *    compact stub (~200 tokens). The downstream truncator then sees a small string
 *    and passes it through untouched.
 *
 *  PATH B — built-in/plugin tools (bash, read, ...): truncation runs INSIDE execute,
 *    so the hook receives the final {output, metadata} with metadata.truncated /
 *    outputPath already set. The hook replaces the mammoth preview with a stub that
 *    adds TRUE totals (in-process fs read of the saved file) and the exact
 *    continuation line range (bash previews are tail-direction; read is head).
 *
 * Never throws. Untouched when not oversized/truncated.
 */
import { mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"
import type { Plugin } from "@opencode-ai/plugin"

const SAMPLE_CHARS = 600
const STUB_MIN_PREVIEW = 2000
const TOOL_OUTPUT_DIR = join(homedir(), ".local", "share", "opencode", "tool-output")

function readMaxBytes(): number {
  // Match the server's own default when tool_output.max_bytes is unset
  // (truncate.ts: MAX_BYTES = 50 * 1024). Keeping these equal means PATH A
  // (MCP, pre-truncation) and PATH B (builtins, post-truncation) trip together.
  try {
    const cfg = JSON.parse(readFileSync(join(homedir(), ".config", "opencode", "opencode.json"), "utf8"))
    const v = cfg?.tool_output?.max_bytes
    return typeof v === "number" && v > 0 ? v : 51_200
  } catch {
    return 51_200
  }
}

function countLines(s: string): number {
  if (!s.length) return 0
  return s.split("\n").length
}

function fmt(n: number): string {
  return n.toLocaleString("en-US")
}

// @beacon[
//   id=auto-beacon@ToolOutputStubPlugin-an7u,
//   role=ToolOutputStubPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
// ]
export const ToolOutputStubPlugin: Plugin = async () => {
  const maxBytes = readMaxBytes()

  return {
    "tool.execute.after": async (input, output) => {
      try {
        if (!output || typeof output !== "object") return
        const anyOut = output as Record<string, any>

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
          if (totalBytes <= maxBytes) return

          mkdirSync(TOOL_OUTPUT_DIR, { recursive: true })
          const fname = `tool_mcpstub_${Date.now()}_${Math.random().toString(36).slice(2, 8)}.txt`
          const fpath = join(TOOL_OUTPUT_DIR, fname)
          writeFileSync(fpath, full, "utf8")

          const totalLines = countLines(full)
          const sample = full.slice(0, SAMPLE_CHARS)
          const stub =
            `[OVERSIZED MCP TOOL OUTPUT — ${input.tool}] Full output: ${fmt(totalBytes)} bytes / ${fmt(totalLines)} lines.\n` +
            `Saved to: ${fpath}\n` +
            `Nothing beyond this stub entered your context. Read the file SELECTIVELY: Grep it first, or Read with offset/limit, or \`sed -n 'A,Bp' ${fpath}\`. A human-directed full read of this file is pre-authorized by the context regime if ≤200K tokens.\n` +
            `Do NOT re-run the producing call. Sample (first ${fmt(Math.min(SAMPLE_CHARS, full.length))} chars):\n` +
            `---\n${sample}${full.length > SAMPLE_CHARS ? "\n…" : ""}\n---`
          anyOut.content = [{ type: "text", text: stub }, ...others]
          return
        }

        // ---------- PATH B: built-in/plugin tools (already truncated) ----------
        if (typeof anyOut.output !== "string") return
        const text = anyOut.output
        const meta = (anyOut.metadata ?? {}) as Record<string, unknown>

        const markerIdx = text.indexOf("...output truncated...")
        const numbered = text.match(/\.\.\.([\d,]+) (bytes|lines) truncated\.\.\./)
        const hintIdx = text.indexOf("Full output saved to:")
        const truncated = meta.truncated === true || markerIdx >= 0 || !!numbered || hintIdx >= 0
        if (!truncated) return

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
          `[OVERSIZED TOOL OUTPUT — ${input.tool}] ${totals}\n` +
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
