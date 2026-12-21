"""Locked Unit 9 9f / T1U9-7 plugin contract tests for `plugins/context-status.ts`.

File-disjoint `9f` home for Unit 9 §16:364's `T1U9-7` plugin proof
(`test_plugin_reads_door_fields_no_1m_default`) while parallel `9g` owns
`transcription-pane/tests/test_context_from_room.py` for App-side context checks.

Every test runs 100% isolated under `tmp_path` and `Store.memory()` with a staged bound
snapshot view (`.published-source.json`, `plugins/`, `config/`) and a `tmp_path` fake
`scripts/oc.sh` executable — zero touches to live `engine.sqlite3`, OpenCode, or `$HOME`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
WORKTREE_REPO = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine.purge.schema import ensure as ensure_purge  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state.schema import ensure as ensure_state  # noqa: E402
from engine.store import Store  # noqa: E402
from test_published_source_fixture import write_bound_snapshot_manifest  # noqa: E402

_NODE_EFFECT_PRELUDE = """
import { registerHooks } from "node:module"

const effectSource = `
class FiberInterrupted extends Error { constructor() { super("interrupted"); this.name = "FiberInterrupted" } }
function make(run) { return { _eff: true, run, pipe(...fns) { return fns.reduce((acc, fn) => fn(acc), this) }, *[Symbol.iterator]() { return yield this } } }
export const Effect = {
  void: make(() => Promise.resolve(undefined)),
  sync: (fn) => make(() => Promise.resolve().then(fn)),
  succeed: (v) => make(() => Promise.resolve(v)),
  fail: (e) => make(() => Promise.reject(e)),
  promise: (fn) => make(() => Promise.resolve().then(fn)),
  tryPromise: ({ try: fn, catch: onErr }) => make((rt) => Promise.resolve().then(() => fn(rt.signal)).catch((e) => Promise.reject(onErr ? onErr(e) : e))),
  map: (fn) => (eff) => make(async (rt) => fn(await eff.run(rt))),
  catch: (fn) => (eff) => make(async (rt) => {
    try { return await eff.run(rt) } catch (err) {
      if (err instanceof FiberInterrupted) throw err
      return await fn(err).run(rt)
    }
  }),
  uninterruptible: (eff) => make((rt) => eff.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })),
  callback: (register) => make((rt) => new Promise((resolve, reject) => {
    let done = false
    const finish = (eff) => {
      if (done) return
      done = true
      rt.signal?.removeEventListener("abort", onAbort)
      eff.run(rt).then(resolve, reject)
    }
    const onAbort = () => {
      if (done) return
      done = true
      reject(new FiberInterrupted())
    }
    if (rt.signal?.aborted) { onAbort(); return }
    rt.signal?.addEventListener("abort", onAbort, { once: true })
    register(finish)
  })),
  acquireRelease: (acquire, release) => make(async (rt) => {
    const resource = await acquire.run({ ...rt, signal: new AbortController().signal })
    rt.finalizers.push(() => release(resource).run({ ...rt, signal: new AbortController().signal, finalizers: [] }))
    return resource
  }),
  scoped: (eff) => make(async (rt) => {
    const finalizers = []
    try {
      return await eff.run({ ...rt, finalizers })
    } finally {
      for (let i = finalizers.length - 1; i >= 0; i--) {
        await finalizers[i]()
      }
    }
  }),
  gen: (fn) => make(async (rt) => {
    const gen = fn()
    let step = gen.next()
    while (!step.done) {
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      const yielded = step.value
      if (!yielded || !yielded._eff) throw new TypeError("Effect.gen yielded a non-Effect value")
      const val = await yielded.run(rt)
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      step = gen.next(val)
    }
    return step.value
  }),
  runPromise: (eff, opts = {}) => eff.run({ signal: opts.signal ?? new AbortController().signal, finalizers: [] }),
}
`

const pluginEffectSource = `
export const Tool = {
  Error: class ToolError extends Error {
    constructor({ message, error, metadata }) {
      super(message)
      this._tag = "Tool.Error"
      this.name = "Tool.Error"
      this.error = error
      this.metadata = metadata
    }
  }
}
`

