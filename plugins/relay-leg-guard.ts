/**
 * The opt-in C2 guard for relay implementation legs, never the relay's auditors.
 *
 * Root facts come from the one Room authority through the house launcher: `bash <root>/scripts/oc.sh
 * room relay roots --session <leg> --json`, bounded by ROOTS_DEADLINE_MS. Only `ok === true`,
 * `data.found === true` and a resolvable worktree are admitted; a null scratch is a valid absence.
 * When a positively scoped leg's roots cannot be verified, only the root-scoped destructive commands
 * (recursive rm, branch deletion) are refused with the locked cannot-verify texts. Non-relay,
 * auditor and unknown scopes spawn nothing, and no other rule triggers a roots lookup.
 */
import { spawn } from "node:child_process"
import { lstatSync, readlinkSync } from "node:fs"
import { homedir } from "node:os"
import { join, posix } from "node:path"
import { CompanionSchemaError, loadLifecycleCommands, loadStampRows } from "./companion-schema.ts"
import { stableEntry } from "./source-context.ts"

type RecordValue = Record<string, any>
export type RelayScope =
  | { status: "inside"; sessionID: string; legID: string; lineage: string[]; leg: RecordValue; session: RecordValue }
  | { status: "outside" | "unknown" }

const STAMP_ROWS = loadStampRows<{ rows?: Record<string, { relay_group?: string }> }>()
const legRowSet = new Set<string>()
const auditRowSet = new Set<string>()
for (const [code, row] of Object.entries(STAMP_ROWS.rows ?? {})) {
  if (row?.relay_group === "leg") legRowSet.add(code)
  else if (row?.relay_group === "audit") auditRowSet.add(code)
}
if (!legRowSet.size || !auditRowSet.size) {
  throw new CompanionSchemaError("stamp_rows.json: missing relay_group leg/audit rows")
}
const LIFECYCLE = loadLifecycleCommands()
const SERVICE_VERBS = new Set(LIFECYCLE.service_verbs)
const SHELL_INTERPRETERS = new Set(LIFECYCLE.shell_interpreters)
const RESTART_SCRIPT_NAMES = new Set(LIFECYCLE.restart_script_names)
const RESTART_SCRIPT_RE = new RegExp(LIFECYCLE.restart_script_pattern)
const record = (value: any): value is RecordValue => value !== null && typeof value === "object" && !Array.isArray(value)
const unwrap = (value: any) => record(value) && "data" in value ? value.data : value

type Word = { value: string; dynamic: boolean; quoted: boolean; glob: boolean }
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
  const start = () => word ??= { value: "", dynamic: false, quoted: false, glob: false }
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
    if ("*?[".includes(c)) start().glob = true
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

