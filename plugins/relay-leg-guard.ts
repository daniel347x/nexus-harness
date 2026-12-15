/**
 * Effect-native C2 guard for relay implementation legs (never relay auditors or non-relay sessions).
 *
 * Scope and root facts come from ONE first-class path per shell call (Desk D-642 (2), I-15):
 *   1. Walk the session's own `parentID` chain nearest-first through OpenCode's in-process
 *      `ctx.session.get` (cycle-checked, zero launch-metadata reads).
 *   2. Make ONE `bash <oc.sh> room relay roots --chain <id1,id2,...> --json` call through
 *      `plugins/index.ts`'s Effect-native `runScopedJSON` (zero local subprocess deadlines; fiber
 *      interruption kills `-pgid` and reaps uninterruptibly).
 *   3. `data.found === false` (`no_row` or non-relay role) is outside coverage, never "not ours".
 *      `data.found === true` scopes the call inside `{ legID, socket, rootsFound, roots }`.
 *      Any read failure, cycle, `unknown_coverage`, `not_known`, non-zero exit, or malformed answer
 *      fails closed directly in `execute.before` with `Tool.Error` (direct and nested calls alike).
 *
 * Minimal direct `kill` ownership check (U3H-T1):
 *   - Read-only `kill -0` / `-l` / `-L` / `--list` / `--table` and target `0` (own detached shell
 *     process group, `core/src/shell.ts:1171`) stay allowed.
 *   - Broadcast target `-1` is refused unconditionally (`Tool.Error`).
 *   - Literal numeric PID (`pid > 0`) and literal numeric PGID (`-pgid`, `pgid > 0`) perform ONE
 *     direct O(1) OS read on `/proc/<id>`: same UID (`lstatSync`), live group-leader proof
 *     (`pgrp === pgid` parsed after the last `)` in `/proc/<pgid>/stat` for `-<pgid>`), and a
 *     single valid `OPENCODE_SESSION_ID` (`ses_...`, `tool/plugin/shell.ts:571`) in
 *     `/proc/<id>/environ`, resolved through `relayScope`. Only positively proven `own` (same leg
 *     or same-socket attempt) is allowed; everything else fails closed (`Tool.Error`).
 *
 * Honest stated limits (U3H-T1, not hidden and never inferred):
 *   (i)   The unseen microsecond PID-reuse interval between `execute.before` and bash executing
 *         `kill` is an accepted stated limit under Dan [ap:H72OHQ] (no blanket raw-kill refusal
 *         or custom kill-wrapper tool indirection is built solely for it).
 *   (ii)  An identity-sanitizing child (cleared `OPENCODE_SESSION_ID`) or a leaderless orphan
 *         process group (`ENOENT` or `pgrp !== pgid`) genuinely reads `unknown` and fails closed
 *         without scanning `/proc`.
 *   (iii) Dynamic shell targets (`kill $PID`, `kill -$PGID`, `kill $(...)`) are outside static
 *         `execute.before` lexical inspection — a lexical coverage limit unchanged from the pin
 *         `28dab6a91` (not labelled a deliberate bypass).
 *   (iv)  Same-user forging of `OPENCODE_SESSION_ID` in a process environment remains Design
 *         §6.5's same-user deliberate-bypass limit.
 */
import { lstatSync, readFileSync, readlinkSync } from "node:fs"
import { homedir } from "node:os"
import { posix } from "node:path"
import { Effect } from "effect"
import { Tool } from "@opencode/plugin/effect"
import { loadLifecycleCommands } from "./companion-schema.ts"
import { stableEntry } from "./source-context.ts"

type RecordValue = Record<string, any>

export type Roots = { worktree: string; scratch: string | null }

export type RelayScope =
  | {
      status: "inside"
      sessionID: string
      legID: string
      socket: string | null
      chain: string[]
      rootsFound: boolean
      roots: Roots | null
    }
  | { status: "outside"; sessionID: string; chain: string[] }
  | { status: "unknown"; code: string; reason: string }