const adapterSource = `
import { Effect } from "effect"
export function fromPromise(plugin) {
  return {
    id: plugin.id,
    effect: (ctx) => Effect.tryPromise({ try: () => Promise.resolve(plugin.setup(ctx)), catch: (e) => e }),
  }
}
`

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "effect") return { shortCircuit: true, url: "virtual:effect" }
    if (specifier === "@opencode/plugin/effect") return { shortCircuit: true, url: "virtual:plugin-effect" }
    if (specifier === "@opencode/plugin/promise/adapter") return { shortCircuit: true, url: "virtual:plugin-adapter" }
    return nextResolve(specifier, context)
  },
  load(url, context, nextLoad) {
    if (url === "virtual:effect") return { shortCircuit: true, format: "module", source: effectSource }
    if (url === "virtual:plugin-effect") return { shortCircuit: true, format: "module", source: pluginEffectSource }
    if (url === "virtual:plugin-adapter") return { shortCircuit: true, format: "module", source: adapterSource }
    return nextLoad(url, context)
  },
})
"""


def _insert_session(store: Store, sid: str, **cols: Any) -> None:
    row: dict[str, Any] = {
        "id": sid,
        "engine": "claude",
        "role": "worker",
        "generation": 1,
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        **cols,
    }
    names = list(row.keys())
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            tuple(row[k] for k in names),
        )


def _stage_bound_plugin_view(tmp_path: Path, fake_oc_sh_body: str) -> tuple[Path, Path]:
    """Create a tmp_path bound snapshot view whose stableEntry('scripts/oc.sh') points at a tmp_path fake oc.sh."""
    view = tmp_path / "bound-view"
    plugins_dir = view / "plugins"
    config_dir = view / "config"
    plugins_dir.mkdir(parents=True)
    config_dir.mkdir(parents=True)

    for src in sorted((WORKTREE_REPO / "plugins").iterdir()):
        if src.is_file():
            shutil.copy2(src, plugins_dir / src.name)
    for src in sorted((WORKTREE_REPO / "config").iterdir()):
        if src.is_file():
            shutil.copy2(src, config_dir / src.name)

    fake_checkout = tmp_path / "fake-checkout"
    oc_sh = fake_checkout / "scripts" / "oc.sh"
    oc_sh.parent.mkdir(parents=True)
    oc_sh.write_text(fake_oc_sh_body, encoding="utf-8")
    oc_sh.chmod(0o755)

    write_bound_snapshot_manifest(view, checkout=fake_checkout)
    return view, oc_sh


def _run_node(script: str, *, home: Path, env_extra: dict[str, str] | None = None, timeout: int = 25) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, HOME=str(home))
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=timeout,
    )


def test_plugin_reads_door_fields_no_1m_default(tmp_path: Path) -> None:
    """Locked T1U9-7: real TS plugin reads Room.session JSON via oc.sh door, shows not known on nulls, never 1M or profile.window."""
    store = Store.memory()
    ensure_state(store)
    ensure_purge(store)
    room = Room.over(store)

    # 1. Claude worker with stored fill below & above target (65% of 1M).
    _insert_session(
        store,
        "cc-worker-ok",
        engine="claude",
        role="worker",
        model="claude-opus-5-5",
        context_tokens=500_000,
        context_window=1_000_000,
        context_at=1_797_368_715.0,
    )
    _insert_session(
        store,
        "cc-worker-land",
        engine="claude",
        role="worker",
        model="claude-opus-5-5",
        context_tokens=700_000,
        context_window=1_000_000,
        context_at=1_797_368_715.0,
    )
    # 2. Conductor over 70% target -> HANDOFF.
    _insert_session(
        store,
        "cc-cond-handoff",
        engine="claude",
        role="conductor",
        model="claude-opus-5-5",
        context_tokens=750_000,
        context_window=1_000_000,
        context_at=1_797_368_715.0,
    )
    # 3. Model whose profile row carries window=500000 (grok-4.7): plugin MUST use Room's context_window (600000), NEVER profile.window.
    _insert_session(
        store,
        "cc-grok-room-win",
        engine="claude",
        role="worker",
        model="x-ai/grok-4.7",
        context_tokens=300_000,
        context_window=600_000,
        context_at=1_797_368_715.0,
    )
    # 4. OpenCode sessions with null context fill (and models carrying profile.window in config/context_profiles.json).
    _insert_session(
        store,
        "ses_oc_grok_null",
        engine="opencode",
        role="worker",
        model="grok-4.7",
        context_tokens=None,
        context_window=None,
        context_at=None,
    )
    _insert_session(
        store,
        "ses_oc_glm_null",
        engine="opencode",
        role="primary",
        model="glm-5.4",
        context_tokens=None,
        context_window=None,
        context_at=None,
    )
    _insert_session(
        store,
        "ses_oc_nomodel_null",
        engine="opencode",
        role="worker",
        model=None,
        context_tokens=None,
        context_window=None,
        context_at=None,
    )
    # 5. Unknown models: regex-like "grok-4-custom" and "totally-unknown-model" MUST NOT match regex or fallback:true row.
    _insert_session(
        store,
        "cc-regex-miss",
        engine="claude",
        role="worker",
        model="grok-4-custom",
        context_tokens=200_000,
        context_window=1_000_000,
        context_at=1_797_368_715.0,
    )
    _insert_session(
        store,
        "cc-fallback-miss",
        engine="claude",
        role="primary",
        model="totally-unknown-model",
        context_tokens=200_000,
        context_window=1_000_000,
        context_at=1_797_368_715.0,
    )
    # 6. Unrecognized role (with parent set in Room AND context.agent='conductor'): ZERO inference.
    _insert_session(
        store,
        "cc-unknown-role",
        engine="claude",
        role="mystery_role",
        parent="cc-parent-01",
        model="claude-opus-5-5",
        context_tokens=200_000,
        context_window=1_000_000,
        context_at=1_797_368_715.0,
    )

    # Produce authentic Room.session(sid, live=False) JSON envelopes from Room.over(Store.memory()).
    envelopes: dict[str, Any] = {}
    for sid in (
        "cc-worker-ok",
        "cc-worker-land",
        "cc-cond-handoff",
        "cc-grok-room-win",
        "ses_oc_grok_null",
        "ses_oc_glm_null",
        "ses_oc_nomodel_null",
        "cc-regex-miss",
        "cc-fallback-miss",
        "cc-unknown-role",
    ):
        env_obj = room.session(sid, live=False)
        assert env_obj["ok"] is True, env_obj
        envelopes[sid] = env_obj
    # Also test a door payload whose role is null (not known).
    null_role_env = json.loads(json.dumps(envelopes["cc-worker-ok"]))
    null_role_env["data"]["id"] = "cc-null-role"
    null_role_env["data"]["role"] = None
    envelopes["cc-null-role"] = null_role_env

    envelopes_path = tmp_path / "envelopes.json"
    envelopes_path.write_text(json.dumps(envelopes), encoding="utf-8")
    argv_log_path = tmp_path / "argv-log.jsonl"

    fake_oc_sh = f"""#!/usr/bin/env bash