/** Path.resolve semantics, including symlinks before .. and missing final components. */
export function resolvePath(value: unknown, cwd: string | null): string | null {
  if (typeof value !== "string" || !value) return null
  let path = value.replaceAll("\\", "/").replace(/^([A-Za-z]):\//, (_match, drive) => `/mnt/${drive.toLowerCase()}/`)
  if (path === "~" || path.startsWith("~/")) path = homedir() + path.slice(1)
  else if (path.startsWith("~")) return null
  if (!path.startsWith("/")) {
    if (!cwd?.startsWith("/")) return null
    path = cwd + "/" + path
  }
  let current = "/"
  const parts = path.split("/"), links = new Set<string>()
  try {
    while (parts.length) {
      const part = parts.shift()!
      if (!part || part === ".") continue
      if (part === "..") { current = posix.dirname(current); continue }
      const next = posix.join(current, part)
      try {
        if (lstatSync(next).isSymbolicLink()) {
          if (links.has(next)) return null
          links.add(next)
          const target = readlinkSync(next)
          parts.unshift(...target.split("/"))
          if (target.startsWith("/")) current = "/"
          continue
        }
      } catch (error: any) {
        if (!["ENOENT", "ENOTDIR"].includes(error?.code)) return null
      }
      current = next
    }
    return current
  } catch { return null }
}

function under(path: string, roots: string[]): boolean {
  return roots.some((root) => path === root || path.startsWith(root === "/" ? "/" : root + "/"))
}

/** The same wrapper and bash/sh -c boundaries as destructive_scan's shell_commands. */
function segments(command: string, cwd: string | null = null): Segment[] {
  const result: Segment[] = [], tokens = [...lex(command), ";"]
  const saved: Array<string | null> = []
  let words: Word[] = [], previous = ";"
  for (const [index, token] of tokens.entries()) {
    if (typeof token !== "string") { words.push(token); continue }
    while (words.length && (!words[0].quoted && /^\w+=/.test(words[0].value)
      || ["sudo", "command", "exec"].includes(words[0].value) && !words[0].dynamic)) words = words.slice(1)
    if (words.length) {
      const name = words[0].value.split("/").at(-1)
      if (name === "cd" && !words[0].dynamic && words[1]) {
        cwd = words[1].dynamic || words[1].glob || ["&", "|"].includes(previous) || token === "&" && tokens[index + 1] !== "&"
          ? null : resolvePath(words[1].value, cwd)
      } else if (!words[0].dynamic && ["bash", "sh"].includes(name ?? "") && words.length >= 3
        && words[1].value.startsWith("-") && words[1].value.replace(/^-+/, "").includes("c") && !words[2].dynamic) {
        result.push(...segments(words[2].value, cwd))
      } else result.push({ words, cwd })
    }
    words = []
    if (token === "(") saved.push(cwd)
    if (token === ")") cwd = saved.length ? saved.pop()! : null
    previous = token
  }
  return result
}

function serviceRule(words: Word[]): string | null {
  if (words[0].dynamic) return null
  const name = words[0].value.split("/").at(-1), args = words.slice(1)
  if (name === "opencode" && args[0]?.value === LIFECYCLE.opencode_service_subcommand && !args[0].dynamic
    && args[1] && !args[1].dynamic && SERVICE_VERBS.has(args[1].value)) return "service lifecycle"
  if (name === LIFECYCLE.systemctl_command) {
    const verb = args.find((word) => !word.value.startsWith("-"))
    if (verb && !verb.dynamic && SERVICE_VERBS.has(verb.value)) return "service lifecycle"
  }
  const scripts = [name]
  if (SHELL_INTERPRETERS.has(name ?? "") && args[0] && !args[0].dynamic && !args[0].value.startsWith("-")) {
    const script = args[0].value.split("/").at(-1)
    scripts.push(script)
    if (script === LIFECYCLE.launcher_script && args[1] && !args[1].dynamic) scripts.push(args[1].value)
  }
  return scripts.some((script) => script !== undefined && (
    RESTART_SCRIPT_NAMES.has(script.replace(/\.py$/, "").replace(/\.sh$/, ""))
    || RESTART_SCRIPT_RE.test(script))) ? "restart script" : null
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

export type Roots = { worktree: string; scratch: string | null }

export const ROOTS_DEADLINE_MS = 5_000

/** The exact launcher argument tail: the one Room.relay_roots question, session-scoped and JSON. */
export function roomRootsCommand(legID: string): string[] {
  return ["room", "relay", "roots", "--session", legID, "--json"]
}

/** Run one command to completion within `timeout`, resolving with its parsed JSON stdout. */
export function processJSON(command: string, args: string[], timeout: number): Promise<any> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"] })
    let output = ""
    let error = ""
    const timer = setTimeout(() => {
      child.kill()
      reject(new Error(`the relay roots check exceeded its ${Math.round(timeout / 1000)} s deadline`))
    }, timeout)
    child.stdout.setEncoding("utf8").on("data", (text: string) => { output += text })
    child.stderr.setEncoding("utf8").on("data", (text: string) => { error += text })
    child.on("error", (failure: Error) => { clearTimeout(timer); reject(failure) })
    child.on("close", (code: number | null) => {
      clearTimeout(timer)
      if (code !== 0) { reject(new Error(error.trim() || `the relay roots launcher exited ${code}`)); return }
      try { resolve(JSON.parse(output)) } catch (failure) { reject(failure as Error) }
    })
  })
}

/** One Room.relay_roots answer as roots: a true envelope, a found series and a resolvable worktree only. */
export function roomRoots(answer: any): Roots | null {
  if (!record(answer) || answer.ok !== true || !record(answer.data) || answer.data.found !== true) return null
  const worktree = resolvePath(answer.data.worktree, null)
  if (!worktree) return null
  if (answer.data.scratch === null) return { worktree, scratch: null }
  const scratch = resolvePath(answer.data.scratch, worktree)
  return scratch ? { worktree, scratch } : null
}

// @beacon[
//   id=relay-leg-guard@relayRoots,
//   slice_labels=opc-relay-series,opc-proxy-plugins,
//   kind=ast,
//   comment=Resolves one positively scoped relay leg's worktree and nullable scratch through a single bounded Room.relay_roots launcher call, admitting only ok, found and a resolvable worktree with no SQL, cache or legacy state-file fallback.,
// ]
/** Read-only root facts for one positively scoped leg, never a fallback source of session scope. */
export async function relayRoots(scope: RelayScope, options: any = {}): Promise<Roots | null> {
  if (scope.status !== "inside") return null
  const ocSh = options.ocSh ?? stableEntry("scripts/oc.sh")
  const run = options.run ?? processJSON
  try {
    const answer = await run("bash", [ocSh, ...roomRootsCommand(scope.legID)], options.deadlineMs ?? ROOTS_DEADLINE_MS)
    return roomRoots(answer)
  } catch {
    return null
  }
}

