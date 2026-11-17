/** The opt-in C2 guard for relay implementation legs, never the relay's auditors. */

type RecordValue = Record<string, any>
export type RelayScope =
  | { status: "inside"; sessionID: string; legID: string; lineage: string[]; leg: RecordValue; session: RecordValue }
  | { status: "outside" | "unknown" }

const LEG_ROWS = new Set(["IMPL.primary", "IMPL.step_up"])
const AUDIT_ROWS = new Set(["AUDIT_IMPL.findings", "AUDIT_IMPL.adjudicator"])
const record = (value: any): value is RecordValue => value !== null && typeof value === "object" && !Array.isArray(value)
const unwrap = (value: any) => record(value) && "data" in value ? value.data : value

type Word = { value: string; dynamic: boolean; quoted: boolean }
type Segment = { words: Word[]; cwd: string | null }
class Doubt extends Error {}

/** C2's non-shell heredoc bodies are data, not commands to inspect. */
function commandText(command: string): string {
  const kept: string[] = []
  let delimiter: string | undefined
  for (const line of command.split("\n")) {
    if (delimiter !== undefined) {
      if (line.trim() === delimiter) delimiter = undefined
      continue
    }
    const match = /<<-?\s*['"]?([A-Za-z_]\w*)['"]?/.exec(line)
    if (match && !/^\s*(?:bash|sh)\b/.test(line)) delimiter = match[1]
    kept.push(line)
  }
  return kept.join("\n")
}

/** POSIX literal words and C2's control separators; unknown expansion never becomes a fact. */
function lex(command: string): Array<Word | string> {
  const text = commandText(command), tokens: Array<Word | string> = []
  let word: Word | undefined, quote = ""
  const start = () => word ??= { value: "", dynamic: false, quoted: false }
  const finish = () => { if (word) tokens.push(word); word = undefined }
  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (quote === "'") {
      if (c === "'") quote = ""
      else start().value += c
      continue
    }
    if (c === "\\" && quote !== "'") {
      if (i + 1 === text.length) throw new Doubt("The escape is unfinished")
      const next = text[++i]
      if (quote === '"' && !'$`"\\\n'.includes(next)) start().value += "\\"
      if (next !== "\n") start().value += next
      start().quoted = true
      continue
    }
    if (quote === '"') {
      if (c === '"') { quote = ""; continue }
      if (c === "`" || c === "$" && text[i + 1] === "(") throw new Doubt("Command expansion is not established")
      if (c === "$") start().dynamic = true
      start().value += c
      continue
    }
    if (c === "'" || c === '"') { start().quoted = true; quote = c; continue }
    if (c === "`" || c === "$" && text[i + 1] === "(") throw new Doubt("Command expansion is not established")
    if (c === "$") start().dynamic = true
    if (" \t\r".includes(c)) { finish(); continue }
    if (";&|()\n".includes(c)) { finish(); tokens.push(c); continue }
    if (c === "#" && !word) {
      while (i < text.length && text[i] !== "\n") i++
      if (i < text.length) tokens.push("\n")
      continue
    }
    start().value += c
  }
  if (quote) throw new Doubt("The quote is unfinished")
  finish()
  return tokens
}

/** The same wrapper and bash/sh -c boundaries as destructive_scan's shell_commands. */
function segments(command: string, cwd: string | null = null): Segment[] {
  const result: Segment[] = [], tokens = [...lex(command), ";"]
  let words: Word[] = []
  for (const token of tokens) {
    if (typeof token !== "string") { words.push(token); continue }
    while (words.length && (!words[0].quoted && /^\w+=/.test(words[0].value)
      || ["sudo", "command", "exec"].includes(words[0].value) && !words[0].dynamic)) words = words.slice(1)
    if (words.length) {
      const name = words[0].value.split("/").at(-1)
      if (!words[0].dynamic && ["bash", "sh"].includes(name ?? "") && words.length >= 3
        && words[1].value.startsWith("-") && words[1].value.replace(/^-+/, "").includes("c") && !words[2].dynamic) {
        result.push(...segments(words[2].value, cwd))
      } else result.push({ words, cwd })
    }
    words = []
  }
  return result
}