set -euo pipefail
python3 - "$@" <<'PY'
import json, sys
argv = sys.argv[1:]
with open({json.dumps(str(argv_log_path))}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\\n")
assert len(argv) == 4 and argv[0] == "room" and argv[1] == "session" and argv[3] == "--json", f"bad argv: {{argv}}"
sid = argv[2]
with open({json.dumps(str(envelopes_path))}, encoding="utf-8") as fh:
    table = json.load(fh)
print(json.dumps(table[sid]))
PY
"""
    view, _oc_sh = _stage_bound_plugin_view(tmp_path, fake_oc_sh)
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    script = (
        _NODE_EFFECT_PRELUDE
        + f"""
import assert from "node:assert/strict"
const {{ Effect }} = await import("effect")
const {{ default: ContextStatusPlugin }} = await import({json.dumps(str(view / "plugins" / "context-status.ts"))})

assert.equal(ContextStatusPlugin.id, "opencode-companion.context-status")
assert.equal(typeof ContextStatusPlugin.effect, "function")
assert.equal(ContextStatusPlugin.setup, undefined)

let tool
await Effect.runPromise(
  ContextStatusPlugin.effect({{
    tool: {{
      transform: (fn) => Effect.sync(() => {{
        fn({{ add: (def) => {{ tool = def }} }})
        return {{ dispose: Effect.void }}
      }}),
    }},
  }})
)
assert.equal(tool.name, "context_status")

const call = (sessionID, input = {{}}, agent = "conductor") =>
  Effect.runPromise(tool.execute(input, {{ sessionID, agent }}))

// 1. Stored Claude worker below & above target.
const wOk = await call("cc-worker-ok")
assert.equal(wOk.metadata.ok, true)
assert.equal(wOk.metadata.engine, "claude")
assert.equal(wOk.metadata.role, "worker")
assert.equal(wOk.metadata.model, "claude-opus-5-5")
assert.equal(wOk.metadata.contextTokens, 500000)
assert.equal(wOk.metadata.window, 1000000)
assert.equal(wOk.metadata.windowSource, "room.session(context_window)")
assert.equal(wOk.metadata.threshold, 0.65)
assert.equal(wOk.metadata.thresholdTokens, 650000)
assert.equal(wOk.metadata.overThreshold, false)
assert.equal(wOk.metadata.remainingTokens, 500000)
assert.equal(wOk.metadata.clock.timezone, "America/New_York")
assert.match(wOk.content, /verdict: OK:/)

const wLand = await call("cc-worker-land")
assert.equal(wLand.metadata.overThreshold, true)
assert.match(wLand.content, /verdict: LAND:/)

// 2. Stored Conductor over target -> HANDOFF.
const cHand = await call("cc-cond-handoff")
assert.equal(cHand.metadata.role, "conductor")
assert.equal(cHand.metadata.threshold, 0.70)
assert.equal(cHand.metadata.overThreshold, true)
assert.match(cHand.content, /verdict: HANDOFF:/)

// 3. Stored context_window (600000) wins over profile's window field (grok-4.7 has 500000 in JSON).
const grokRoom = await call("cc-grok-room-win")
assert.equal(grokRoom.metadata.window, 600000)
assert.equal(grokRoom.metadata.windowSource, "room.session(context_window)")
assert.equal(grokRoom.metadata.threshold, 0.90)
assert.equal(grokRoom.metadata.thresholdTokens, 540000)
assert.match(grokRoom.content, /verdict: OK:/)

// 4. OpenCode null fill: NEVER 1M default, NEVER profile.window (500K / 1M), NEVER 0 / OK.
for (const sid of ["ses_oc_grok_null", "ses_oc_glm_null"]) {{
  const res = await call(sid)
  assert.equal(res.metadata.ok, true)
  assert.equal(res.metadata.engine, "opencode")
  assert.equal(res.metadata.contextTokens, null)
  assert.equal(res.metadata.contextWindow, null)
  assert.equal(res.metadata.contextAt, null)
  assert.equal(res.metadata.window, null)
  assert.equal(res.metadata.windowSource, "not known")
  assert.equal(res.metadata.percentUsed, null)
  assert.equal(res.metadata.thresholdTokens, null)
  assert.equal(res.metadata.overThreshold, null)
  assert.match(res.content, /context occupancy \\(used\\): not known · context_at: not known/)
  assert.match(res.content, /window: not known · window source: not known/)
  assert.match(res.content, /occupancy: not known/)
  assert.match(res.content, /verdict: NOT KNOWN:/)
  assert.doesNotMatch(res.content, /1,000,000|500,000|verdict: OK/)
}}

const ocNoModel = await call("ses_oc_nomodel_null")
assert.equal(ocNoModel.metadata.model, null)
assert.equal(ocNoModel.metadata.profile, null)
assert.equal(ocNoModel.metadata.threshold, null)
assert.match(ocNoModel.content, /model: not known/)
assert.match(ocNoModel.content, /model profile: not known · your target: not known/)
assert.match(ocNoModel.content, /verdict: NOT KNOWN:.*model not known/)

// 5. Unknown models: zero regex match (grok-4-custom) and zero fallback:true match (totally-unknown-model).
for (const [sid, badModel] of [["cc-regex-miss", "grok-4-custom"], ["cc-fallback-miss", "totally-unknown-model"]]) {{
  const res = await call(sid)
  assert.equal(res.metadata.profile, null)
  assert.equal(res.metadata.threshold, null)
  assert.equal(res.metadata.thresholdSource, "not known")
  assert.equal(res.metadata.overThreshold, null)
  assert.match(res.content, /model profile: not known · your target: not known/)
  assert.match(res.content, new RegExp(`verdict: NOT KNOWN:.*no exact context profile for model '${{badModel}}'`))
  assert.doesNotMatch(res.content, /verdict: OK/)
}}

// 6. Unrecognized or null role: ZERO parent/agent inference.
const badRole = await call("cc-unknown-role", {{}}, "conductor")
assert.equal(badRole.metadata.role, "mystery_role")
assert.equal(badRole.metadata.threshold, null)
assert.match(badRole.content, /verdict: NOT KNOWN:.*role 'mystery_role' not recognized/)

const nullRole = await call("cc-null-role", {{}}, "conductor")
assert.equal(nullRole.metadata.role, null)
assert.equal(nullRole.metadata.threshold, null)
assert.match(nullRole.content, /role: not known/)
assert.match(nullRole.content, /verdict: NOT KNOWN:.*role not known/)

console.log("door-fields-ok")
"""
    )
    proc = _run_node(script, home=fake_home)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "door-fields-ok" in proc.stdout

    logged = [json.loads(line) for line in argv_log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(logged) == 11
    assert logged[0] == ["room", "session", "cc-worker-ok", "--json"]
    assert all(row[0] == "room" and row[1] == "session" and row[3] == "--json" for row in logged)


def test_plugin_refuses_door_errors_and_invalid_args_by_name(tmp_path: Path) -> None:
    """Door subprocess/JSON/Room errors and invalid arguments fail loudly via Tool.Error (preserving clock), never warnings."""
    store = Store.memory()
    ensure_state(store)
    room = Room.over(store)
    not_found_env = room.session("ses_missing", live=False)
    assert not_found_env["ok"] is False and not_found_env["error"]["code"] == "not_found"

    fake_oc_sh = f"""#!/usr/bin/env bash
set -euo pipefail
sid="${{3:-}}"
case "$sid" in
  ses_exit_nonzero)
    echo "room store locked" >&2
    exit 7
    ;;
  ses_bad_json)
    echo "not valid json"
    ;;
  ses_not_found)
    printf '%s\\n' {json.dumps(json.dumps(not_found_env))}
    ;;
  ses_unknown_cov)
    echo '{{"ok":false,"error":{{"code":"unknown_coverage","message":"sessions table missing"}}}}'
    ;;
  ses_bad_tokens)
    echo '{{"ok":true,"data":{{"engine":"claude","role":"worker","model":"claude-opus-5-5","context_tokens":"123","context_window":1000000,"context_at":1797368715}}}}'
    ;;
  ses_bad_target)
    echo '{{"ok":true,"data":{{"engine":"claude","role":"worker","model":"claude-opus-5-5","context_tokens":100,"context_window":1000000,"context_at":1797368715,"context_target":1.5}}}}'
    ;;
  *)
    echo "unexpected sid $sid" >&2
    exit 9
    ;;
