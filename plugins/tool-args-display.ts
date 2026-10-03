/**
 * tool-args-display.ts — show MCP tool-call ARGUMENTS in the OpenCode TUI (Manager-Session-115-a, [ap:KK6RJJ]).
 *
 * WHY. The TUI draws every tool without a bespoke renderer (all MCP tools, Workflowy included) as one generic row,
 * `‹tool› [k=v, …]`, built from the part's stored `state.input` — but its helper keeps ONLY top-level string /
 * number / boolean values (packages/tui/src/routes/session/index.tsx, `input()`, v1.18.32). Objects and arrays are
 * dropped silently, so a Workflowy call (`verb` + a `params` OBJECT) shows `[verb=read]` and never its arguments.
 * Nothing in the TUI toggles this, and TUI plugins have no tool-row slot.
 *
 * WHAT. Two hooks, no fork:
 *   1. DISPLAY. On `message.part.updated` for a generic tool part that has reached `completed` or `error` and has
 *      object/array arguments, re-read the part from the server and PATCH it
 *      (`PATCH /session/:sid/message/:mid/part/:pid`) with ONE extra top-level STRING key in `state.input` — `args`
 *      (or `args_shown` if the tool really has an `args`) — holding a clamped one-line rendering of the arguments.
 *      The key name is recorded in `state.metadata.argsDisplayKey`. The TUI row then reads
 *      `workflowy_node [verb=read, args=node_handle=adee3c89 · max_lines=0]`. The MCP tool never sees the key: it
 *      ran with its own in-memory args, and the stored copy is only patched once the call is over.
 *      (Finished parts only: patching a RUNNING part could race the processor's own completion write and revert it.)
 *   2. MODEL HYGIENE. OpenCode replays stored tool inputs to the model as the model's own past calls. The
 *      `experimental.chat.messages.transform` hook (run before every model request, compaction included) removes
 *      the key again, so the model sees exactly what it sent and never learns to copy the extra field; requests stay
 *      byte-stable for prompt caching. (Done here rather than in the payload proxy: one place, every provider.)
 * Built-in tools (bash, read, edit, task …) have their own renderers and are left alone.
 * Takes effect at the next OpenCode restart (the restart script installs plugins/*.ts).
 */
import type { Plugin } from "@opencode-ai/plugin"

const BASE = process.env.OPENCODE_BASE ?? "http://127.0.0.1:4096"
const META = "argsDisplayKey"
const PER_VALUE = 160 // chars per rendered value
const TOTAL = 600 // chars for the whole rendering

// Tools the TUI renders with its own component (packages/tui … `toolDisplays`): leave them alone.
const BUILTIN = new Set([
  "bash", "glob", "read", "grep", "webfetch", "websearch", "write", "edit", "task",
  "apply_patch", "todowrite", "question", "skill", "execute",
])

function isComplex(v: unknown): boolean {
  return v !== null && typeof v === "object"
}

function clip(s: string, n: number): string {
  s = s.replace(/\s+/g, " ").trim()
  return s.length > n ? s.slice(0, n - 1) + "…" : s
}

function fmt(v: unknown): string {
  if (typeof v === "string") return clip(v, PER_VALUE)
  if (typeof v === "number" || typeof v === "boolean" || v === null) return String(v)
  try {
    return clip(JSON.stringify(v), PER_VALUE)
  } catch {
    return "?"
  }
}

/** The one-line rendering of the arguments the TUI would drop, or null when it drops nothing. */
export function renderArgs(input: Record<string, unknown>): string | null {
  const complex = Object.entries(input).filter(([, v]) => isComplex(v))
  if (!complex.length) return null
  const pieces: string[] = []
  for (const [k, v] of complex) {
    const prefix = complex.length > 1 ? `${k}.` : ""
    if (Array.isArray(v) || !v) pieces.push(`${k}=${fmt(v)}`)
    else {
      const entries = Object.entries(v as Record<string, unknown>)
      if (!entries.length) pieces.push(`${k}={}`)
      for (const [k2, v2] of entries) pieces.push(`${prefix}${k2}=${fmt(v2)}`)
    }
  }
  const out = pieces.join(" · ")
  return out.length > TOTAL ? out.slice(0, TOTAL - 1) + `… (+${out.length - TOTAL + 1} chars)` : out
}

function wanted(part: any): boolean {
  if (part?.type !== "tool" || BUILTIN.has(part.tool)) return false
  const st = part.state
  if (!st || (st.status !== "completed" && st.status !== "error")) return false
  if (st.metadata?.[META]) return false
  return !!st.input && typeof st.input === "object" && Object.values(st.input).some(isComplex)
}

// @beacon[
//   id=tool-args-display@ToolArgsDisplayPlugin,
//   role=ToolArgsDisplayPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Shows MCP tool-call arguments in the TUI: patches a clamped `args` string into each finished generic tool part's stored input, and strips it again in experimental.chat.messages.transform so models never see it.,
// ]
export const ToolArgsDisplayPlugin: Plugin = async ({ directory }) => {
  const headers = { Accept: "application/json", "Content-Type": "application/json", "x-opencode-directory": directory }
  const inflight = new Set<string>()

  async function patch(part: any) {
    if (inflight.has(part.id)) return
    inflight.add(part.id)
    try {
      // Re-read: never write back a stale copy of the part.
      const r = await fetch(`${BASE}/session/${part.sessionID}/message/${part.messageID}`, { headers })
      if (!r.ok) return
      const msg: any = await r.json()
      const fresh = (msg?.parts ?? []).find((p: any) => p?.id === part.id)
      if (!wanted(fresh)) return
      const shown = renderArgs(fresh.state.input)
      if (!shown) return
      const key = "args" in fresh.state.input ? "args_shown" : "args"
      const body = {
        ...fresh,
        state: {
          ...fresh.state,
          input: { ...fresh.state.input, [key]: shown },
          metadata: { ...(fresh.state.metadata ?? {}), [META]: key },
        },
      }
      const w = await fetch(`${BASE}/session/${part.sessionID}/message/${part.messageID}/part/${part.id}`, {
        method: "PATCH",
        headers,
        body: JSON.stringify(body),
      })
      if (!w.ok) console.error(`[tool-args-display] PATCH ${part.id} → HTTP ${w.status}`)
    } catch (e: any) {
      console.error(`[tool-args-display] ${part?.id}: ${e?.message ?? e}`)
    } finally {
      inflight.delete(part.id)
    }
  }

  return {
    event: async ({ event }: any) => {
      if (event?.type !== "message.part.updated") return
      const part = event.properties?.part
      if (wanted(part)) void patch(part)
    },
    "experimental.chat.messages.transform": async (_input: any, output: any) => {
      for (const m of output?.messages ?? []) {
        for (const p of m?.parts ?? []) {
          if (p?.type !== "tool") continue
          const key = p.state?.metadata?.[META]
          if (!key || !p.state?.input || !(key in p.state.input)) continue
          const { [key]: _drop, ...rest } = p.state.input
          p.state = { ...p.state, input: rest }
        }
      }
    },
  } as any
}