export type KillTarget =
  | { kind: "pid"; id: number }
  | { kind: "pgid"; id: number }
  | { kind: "self_group" }
  | { kind: "broadcast" }

export type ProcReader = {
  getuid: () => number
  lstat: (path: string) => { uid: number }
  readFile: (path: string) => Buffer | string
}

export type KillVerdict = { status: "own" } | { status: "refuse"; reason: string }

const LIFECYCLE = loadLifecycleCommands()
const SERVICE_VERBS = new Set(LIFECYCLE.service_verbs)
const SHELL_INTERPRETERS = new Set(LIFECYCLE.shell_interpreters)
const RESTART_SCRIPT_NAMES = new Set(LIFECYCLE.restart_script_names)
const RESTART_SCRIPT_RE = new RegExp(LIFECYCLE.restart_script_pattern)
const SESSION_ID_RE = /^ses_[A-Za-z0-9_-]+$/

const record = (value: any): value is RecordValue => value !== null && typeof value === "object" && !Array.isArray(value)
const unwrap = (value: any) => (record(value) && "data" in value ? value.data : value)
const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error))

const defaultProcReader: ProcReader = {
  getuid: () => (typeof process.getuid === "function" ? process.getuid() : -1),
  lstat: (path) => lstatSync(path),
  readFile: (path) => readFileSync(path),
}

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
  const text = commandText(command)
  const tokens: Array<Word | string> = []
  let word: Word | undefined
  let quote = ""
  const start = () => (word ??= { value: "", dynamic: false, quoted: false, glob: false })
  const finish = () => {
    if (word) tokens.push(word)
    word = undefined
  }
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
      if (c === '"') {
        quote = ""
        continue
      }
      if (c === "`" || (c === "$" && text[i + 1] === "(")) throw new Doubt("Command expansion is not established")
      if (c === "$") start().dynamic = true
      start().value += c
      continue
    }
    if (c === "'" || c === '"') {
      start().quoted = true
      quote = c
      continue
    }
    if (c === "`" || (c === "$" && text[i + 1] === "(")) throw new Doubt("Command expansion is not established")
    if (c === "$") start().dynamic = true
    if ("*?[".includes(c)) start().glob = true
    if (" \t\r".includes(c)) {
      finish()
      continue
    }
    if (";&|()\n".includes(c)) {
      finish()
      tokens.push(c)
      continue
    }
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
  const parts = path.split("/")
  const links = new Set<string>()
  while (parts.length) {
    const part = parts.shift()!
    if (!part || part === ".") continue
    if (part === "..") {
      current = posix.dirname(current)
      continue
    }
    const next = posix.join(current, part)
    let isLink = false
    try {
      isLink = lstatSync(next).isSymbolicLink()
    } catch (error: any) {
      if (["ENOENT", "ENOTDIR"].includes(error?.code)) {
        current = next
        continue
      }
      if (["EACCES", "EPERM", "ELOOP", "ENAMETOOLONG"].includes(error?.code)) return null
      throw error
    }
    if (isLink) {
      if (links.has(next)) return null
      links.add(next)
      let target: string
      try {
        target = readlinkSync(next)
      } catch (error: any) {
        if (["ENOENT", "ENOTDIR", "EINVAL", "EACCES", "EPERM", "ELOOP"].includes(error?.code)) return null
        throw error
      }
      parts.unshift(...target.split("/"))
      if (target.startsWith("/")) current = "/"
      continue
    }
    current = next
  }
  return current
}

function under(path: string, roots: string[]): boolean {
  return roots.some((root) => path === root || path.startsWith(root === "/" ? "/" : root + "/"))
}