esac
"""
    view, _oc_sh = _stage_bound_plugin_view(tmp_path, fake_oc_sh)
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    script = (
        _NODE_EFFECT_PRELUDE
        + f"""
import assert from "node:assert/strict"
const {{ Effect }} = await import("effect")
const {{ default: ContextStatusPlugin }} = await import({json.dumps(str(view / "plugins" / "context-status.ts"))})

let tool
await Effect.runPromise(
  ContextStatusPlugin.effect({{
    tool: {{
      transform: (fn) => Effect.sync(() => {{
        fn({{ add: (def) => {{ tool = def }} }})
        return {{ dispose: Effect.void }}
      }}),
    }},
  }})
)

async function expectToolError(input, context, expectedCode, expectedPattern) {{
  let caught = null
  try {{
    await Effect.runPromise(tool.execute(input, context))
  }} catch (err) {{
    caught = err
  }}
  assert.ok(caught, `expected Tool.Error for ${{expectedCode}}`)
  assert.equal(caught._tag, "Tool.Error")
  assert.equal(caught.metadata?.ok, false)
  assert.equal(caught.metadata?.errorCode, expectedCode)
  assert.equal(caught.metadata?.clock?.timezone, "America/New_York")
  assert.match(caught.metadata?.clock?.utc ?? "", /^\\d{{4}}-\\d{{2}}-\\d{{2}}T/)
  assert.match(caught.message, expectedPattern)
}}

