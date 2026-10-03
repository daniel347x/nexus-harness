/**
 * session-id-guard.ts — typo-tolerant session ids for OpenCode's built-in `task` tool (Manager-Session-110).
 *
 * WHY. OpenCode's `task` tool resumes a subagent when the caller passes `task_id`. If that id is mistyped,
 * OpenCode swallows the lookup failure and SILENTLY starts a brand-new subagent session (tool/task.ts, v1.18.32:
 * `sessions.get(...).pipe(Effect.catchCause(() => Effect.succeed(undefined)))`, then `session ?? sessions.create(...)`).
 * The agent believes it resumed its worker; it got a blank one. Models mangle long ids now and then (the incident:
 * a conductor dropped one character of a seat's id and forked a duplicate seat, [ap:V0616D]); this closes the
 * same hole inside OpenCode. Our Python scripts use the twin of this logic: scripts/oc_common.py
 * `match_session_id` / `resolve_session_id`. KEEP THE TWO RULE SETS IN STEP.
 *
 * WHAT. A `tool.execute.before` hook on `task` (the only built-in tool that takes a session id as an argument; the
 * others act on the calling session implicitly). It rewrites `args.task_id` in place, which is the object the tool
 * then runs with (session/tools.ts passes `{ args }` to the hook and the same `args` to execute):
 *   1. the id exists                                   → untouched
 *   2. a unique clean prefix (ses_f0179ef0 / f0179ef0)  → expanded to the full id
 *   3. a near miss: longest shared prefix ≥ 12 chars, ONE candidate shares that much, and the whole id is within 3
 *      edits → corrected (ids start with a timestamp, so siblings share long prefixes; the edit-distance guard keeps
 *      a deleted session's id from being handed to its sibling)
 *   4. otherwise → the call FAILS loudly with the closest ids, instead of silently starting a fresh subagent.
 *      (To start fresh on purpose, omit task_id.)
 * Candidates: the calling session's own subagents first, then every session on the server.
 * Takes effect at the next OpenCode restart (the restart script installs plugins/*.ts).
 */
import type { Plugin } from "@opencode-ai/plugin"

const MIN_SHARED = 12 // "ses_" + 8 characters
const MAX_EDITS = 3

function sharedPrefix(a: string, b: string): number {
  let n = 0
  while (n < a.length && n < b.length && a[n] === b[n]) n++
  return n
}

function edits(a: string, b: string, cap = 8): number {
  if (Math.abs(a.length - b.length) > cap) return cap + 1
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j)
  for (let i = 1; i <= a.length; i++) {
    const cur = [i]
    for (let j = 1; j <= b.length; j++) {
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1))
    }
    if (Math.min(...cur) > cap) return cap + 1
    prev = cur
  }
  return prev[b.length]
}

/** → [id | null, how, closest]. how: exact | prefix | corrected | ambiguous | none. Twin of oc_common.match_session_id. */
function matchSessionId(handle: string, ids: string[]): [string | null, string, string[]] {
  let h = (handle ?? "").trim().replace(/^[`'"]+|[`'"]+$/g, "")
  if (h && !h.startsWith("ses_") && /^[0-9a-f]{6,}[0-9A-Za-z]*$/.test(h)) h = "ses_" + h
  if (ids.includes(h)) return [h, "exact", []]
  const pref = h.length > 4 ? ids.filter((i) => i.startsWith(h)) : []
  if (pref.length === 1) return [pref[0], "prefix", []]
  if (pref.length > 1) return [null, "ambiguous", pref.slice(0, 8)]
  const scored = ids.map((i) => [sharedPrefix(h, i), i] as [number, string]).sort((x, y) => y[0] - x[0])
  const closest = scored.slice(0, 5).map(([, i]) => i)
  if (!scored.length) return [null, "none", []]
  const best = scored[0][0]
  const tied = scored.filter(([n]) => n === best).map(([, i]) => i)
  if (best >= MIN_SHARED && tied.length === 1) {
    const cand = tied[0]
    const target = h.length >= cand.length - MAX_EDITS ? cand : cand.slice(0, h.length)
    if (edits(h, target, MAX_EDITS) <= MAX_EDITS) return [cand, "corrected", []]
  }
  return [null, "none", closest]
}

const BASE = process.env.OPENCODE_BASE ?? "http://127.0.0.1:4096"

async function getJson(path: string): Promise<any> {
  const r = await fetch(BASE + path, { headers: { Accept: "application/json" } })
  if (!r.ok) return null
  return r.json()
}

// @beacon[
//   id=session-id-guard@SessionIdGuardPlugin,
//   role=SessionIdGuardPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=tool.execute.before on `task`: resolves task_id (exact · unique prefix · near-miss corrected) or fails loudly, instead of OpenCode silently starting a fresh subagent on a mistyped id. Twin of oc_common.match_session_id.,
// ]
export const SessionIdGuardPlugin: Plugin = async () => {
  return {
    "tool.execute.before": async (input, output) => {
      if ((input as any)?.tool !== "task") return
      const args = (output as any)?.args
      const raw = args?.task_id
      if (typeof raw !== "string" || !raw.trim()) return
      let lookupWorked = true
      try {
        // 1. exists as given → nothing to do
        if (await getJson(`/session/${encodeURIComponent(raw.trim())}`)) {
          args.task_id = raw.trim()
          return
        }
        // 2–3. the caller's own subagents first, then every session
        const kids: any[] = (await getJson(`/session/${(input as any).sessionID}/children`)) ?? []
        let [id, how, closest] = matchSessionId(raw, kids.map((s) => s?.id).filter(Boolean))
        if (!id && how !== "ambiguous") {
          const all: any = await getJson(`/session?limit=5000`)
          const list: any[] = Array.isArray(all) ? all : (all?.sessions ?? [])
          ;[id, how, closest] = matchSessionId(raw, list.map((s) => s?.id).filter(Boolean))
        }
        if (id) {
          if (id !== raw) console.error(`[session-id-guard] task_id ${how}: ${raw} → ${id}`)
          args.task_id = id
          return
        }
        throw new Error(
          `task_id '${raw}' does not match any session (${how}). OpenCode would otherwise have SILENTLY started a ` +
            `fresh subagent. Copy the task_id from the earlier task result instead of retyping it` +
            (closest.length ? `; closest: ${closest.join(", ")}` : "") +
            `. To start a fresh subagent on purpose, omit task_id.`,
        )
      } catch (e: any) {
        if (String(e?.message ?? "").startsWith("task_id '")) throw e
        lookupWorked = false
      }
      if (!lookupWorked) console.error(`[session-id-guard] lookup failed for task_id ${raw}; left as given`)
    },
  }
}