/** The same wrapper and bash/sh -c boundaries as destructive_scan's shell_commands. */
function segments(command: string, cwd: string | null = null): Segment[] {
  const result: Segment[] = []
  const tokens = [...lex(command), ";"]
  const saved: Array<string | null> = []
  let words: Word[] = []
  let previous = ";"
  for (const [index, token] of tokens.entries()) {
    if (typeof token !== "string") {
      words.push(token)
      continue
    }
    while (
      words.length &&
      ((!words[0].quoted && /^\w+=/.test(words[0].value)) ||
        (["sudo", "command", "exec"].includes(words[0].value) && !words[0].dynamic))
    ) {
      words = words.slice(1)
    }
    if (words.length) {
      const name = words[0].value.split("/").at(-1)
      if (name === "cd" && !words[0].dynamic && words[1]) {
        cwd =
          words[1].dynamic ||
          words[1].glob ||
          ["&", "|"].includes(previous) ||
          (token === "&" && tokens[index + 1] !== "&")
            ? null
            : resolvePath(words[1].value, cwd)
      } else if (
        !words[0].dynamic &&
        ["bash", "sh"].includes(name ?? "") &&
        words.length >= 3 &&
        words[1].value.startsWith("-") &&
        words[1].value.replace(/^-+/, "").includes("c") &&
        !words[2].dynamic
      ) {
        result.push(...segments(words[2].value, cwd))
      } else {
        result.push({ words, cwd })
      }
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
  const name = words[0].value.split("/").at(-1)
  const args = words.slice(1)
  if (
    name === "opencode" &&
    args[0]?.value === LIFECYCLE.opencode_service_subcommand &&
    !args[0].dynamic &&
    args[1] &&
    !args[1].dynamic &&
    SERVICE_VERBS.has(args[1].value)
  ) {
    return "service lifecycle"
  }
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
  return scripts.some(
    (script) =>
      script !== undefined &&
      (RESTART_SCRIPT_NAMES.has(script.replace(/\.py$/, "").replace(/\.sh$/, "")) || RESTART_SCRIPT_RE.test(script)),
  )
    ? "restart script"
    : null
}

export function serviceRefusal(command: unknown): string | null {
  if (typeof command !== "string") return null
  try {
    for (const segment of segments(command)) {
      const rule = serviceRule(segment.words)
      if (rule) return `relay leg guard (C2): ${rule} command refused in a relay leg`
    }
  } catch (error) {
    if (error instanceof Doubt) return null
    throw error
  }
  return null
}

/** The exact I-15 launcher argument tail: chain-based Room.session_chain + Room.relay_roots in one call. */
export function roomRootsCommand(chain: readonly string[]): string[] {
  return ["room", "relay", "roots", "--chain", chain.join(","), "--json"]
}

/** Parse worktree and nullable scratch from a Room relay roots answer when roots_found is true. */
export function roomRoots(answer: any): Roots | null {
  if (!record(answer) || answer.ok !== true || !record(answer.data) || answer.data.found !== true) return null
  if (answer.data.roots_found === false) return null
  const worktree = resolvePath(answer.data.worktree, null)
  if (!worktree) return null
  if (answer.data.scratch === null) return { worktree, scratch: null }
  const scratch = resolvePath(answer.data.scratch, worktree)
  return scratch ? { worktree, scratch } : null
}

function invokeScopedJSON(command: string, args: readonly string[]): Effect.Effect<any, Error> {
  return Effect.gen(function* () {
    const mod = yield* Effect.tryPromise({
      try: () => import("./index.ts"),
      catch: (err) => (err instanceof Error ? err : new Error(String(err))),
    })
    return yield* mod.runScopedJSON(command, args)
  })
}

function asEffect<T>(valueOrThunk: () => any): Effect.Effect<T, Error> {
  return Effect.gen(function* () {
    let raw: any
    try {
      raw = valueOrThunk()
    } catch (err) {
      return yield* Effect.fail(err instanceof Error ? err : new Error(String(err)))
    }
    if (raw && typeof raw === "object" && typeof raw.then === "function") {
      return yield* Effect.tryPromise({
        try: () => raw as Promise<T>,
        catch: (err) => (err instanceof Error ? err : new Error(String(err))),
      })
    }
    if (raw && typeof raw === "object" && typeof raw.pipe === "function") {
      return yield* (raw as Effect.Effect<T, unknown>).pipe(
        Effect.catch((err) => Effect.fail(err instanceof Error ? err : new Error(String(err)))),
      )
    }
    return raw as T
  })
}

function readSessionEffect(ctx: any, sessionID: string): Effect.Effect<any, Error> {
  return Effect.gen(function* () {
    if (!ctx?.session || typeof ctx.session.get !== "function") {
      return yield* Effect.fail(new Error("ctx.session.get is unavailable"))
    }
    const value = yield* asEffect<any>(() => ctx.session.get({ sessionID }))
    return unwrap(value)
  })
}

/** Walk OpenCode's first-class `parentID` chain nearest-first via `ctx.session.get` (cycle-checked). */
export function gatherSessionChain(ctx: any, sessionID: unknown): Effect.Effect<string[], Error> {
  return Effect.gen(function* () {
    if (typeof sessionID !== "string" || !sessionID) {
      return yield* Effect.fail(new Error("missing or non-string sessionID"))
    }
    const seen = new Set<string>()
    const chain: string[] = []
    let current: string | undefined = sessionID
    while (current) {
      if (seen.has(current)) {
        return yield* Effect.fail(new Error(`session parentID cycle at ${current}`))
      }
      seen.add(current)
      chain.push(current)
      const session = yield* readSessionEffect(ctx, current)
      if (!record(session) || session.id !== current) {
        return yield* Effect.fail(new Error(`ctx.session.get(${current}) returned malformed session`))
      }
      const parent = session.parentID
      if (parent === undefined || parent === null || parent === "") break
      if (typeof parent !== "string") {
        return yield* Effect.fail(new Error(`session ${current} has non-string parentID`))
      }
      current = parent
    }
    return chain
  })
}

/** Interpret one I-15 `oc.sh room relay roots --chain` JSON envelope. */
export function parseRelayScopeAnswer(answer: unknown, sessionID: string, chain: string[]): RelayScope {
  if (!record(answer)) {
    return { status: "unknown", code: "malformed_answer", reason: "malformed_answer: Room returned a non-object" }
  }
  if (answer.ok !== true) {
    const code =
      (typeof answer.code === "string" && answer.code) ||
      (record(answer.error) && typeof answer.error.code === "string" && answer.error.code) ||
      "unknown_coverage"
    const msg =
      (typeof answer.message === "string" && answer.message) ||
      (record(answer.error) && typeof answer.error.message === "string" && answer.error.message) ||
      "Room relay roots check failed"
    return { status: "unknown", code, reason: `${code}: ${msg}` }
  }
  const data = answer.data
  if (!record(data) || typeof data.found !== "boolean") {
    return { status: "unknown", code: "malformed_answer", reason: "malformed_answer: missing boolean data.found" }
  }
  if (data.found === false) {
    return { status: "outside", sessionID, chain }
  }
  if (typeof data.leg !== "string" || !data.leg || typeof data.roots_found !== "boolean") {
    return { status: "unknown", code: "malformed_answer", reason: "malformed_answer: missing leg or roots_found" }
  }
  const socket = typeof data.socket === "string" && data.socket.length > 0 ? data.socket : null
  const roots = data.roots_found ? roomRoots(answer) : null
  return {
    status: "inside",
    sessionID,
    legID: data.leg,
    socket,
    chain,
    rootsFound: data.roots_found,
    roots,
  }
}

// @beacon[
//   id=relay-leg-guard@relayScope,
//   slice_labels=opc-relay-series,opc-proxy-plugins,opc-opencode-sessions,
//   kind=ast,
//   comment=Desk D-642 (2) I-15 relay scope: walks OpenCode's first-class parentID chain via ctx.session.get and makes ONE runScopedJSON call to oc.sh room relay roots --chain <ids> --json, separating no_row/non-relay outside coverage from positively scoped relay legs (by role='relay-leg' only) and failing closed on unknown_coverage, cycles, or read errors.,
// ]
export function relayScope(ctx: any, sessionID: unknown, options: any = {}): Effect.Effect<RelayScope, never> {
  return Effect.gen(function* () {
    const chainResult = yield* gatherSessionChain(ctx, sessionID).pipe(
      Effect.map((chain) => ({ ok: true as const, chain })),
      Effect.catch((err) => Effect.succeed({ ok: false as const, reason: errorText(err) })),
    )
    if (!chainResult.ok) {
      return { status: "unknown" as const, code: "session_get_failed", reason: `session_get_failed: ${chainResult.reason}` }
    }
    const ocSh = options.ocSh ?? stableEntry("scripts/oc.sh")
    const run = options.run ?? invokeScopedJSON
    const answerResult = yield* asEffect<unknown>(() => run("bash", [ocSh, ...roomRootsCommand(chainResult.chain)])).pipe(
      Effect.map((answer: unknown) => ({ ok: true as const, answer })),
      Effect.catch((err: unknown) => Effect.succeed({ ok: false as const, reason: errorText(err) })),
    )
    if (!answerResult.ok) {
      return {
        status: "unknown" as const,
        code: "unknown_coverage",
        reason: `unknown_coverage: ${answerResult.reason}`,
      }
    }
    return parseRelayScopeAnswer(answerResult.answer, sessionID as string, chainResult.chain)
  })
}

function parseKillTarget(token: string): KillTarget | null {
  if (token === "0" || token === "-0") return { kind: "self_group" }
  if (token === "-1") return { kind: "broadcast" }
  if (/^\d+$/.test(token)) {
    const id = Number(token)
    return Number.isSafeInteger(id) && id > 0 ? { kind: "pid", id } : null
  }
  if (/^-\d+$/.test(token)) {
    const id = Number(token.slice(1))
    return Number.isSafeInteger(id) && id > 1 ? { kind: "pgid", id } : null
  }
  return null
}

/** Parse POSIX `kill` arguments, distinguishing signal flags from literal PID, `-pgid`, `0`, and `-1` targets. */
export function killArguments(args: Word[]): { targets: KillTarget[]; readOnly: boolean } {
  const targets: KillTarget[] = []
  let signal: string | undefined
  let afterDoubleDash = false
  let signalSpecified = false
  let seenTarget = false

  for (let i = 0; i < args.length; i++) {
    const word = args[i]
    if (word.dynamic) continue
    const value = word.value

    if (!afterDoubleDash && value === "--") {
      afterDoubleDash = true
      continue
    }

    if (!afterDoubleDash && !seenTarget) {
      if (["-l", "-L", "--list", "--table"].includes(value) || value.startsWith("--list=")) {
        return { targets: [], readOnly: true }
      }
      if (["-s", "-n", "--signal"].includes(value)) {
        const next = args[++i]
        signal = next && !next.dynamic ? next.value : undefined
        signalSpecified = true
        continue
      }
      if (value.startsWith("--signal=")) {
        signal = value.slice("--signal=".length)
        signalSpecified = true
        continue
      }
      if (!signalSpecified && (value === "-0" || /^-[A-Za-z][A-Za-z0-9+_-]*$/.test(value))) {
        signal = value.slice(1)
        signalSpecified = true
        continue
      }
      if (!signalSpecified && /^-\d+$/.test(value) && i + 1 < args.length) {
        signal = value.slice(1)
        signalSpecified = true
        continue
      }
    }

    const parsed = parseKillTarget(value)
    if (parsed) {
      seenTarget = true
      targets.push(parsed)
    }
  }

  const readOnly = signal === "0" || signal === "SIGNULL" || signal === "NULL"
  return { targets, readOnly }
}

/**
 * Direct O(1) `/proc/<id>` ownership read (U3H-T1): verifies same UID, verifies `pgrp === pgid`
 * after the last `)` in `/proc/<pgid>/stat` for PGID targets, and extracts one single valid
 * `OPENCODE_SESSION_ID` (`ses_...`) from `/proc/<id>/environ`. Never scans `/proc`.
 */
export function readProcSession(
  target: { kind: "pid" | "pgid"; id: number },
  proc: ProcReader = defaultProcReader,
): { ok: true; sessionID: string } | { ok: false; reason: string } {
  const myUid = proc.getuid()
  if (!Number.isSafeInteger(myUid) || myUid < 0) {
    return { ok: false, reason: "cannot determine current UID" }
  }
  let stat: { uid: number }
  try {
    stat = proc.lstat(`/proc/${target.id}`)
  } catch (error: any) {
    return { ok: false, reason: `cannot stat /proc/${target.id} (${error?.code ?? errorText(error)})` }
  }
  if (stat.uid !== myUid) {
    return { ok: false, reason: `/proc/${target.id} UID ${stat.uid} does not match current UID ${myUid}` }
  }

  if (target.kind === "pgid") {
    let statText: string
    try {
      const raw = proc.readFile(`/proc/${target.id}/stat`)
      statText = Buffer.isBuffer(raw) ? raw.toString("utf8") : String(raw)
    } catch (error: any) {
      return { ok: false, reason: `cannot read /proc/${target.id}/stat (${error?.code ?? errorText(error)})` }
    }
    const closeParen = statText.lastIndexOf(")")
    if (closeParen < 0) {
      return { ok: false, reason: `/proc/${target.id}/stat missing closing ')'` }
    }
    const after = statText.slice(closeParen + 1).trim().split(/\s+/)
    // After ')': [0]=state, [1]=ppid, [2]=pgrp
    const pgrpText = after[2]
    if (!pgrpText || !/^\d+$/.test(pgrpText) || Number(pgrpText) !== target.id) {
      return { ok: false, reason: `/proc/${target.id}/stat pgrp ${pgrpText ?? "<missing>"} !== ${target.id}` }
    }
  }

  let environText: string
  try {
    const raw = proc.readFile(`/proc/${target.id}/environ`)
    environText = Buffer.isBuffer(raw) ? raw.toString("utf8") : String(raw)
  } catch (error: any) {
    return { ok: false, reason: `cannot read /proc/${target.id}/environ (${error?.code ?? errorText(error)})` }
  }
  const matches = environText.split("\0").filter((entry) => entry.startsWith("OPENCODE_SESSION_ID="))
  if (matches.length === 0) {
    return { ok: false, reason: `/proc/${target.id}/environ has no OPENCODE_SESSION_ID` }
  }
  if (matches.length > 1) {
    return { ok: false, reason: `/proc/${target.id}/environ has duplicate OPENCODE_SESSION_ID` }
  }
  const sessionID = matches[0].slice("OPENCODE_SESSION_ID=".length)
  if (!SESSION_ID_RE.test(sessionID)) {
    return { ok: false, reason: `/proc/${target.id}/environ has invalid OPENCODE_SESSION_ID` }
  }
  return { ok: true, sessionID }
}

/** Judge one `kill` target against a positively scoped relay leg; allow ONLY positively proven `own`. */
export function killOwnership(
  ctx: any,
  scope: Extract<RelayScope, { status: "inside" }>,
  target: KillTarget,
  options: any = {},
): Effect.Effect<KillVerdict, never> {
  if (target.kind === "self_group") return Effect.succeed({ status: "own" })
  if (target.kind === "broadcast") {
    return Effect.succeed({ status: "refuse", reason: "relay leg guard (C2): broadcast kill -1 refused in a relay leg" })
  }
  return Effect.gen(function* () {
    const label = target.kind === "pgid" ? `-${target.id}` : String(target.id)
    const procInfo = readProcSession(target, options.proc ?? defaultProcReader)
    if (!procInfo.ok) {
      return {
        status: "refuse" as const,
        reason: `relay leg guard (C2): cannot verify kill target ${label} (${procInfo.reason}); kill refused`,
      }
    }
    const legIdx = scope.chain.indexOf(scope.legID)
    const ownLineage = legIdx >= 0 ? scope.chain.slice(0, legIdx + 1) : [scope.sessionID]
    if (ownLineage.includes(procInfo.sessionID)) {
      return { status: "own" as const }
    }
    const targetScope = yield* relayScope(ctx, procInfo.sessionID, options)
    if (targetScope.status === "inside") {
      if (targetScope.legID === scope.legID) return { status: "own" as const }
      if (scope.socket && targetScope.socket && scope.socket === targetScope.socket) return { status: "own" as const }
      return {
        status: "refuse" as const,
        reason: `relay leg guard (C2): kill of target ${label} belonging to another relay leg (${targetScope.legID}) refused`,
      }
    }
    if (targetScope.status === "outside") {
      return {
        status: "refuse" as const,
        reason: `relay leg guard (C2): kill of target ${label} outside this leg's session family (${procInfo.sessionID}, no relay-leg row) refused`,
      }
    }
    return {
      status: "refuse" as const,
      reason: `relay leg guard (C2): cannot verify owner of target ${label} (${targetScope.reason}); kill refused`,
    }
  })
}

function gitCommand(words: Word[], directory: string | null): { verb: string; rest: Word[]; repo: string | null } {
  const args = words.slice(1)
  let repo = directory
  while (args[0]?.value.startsWith("-") && !args[0].dynamic) {
    const optionWord = args.shift()!
    const option = optionWord.value
    if (option === "-C" && args[0]) {
      const path = args.shift()!
      repo = path.dynamic || path.glob ? null : resolvePath(path.value, repo)
    } else if (option.startsWith("-C") && option.length > 2) {
      repo = optionWord.glob ? null : resolvePath(option.slice(2), repo)
    } else if (["-c", "--git-dir", "--work-tree"].includes(option) && args[0]) {
      const path = args.shift()!
      if (option === "--work-tree") repo = path.dynamic || path.glob ? null : resolvePath(path.value, repo)
    }
  }
  return { verb: args[0] && !args[0].dynamic ? args.shift()!.value : "", rest: args, repo }
}

/** The named C2 predicates, evaluated inside an Effect fiber with pre-resolved Room roots and O(1) kill checks. */
export function commandRefusal(
  input: unknown,
  nativeDirectory: unknown,
  facts: { roots: Roots | null; checkKill: (target: KillTarget) => Effect.Effect<KillVerdict, never> },
): Effect.Effect<string | null, Error> {
  return Effect.gen(function* () {
    if (!record(input) || typeof (input.command ?? input.cmd) !== "string") return null
    const native = resolvePath(nativeDirectory, null)
    const explicit = input.workdir ?? input.cwd
    const cwd = explicit === undefined || explicit === null || explicit === "" ? native : resolvePath(explicit, native)
    let parsedSegments: Segment[]
    try {
      parsedSegments = segments(input.command ?? input.cmd, cwd)
    } catch (error) {
      if (error instanceof Doubt) return null
      return yield* Effect.fail(error instanceof Error ? error : new Error(String(error)))
    }
    for (const segment of parsedSegments) {
      const words = segment.words
      if (words[0].dynamic) continue
      const rule = serviceRule(words)
      if (rule) return `relay leg guard (C2): ${rule} command refused in a relay leg`
      const name = words[0].value.split("/").at(-1)
      const args = words.slice(1)
      if (name === "rm") {
        const flags = args
          .filter((word) => !word.dynamic && word.value.startsWith("-") && !word.value.startsWith("--"))
          .map((word) => word.value.slice(1))
          .join("")
        const has = (flag: string) => args.some((word) => !word.dynamic && word.value === flag)
        if (flags.toLowerCase().includes("r") || has("--recursive")) {
          const knownRoots = facts.roots
          if (!knownRoots) return "relay leg guard (C2): cannot verify worktree/scratch roots from Room; recursive rm refused"
          const allowed = knownRoots.scratch ? [knownRoots.worktree, knownRoots.scratch] : [knownRoots.worktree]
          for (const target of args.filter((word) => !word.dynamic && !word.glob && !word.value.startsWith("-"))) {
            const path = resolvePath(target.value, segment.cwd)
            if (path && !under(path, allowed)) {
              return "relay leg guard (C2): recursive rm outside the worktree and scratch roots refused"
            }
          }
        }
      }
      if (name === "git") {
        const git = gitCommand(words, segment.cwd)
        const known = git.rest.filter((word) => !word.dynamic).map((word) => word.value)
        if (git.verb === "reset" && known.includes("--hard")) return "relay leg guard (C2): git reset --hard refused in a relay leg"
        if (
          git.verb === "push" &&
          known.some((arg) => ["-f", "--force"].includes(arg) || arg.startsWith("--force-with-lease") || arg.startsWith("+"))
        ) {
          return "relay leg guard (C2): forced push refused in a relay leg"
        }
        if (["branch", "push"].includes(git.verb) && known.some((arg) => ["-d", "-D", "--delete"].includes(arg))) {
          const knownRoots = facts.roots
          if (!knownRoots) return "relay leg guard (C2): cannot verify worktree root from Room; branch deletion refused"
          if (git.repo && !under(git.repo, [knownRoots.worktree])) {
            return "relay leg guard (C2): branch deletion outside the worktree refused"
          }
        }
      }
      if (name === "kill") {
        const killed = killArguments(args)
        if (!killed.readOnly) {
          for (const target of killed.targets) {
            const verdict = yield* facts.checkKill(target)
            if (verdict.status !== "own") return verdict.reason
          }
        }
      }
    }
    return null
  })
}

function registerToolHook(ctx: any, name: string, callback: any): Effect.Effect<any, Error> {
  const raw = ctx.tool.hook(name, callback)
  if (raw && typeof raw === "object" && typeof raw.then === "function") {
    return Effect.tryPromise({
      try: () => raw,
      catch: (err) => (err instanceof Error ? err : new Error(String(err))),
    })
  }
  return raw
}

// @beacon[
//   id=relay-leg-guard@effectRelayLegGuard,
//   slice_labels=opc-relay-series,opc-proxy-plugins,opc-opencode-sessions,
//   kind=ast,
//   comment=Effect-native execute.before direct Tool.Error relay-leg guard: resolves Desk D-642 (2) I-15 relay scope via parentID chain + ONE runScopedJSON oc.sh room relay roots --chain call (failing closed on unknown_coverage or read errors, no_row outside coverage), enforces C2 service/rm/git rules, and checks literal PID and -pgid kill targets via direct O(1) /proc/<id> UID, pgrp===pgid, and OPENCODE_SESSION_ID ownership (U3H-T1) with zero caches or local deadlines.,
// ]
export function effectRelayLegGuard(ctx: any, options: any = {}) {
  return Effect.gen(function* () {
    yield* registerToolHook(ctx, "execute.before", (event: any) =>
      Effect.gen(function* () {
        if (!event || event.tool !== "shell") return
        if (typeof event.sessionID !== "string" || !event.sessionID) {
          return yield* Effect.fail(new Tool.Error({ message: "relay leg guard (C2): shell call missing sessionID; refused" }))
        }
        const scope = yield* relayScope(ctx, event.sessionID, options)
        if (scope.status === "outside") return
        if (scope.status === "unknown") {
          return yield* Effect.fail(
            new Tool.Error({
              message: `relay leg guard (C2): cannot verify relay scope (${scope.reason}); shell call refused`,
            }),
          )
        }
        if (!record(event.input)) return
        const roots = options.roots !== undefined ? options.roots : scope.roots
        const refusal = yield* commandRefusal(event.input, ctx.location?.directory, {
          roots,
          checkKill: (target) => killOwnership(ctx, scope, target, options),
        }).pipe(
          Effect.catch((error) =>
            Effect.fail(
              new Tool.Error({
                message: `relay leg guard (C2): command inspection failed (${errorText(error)}); shell call refused`,
                error,
              }),
            ),
          ),
        )
        if (refusal) {
          return yield* Effect.fail(new Tool.Error({ message: refusal }))
        }
      }),
    )
  })
}

const RelayLegGuardPlugin = { id: "opencode-companion.relay-leg-guard", effect: effectRelayLegGuard }
export default RelayLegGuardPlugin