await expectToolError({{}}, {{ sessionID: "ses_exit_nonzero" }}, "room_door_failed", /room store locked/)
await expectToolError({{}}, {{ sessionID: "ses_bad_json" }}, "room_door_failed", /invalid JSON/)
await expectToolError({{}}, {{ sessionID: "ses_not_found" }}, "not_found", /session not found/)
await expectToolError({{}}, {{ sessionID: "ses_unknown_cov" }}, "unknown_coverage", /sessions table missing/)
await expectToolError({{}}, {{ sessionID: "ses_bad_tokens" }}, "room_door_malformed", /context_tokens/)
await expectToolError({{}}, {{ sessionID: "ses_bad_target" }}, "room_door_malformed", /context_target/)
await expectToolError({{}}, {{ sessionID: "" }}, "invalid_session_id", /sessionID/)
await expectToolError({{}}, {{}}, "invalid_session_id", /sessionID/)
await expectToolError({{ threshold: 0 }}, {{ sessionID: "ses_exit_nonzero" }}, "invalid_argument", /threshold/)
await expectToolError({{ threshold: 1.5 }}, {{ sessionID: "ses_exit_nonzero" }}, "invalid_argument", /threshold/)
await expectToolError({{ threshold: Number.NaN }}, {{ sessionID: "ses_exit_nonzero" }}, "invalid_argument", /threshold/)
await expectToolError({{ window_override: 0 }}, {{ sessionID: "ses_exit_nonzero" }}, "invalid_argument", /window_override/)
await expectToolError({{ window_override: -100 }}, {{ sessionID: "ses_exit_nonzero" }}, "invalid_argument", /window_override/)