function serviceRule(words: Word[]): string | null {
  if (words[0].dynamic) return null
  const name = words[0].value.split("/").at(-1), args = words.slice(1)
  if (name === "opencode" && args[0]?.value === "service" && !args[0].dynamic
    && args[1] && !args[1].dynamic && ["restart", "stop", "start"].includes(args[1].value)) return "service lifecycle"
  if (name === "systemctl") {
    const verb = args.find((word) => !word.value.startsWith("-"))
    if (verb && !verb.dynamic && ["restart", "stop", "start"].includes(verb.value)) return "service lifecycle"
  }
  const scripts = [name]
  if (["bash", "sh", "python", "python3"].includes(name ?? "") && args[0] && !args[0].dynamic && !args[0].value.startsWith("-")) {
    const script = args[0].value.split("/").at(-1)
    scripts.push(script)
    if (script === "oc.sh" && args[1] && !args[1].dynamic) scripts.push(args[1].value)
  }
  return scripts.some((script) => script !== undefined && (
    ["claude_restart", "oc_claude_restart"].includes(script.replace(/\.py$/, "").replace(/\.sh$/, ""))
    || /^restart_.*\.(?:sh|py|ps1)$/.test(script))) ? "restart script" : null
}

export function serviceRefusal(command: unknown): string | null {
  if (typeof command !== "string") return null
  try {
    for (const segment of segments(command)) {
      const rule = serviceRule(segment.words)
      if (rule) return `relay leg guard (C2): ${rule} command refused in a relay leg`
    }
  } catch { /* Unparsable input is not positive evidence. */ }
  return null
}

/** The launch metadata is the only scope authority; a failed read never scopes a session in. */
export async function relayScope(ctx: any, sessionID: unknown): Promise<RelayScope> {
  if (typeof sessionID !== "string" || !sessionID.startsWith("ses_")) return { status: "outside" }
  const seen = new Set<string>(), lineage: string[] = []
  let current = sessionID, own: RecordValue | undefined
  try {
    while (current.startsWith("ses_") && !seen.has(current)) {
      seen.add(current)
      lineage.push(current)
      const session = unwrap(await ctx.session.get({ sessionID: current }))
      if (!record(session) || session.id !== current) return { status: "unknown" }
      if (!own) own = session
      if (session.metadata !== undefined && !record(session.metadata)) return { status: "unknown" }
      const metadata = session.metadata ?? {}
      if (metadata.launcher === "oc_relay" && AUDIT_ROWS.has(metadata.row)) return { status: "outside" }
      if (metadata.launcher === "oc_relay" && LEG_ROWS.has(metadata.row)) {
        return { status: "inside", sessionID, legID: current, lineage, leg: session, session: own }
      }
      if (typeof metadata.parent_seat !== "string" || !metadata.parent_seat) return { status: "outside" }
      if (metadata.parent_seat.startsWith("cc-")) return { status: "outside" }
      current = metadata.parent_seat
    }
    return { status: "unknown" }
  } catch {
    return { status: "unknown" }
  }
}

// @beacon[
//   id=relay-leg-guard@setupRelayLegGuard,
//   slice_labels=opc-relay-series,
//   kind=ast,
//   comment=Refuses C2 service lifecycle commands only in metadata-identified relay legs and their helpers through the call's own permission check; auditors unknown metadata and read-only commands are untouched.,
// ]
export async function setupRelayLegGuard(ctx: any): Promise<() => void> {
  const refused = new Map<string, string>()
  const key = (session: unknown, call: unknown) => typeof session === "string" && typeof call === "string"
    ? JSON.stringify([session, call]) : null
  await ctx.tool.hook("execute.before", async (event: any) => {
    try {
      if (event?.tool !== "shell") return
      const id = key(event.sessionID, event.id)
      if (id === null) return
      refused.delete(id)
      const scope = await relayScope(ctx, event.sessionID)
      if (scope.status !== "inside" || !record(event.input)) return
      const refusal = serviceRefusal(event.input.command ?? event.input.cmd)
      if (refusal) refused.set(id, refusal)
    } catch { /* A guard read failure never becomes a refusal or a broken step. */ }
  })
  await ctx.permission.hook("evaluate", (event: any) => {
    try {
      if (event?.source?.type !== "tool") return
      const id = key(event.sessionID, event.source.id)
      if (id === null) return
      const message = refused.get(id)
      if (message === undefined) return
      event.effect = "deny"
      event.message = message
    } catch { /* Leave the original permission evaluation alone. */ }
  })
  await ctx.tool.hook("execute.after", (event: any) => {
    const id = key(event?.sessionID, event?.id)
    if (id !== null) refused.delete(id)
  })
  return () => refused.clear()
}

const RelayLegGuardPlugin = { id: "opencode-companion.relay-leg-guard", setup: setupRelayLegGuard }
export default RelayLegGuardPlugin