type ShellOwner = { id: string; pid: number; sessionID: string; started: number }

/** Only native shell.created provenance is admitted; gaps and lifecycle ends invalidate it. */
export class ShellOwners {
  private running = new Map<number, ShellOwner>()

  clear(): void { this.running.clear() }

  accept(event: any): void {
    if (event?.type === "server.connected") { this.clear(); return }
    if (event?.type === "shell.exited" || event?.type === "shell.deleted") {
      for (const [pid, value] of this.running) if (value.id === event.data?.id) this.running.delete(pid)
      return
    }
    if (event?.type !== "shell.created") return
    const info = event.data?.info, pid = info?.pid, sessionID = info?.metadata?.sessionID, started = info?.time?.started
    if (!Number.isSafeInteger(pid) || pid <= 0 || typeof sessionID !== "string" || !sessionID.startsWith("ses_")
      || typeof info.id !== "string" || info.status !== "running" || !Number.isFinite(started)) return
    if ((this.running.get(pid)?.started ?? -Infinity) <= started) this.running.set(pid, { id: info.id, pid, sessionID, started })
  }

  get(pid: number, at: number): ShellOwner | undefined {
    const owner = this.running.get(pid)
    return owner && owner.started <= at ? owner : undefined
  }
}

function watchShells(ctx: any, owners: ShellOwners): () => void {
  const controller = new AbortController()
  let stopped = false, iterator: AsyncIterator<any> | undefined
  void (async () => {
    try {
      iterator = ctx.event.subscribe({ types: ["shell.created", "shell.exited", "shell.deleted"], signal: controller.signal })[Symbol.asyncIterator]()
      while (!stopped) {
        const next = await iterator.next()
        if (next.done || stopped) break
        owners.accept(next.value)
      }
    } catch { /* No native provenance means no ownership-dependent refusal. */ }
    finally { owners.clear() }
  })()
  return () => {
    stopped = true
    owners.clear()
    controller.abort()
    try { void Promise.resolve(iterator?.return?.()).catch(() => {}) } catch {}
  }
}

async function ownership(ctx: any, owners: ShellOwners, scope: RelayScope, pid: number, at: number): Promise<string> {
  if (scope.status !== "inside") return "unknown"
  const owner = owners.get(pid, at)
  if (!owner) return "unknown"
  if (scope.lineage.includes(owner.sessionID)) return "own"
  const target = await relayScope(ctx, owner.sessionID)
  if (target.status === "unknown") return "unknown"
  if (target.status === "outside") return "other"
  if (target.legID === scope.legID) return "own"
  const socket = scope.leg.metadata?.socket, other = target.leg.metadata?.socket
  // Same-socket own attempts belong to the same leg, as R2's session closure does.
  return typeof socket === "string" && typeof other === "string" ? socket === other ? "own" : "other" : "unknown"
}

function killArguments(args: Word[]): { pids: number[]; readOnly: boolean } {
  const pids: number[] = []
  let signal: string | undefined
  for (let i = 0; i < args.length; i++) {
    const word = args[i]
    if (word.dynamic) continue
    if (["-l", "-L", "--list", "--table"].includes(word.value)) return { pids: [], readOnly: true }
    if (["-s", "-n", "--signal"].includes(word.value) && args[i + 1]) {
      const next = args[++i]
      signal = next.dynamic ? undefined : next.value
    } else if (word.value.startsWith("--signal=")) signal = word.value.slice("--signal=".length)
    else if (word.value === "-0") signal = "0"
    else if (/^\d+$/.test(word.value) && Number.isSafeInteger(Number(word.value))) pids.push(Number(word.value))
  }
  return { pids, readOnly: signal === "0" }
}

function gitCommand(words: Word[], directory: string | null): { verb: string; rest: Word[]; repo: string | null } {
  const args = words.slice(1)
  let repo = directory
  while (args[0]?.value.startsWith("-") && !args[0].dynamic) {
    const optionWord = args.shift()!, option = optionWord.value
    if (option === "-C" && args[0]) {
      const path = args.shift()!
      repo = path.dynamic || path.glob ? null : resolvePath(path.value, repo)
    } else if (option.startsWith("-C") && option.length > 2) repo = optionWord.glob ? null : resolvePath(option.slice(2), repo)
    else if (["-c", "--git-dir", "--work-tree"].includes(option) && args[0]) {
      const path = args.shift()!
      if (option === "--work-tree") repo = path.dynamic || path.glob ? null : resolvePath(path.value, repo)
    }
  }
  return { verb: args[0] && !args[0].dynamic ? args.shift()!.value : "", rest: args, repo }
}