console.log("refusals-ok")
"""
    )
    proc = _run_node(script, home=fake_home)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "refusals-ok" in proc.stdout


def test_plugin_overrides_and_stored_context_target(tmp_path: Path) -> None:
    """Explicit args.threshold > Room context_target > exact-ids profile; args.window_override > Room context_window."""
    store = Store.memory()
    ensure_state(store)
    ensure_purge(store)
    _insert_session(
        store,
        "cc-target-row",
        engine="claude",
        role="worker",
        model="claude-opus-5-5",
        context_tokens=480_000,
        context_window=1_000_000,
        context_at=1_797_368_715.0,
        context_target=0.45,
    )
    env_obj = Room.over(store).session("cc-target-row", live=False)
    assert env_obj["ok"] is True
    # Inject a stray legacy metadata object to prove the plugin never reads session.metadata.*
    env_obj["data"]["metadata"] = {"context_target": 0.20, "kind": "conductor"}

    fake_oc_sh = f"""#!/usr/bin/env bash
printf '%s\\n' {json.dumps(json.dumps(env_obj))}
"""
    view, _oc_sh = _stage_bound_plugin_view(tmp_path, fake_oc_sh)
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    script = (
        _NODE_EFFECT_PRELUDE
        + f"""
import assert from "node:assert/strict"
const {{ Effect }} = await import("effect")
const {{ default: ContextStatusPlugin }} = await import({json.dumps(str(view / "plugins" / "context-status.ts"))})

let tool
await Effect.runPromise(
  ContextStatusPlugin.effect({{
    tool: {{
      transform: (fn) => Effect.sync(() => {{
        fn({{ add: (def) => {{ tool = def }} }})
        return {{ dispose: Effect.void }}
      }}),
    }},
  }})
)

// Stored Room context_target (0.45) beats profile (0.65) and ignores stray metadata.context_target (0.20).
const fromRoomTarget = await Effect.runPromise(tool.execute({{}}, {{ sessionID: "cc-target-row", agent: "conductor" }}))
assert.equal(fromRoomTarget.metadata.role, "worker")
assert.equal(fromRoomTarget.metadata.threshold, 0.45)
assert.equal(fromRoomTarget.metadata.thresholdSource, "room.session(context_target)")
assert.equal(fromRoomTarget.metadata.overThreshold, true)
assert.match(fromRoomTarget.content, /verdict: LAND:/)

