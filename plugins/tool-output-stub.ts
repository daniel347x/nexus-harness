/**
 * tool-output-stub.ts — OpenCode plugin: compact stubs for oversized tool output.
 *
 * Problem (Dan's Fix-21 parity): when OpenCode truncates a tool result, the model
 * receives a MAMMOTH preview (up to tool_output.max_bytes — ~100KB ≈ 25K tokens)
 * PLUS an outputPath, then must hunt for where the preview ended to continue
 * reading the saved file. Wasteful and friction-heavy.
 *
 * Fix: a `tool.execute.after` hook detects truncated results (structured
 * metadata.truncated — verified present live — with text-marker fallback) and
 * REPLACES the mammoth preview with a deterministic compact stub: tool name,
 * TRUE totals (the hook runs in-process and can stat/read the saved file),
 * the saved path, exact continuation line range, and a small sample.
 * ~200 tokens instead of ~25K.
 *
 * Live truncation formats handled (v1.18.30 observed + clone variants):
 *   tail: "...output truncated...\n\nFull output saved to: <path>\n\n<preview>"  (bash)
 *   head: "<preview>\n\n...output truncated...\n\n<hint>"                        (clone variant)
 *   numbered: "...N bytes|lines truncated..."                                    (clone variant)
 * Untouched when not truncated. Never throws (cosmetics must not break tool calls).
 */
import { readFileSync, statSync } from "node:fs"
import type { Plugin } from "@opencode-ai/plugin"

const SAMPLE_CHARS = 600
const STUB_MIN_PREVIEW = 2000

function countLines(s: string): number {
  if (!s.length) return 0
  return s.split("\n").length
}

function fmt(n: number): string {
  return n.toLocaleString("en-US")
}

export const ToolOutputStubPlugin: Plugin = async () => {
  return {
    "tool.execute.after": async (input, output) => {
      try {
        if (!output || typeof output.output !== "string") return
        const text = output.output
        const meta = (output.metadata ?? {}) as Record<string, unknown>

        // Detection: structured metadata first (proven live), text markers as fallback.
        const markerIdx = text.indexOf("...output truncated...")
        const numbered = text.match(/\.\.\.([\d,]+) (bytes|lines) truncated\.\.\./)
        const hintIdx = text.indexOf("Full output saved to:")
        const truncated = meta.truncated === true || markerIdx >= 0 || !!numbered || hintIdx >= 0
        if (!truncated) return

        // Saved-file path: metadata first, then hint text.
        let savedPath = typeof meta.outputPath === "string" && meta.outputPath ? meta.outputPath : ""
        if (!savedPath && hintIdx >= 0) {
          const m = text.slice(hintIdx).match(/Full output saved to:\s*(\S+)/)
          if (m) savedPath = m[1]
        }

        // True totals from the saved file (in-process fs — cheap, one-time).
        let totalBytes = 0
        let totalLines = 0
        if (savedPath) {
          try {
            totalBytes = statSync(savedPath).size
            totalLines = countLines(readFileSync(savedPath, "utf8"))
          } catch {
            /* file may be cleaned up; totals stay unknown */
          }
        }

        // Locate the preview blob and its direction.
        let preview = text
        let tailDirection = false
        const anchorIdx = markerIdx >= 0 ? markerIdx : numbered ? (numbered.index ?? -1) : -1
        if (anchorIdx >= 0 && anchorIdx <= 2) {
          // tail form: marker/hint first, preview after the hint block
          tailDirection = true
          const afterHint = hintIdx >= 0 ? text.indexOf("\n\n", hintIdx) : -1
          preview = afterHint >= 0 ? text.slice(afterHint + 2) : text
        } else if (anchorIdx > 2) {
          // head form: preview before the marker
          preview = text.slice(0, anchorIdx).replace(/\s+$/, "")
        } else if (hintIdx >= 0) {
          // marker-less variant: assume hint-first tail form
          tailDirection = true
          const afterHint = text.indexOf("\n\n", hintIdx)
          preview = afterHint >= 0 ? text.slice(afterHint + 2) : text
        }

        if (preview.length < STUB_MIN_PREVIEW && totalBytes <= 0) return // nothing mammoth to replace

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

        output.output =
          `[OVERSIZED TOOL OUTPUT — ${input.tool}] ${totals}\n` +
          `Saved to: ${savedPath || "(path unavailable — see metadata)"}\n` +
          `${continuation}\n` +
          `Do NOT re-run the producing command. Sample (first ${fmt(Math.min(SAMPLE_CHARS, preview.length))} chars of preview):\n` +
          `---\n${sample}${sampleNote}\n---`

        output.metadata = {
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