/** The named C2 predicates, with the Conductor-authorized real native starting directory. */
export async function commandRefusal(input: unknown, nativeDirectory: unknown,
  facts: { roots: () => Promise<Roots | null>; owner: (pid: number) => Promise<string> }): Promise<string | null> {
  if (!record(input) || typeof (input.command ?? input.cmd) !== "string") return null
  try {
    const native = resolvePath(nativeDirectory, null)
    const explicit = input.workdir ?? input.cwd
    const cwd = explicit === undefined || explicit === null || explicit === "" ? native : resolvePath(explicit, native)
    let rootsRead = false, roots: Roots | null = null
    const getRoots = async () => {
      if (!rootsRead) {
        rootsRead = true
        try { roots = await facts.roots() } catch {}
      }
      return roots
    }
    for (const segment of segments(input.command ?? input.cmd, cwd)) {
      const words = segment.words
      if (words[0].dynamic) continue
      const rule = serviceRule(words)
      if (rule) return `relay leg guard (C2): ${rule} command refused in a relay leg`
      const name = words[0].value.split("/").at(-1), args = words.slice(1)
      if (name === "rm") {
        const flags = args.filter((word) => !word.dynamic && word.value.startsWith("-") && !word.value.startsWith("--"))
          .map((word) => word.value.slice(1)).join("")
        const has = (flag: string) => args.some((word) => !word.dynamic && word.value === flag)
        // Recursive, with or without -f: with no terminal, rm -r never prompts and deletes as rm -rf does.
        if (flags.toLowerCase().includes("r") || has("--recursive")) {
          const knownRoots = await getRoots()
          if (!knownRoots) return "relay leg guard (C2): cannot verify worktree/scratch roots from Room; recursive rm refused"
          const allowed = knownRoots.scratch ? [knownRoots.worktree, knownRoots.scratch] : [knownRoots.worktree]
          for (const target of args.filter((word) => !word.dynamic && !word.glob && !word.value.startsWith("-"))) {
            const path = resolvePath(target.value, segment.cwd)
            if (path && !under(path, allowed)) return "relay leg guard (C2): recursive rm outside the worktree and scratch roots refused"
          }
        }
      }
      if (name === "git") {
        const git = gitCommand(words, segment.cwd)
        const known = git.rest.filter((word) => !word.dynamic).map((word) => word.value)
        if (git.verb === "reset" && known.includes("--hard")) return "relay leg guard (C2): git reset --hard refused in a relay leg"
        if (git.verb === "push" && known.some((arg) => ["-f", "--force"].includes(arg) || arg.startsWith("--force-with-lease") || arg.startsWith("+"))) {
          return "relay leg guard (C2): forced push refused in a relay leg"
        }
        if (["branch", "push"].includes(git.verb) && known.some((arg) => ["-d", "-D", "--delete"].includes(arg))) {
          const knownRoots = await getRoots()
          if (!knownRoots) return "relay leg guard (C2): cannot verify worktree root from Room; branch deletion refused"
          if (git.repo && !under(git.repo, [knownRoots.worktree])) return "relay leg guard (C2): branch deletion outside the worktree refused"
        }
      }
      if (name === "kill") {
        const killed = killArguments(args)
        if (!killed.readOnly) for (const pid of killed.pids) {
          if (await facts.owner(pid) === "other") return "relay leg guard (C2): kill of a process outside this leg's session family refused"
        }
      }
    }
  } catch { /* Unparsable input or an owner read failure decides nothing; root-scoped refusals already returned. */ }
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
      if (metadata.launcher === "oc_relay" && auditRowSet.has(metadata.row)) return { status: "outside" }
      if (metadata.launcher === "oc_relay" && legRowSet.has(metadata.row)) {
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
//   slice_labels=opc-relay-series,opc-proxy-plugins,
//   kind=ast,
//   comment=Refuses the named C2 commands only in metadata-identified relay legs and helpers, reading each relay row group from config/stamp_rows.json and every service or restart command predicate from config/lifecycle_commands.json, resolving root facts from one bounded Room.relay_roots launcher call whose absence fails only the recursive-rm and branch-deletion rules closed, and keeping positive native shell ownership; auditors, unknown scope and read-only commands are untouched.,
// ]
export async function setupRelayLegGuard(ctx: any, options: any = {}): Promise<() => void> {
  const refused = new Map<string, string>()
  const owners = new ShellOwners(), stop = watchShells(ctx, owners)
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
      const at = Date.now()
      const refusal = await commandRefusal(event.input, ctx.location?.directory, {
        roots: () => (options.roots ?? relayRoots)(scope),
        owner: (pid) => ownership(ctx, owners, scope, pid, at),
      })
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
  return () => { refused.clear(); stop() }
}

const RelayLegGuardPlugin = { id: "opencode-companion.relay-leg-guard", setup: setupRelayLegGuard }
export default RelayLegGuardPlugin