// Explicit threshold arg (0.55) beats Room context_target (0.45), and window_override beats Room context_window.
const fromArgs = await Effect.runPromise(
  tool.execute({{ threshold: 0.55, window_override: 800000 }}, {{ sessionID: "cc-target-row" }})
)
assert.equal(fromArgs.metadata.window, 800000)
assert.equal(fromArgs.metadata.windowSource, "window_override(arg)")
assert.equal(fromArgs.metadata.threshold, 0.55)
assert.equal(fromArgs.metadata.thresholdSource, "threshold(arg)")
assert.equal(fromArgs.metadata.thresholdTokens, 440000)
assert.equal(fromArgs.metadata.overThreshold, true)
assert.match(fromArgs.content, /verdict: LAND:/)

console.log("overrides-ok")
"""
    )
    proc = _run_node(script, home=fake_home)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "overrides-ok" in proc.stdout


def test_plugin_interruption_kills_door_subprocess_group(tmp_path: Path) -> None:
    """Interrupting the Effect fiber while oc.sh sleeps SIGKILLs -pgid (shell + grandchild) and reaps cleanly."""
    pids_file = tmp_path / "door-pids.json"
    fake_oc_sh = f"""#!/usr/bin/env bash
python3 -c 'import time; time.sleep(300)' &
child=$!
printf '{{"shell_pid":%d,"child_pid":%d}}' "$$" "$child" > {json.dumps(str(pids_file))}
wait
"""
    view, _oc_sh = _stage_bound_plugin_view(tmp_path, fake_oc_sh)
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    script = (
        _NODE_EFFECT_PRELUDE
        + f"""
import assert from "node:assert/strict"
import {{ readFileSync }} from "node:fs"
const {{ Effect }} = await import("effect")
const {{ default: ContextStatusPlugin }} = await import({json.dumps(str(view / "plugins" / "context-status.ts"))})

let tool
await Effect.runPromise(
  ContextStatusPlugin.effect({{
    tool: {{
      transform: (fn) => Effect.sync(() => {{
        fn({{ add: (def) => {{ tool = def }} }})
        return {{ dispose: Effect.void }}
      }}),
    }},
  }})
)

const pidsFile = {json.dumps(str(pids_file))}
const controller = new AbortController()
const running = Effect.runPromise(
  tool.execute({{}}, {{ sessionID: "ses_interrupt" }}),
  {{ signal: controller.signal }},
)

const waitUntil = Date.now() + 5000
let pids = null
while (Date.now() < waitUntil) {{
  try {{
    const raw = readFileSync(pidsFile, "utf8")
    if (raw.endsWith("}}")) {{ pids = JSON.parse(raw); break }}
  }} catch {{}}
  await new Promise((r) => setTimeout(r, 25))
}}
assert.ok(pids && pids.shell_pid > 0 && pids.child_pid > 0, "door shell + grandchild pids must be recorded")

controller.abort()
await assert.rejects(() => running, /interrupted/)

for (const [label, pid] of [["shell_pid", pids.shell_pid], ["child_pid", pids.child_pid]]) {{
  let alive = true
  const deadline = Date.now() + 2000
  while (Date.now() < deadline) {{
    try {{
      process.kill(pid, 0)
      await new Promise((r) => setTimeout(r, 20))
    }} catch (err) {{
      if (err.code === "ESRCH") {{ alive = false; break }}
      throw err
    }}
  }}
  assert.equal(alive, false, `${{label}} (${{pid}}) must be SIGKILLed and reaped on interrupt`)
}}
console.log("pgid-interrupt-ok")
"""
    )
    proc = _run_node(script, home=fake_home)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "pgid-interrupt-ok" in proc.stdout


def test_plugin_source_forbids_legacy_side_channels() -> None:
    """Static guard on plugins/context-status.ts: zero legacy fallbacks, side channels, or local timers."""
    source = (WORKTREE_REPO / "plugins" / "context-status.ts").read_text(encoding="utf-8")
    forbidden = re.compile(
        r"REGIME_DEFAULT_WINDOW|1_000_000|session\.get|session\.context|model\.list"
        r"|metadata\.kind|metadata\.context_target|parentID|engine\.sqlite3|host\.sqlite3"
        r"|opencode\.db|setTimeout|AbortSignal\.timeout"
        r"|new RegExp|profile\.window|data\.tokens"
    )
    hits = forbidden.findall(source)
    assert hits == [], f"forbidden legacy patterns found in plugins/context-status.ts: {hits}"
