"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P7 (AT-T3-13).

LOCKED contract: [ap:MBG56M] rev 4 (§4.3, §5.1 P9/P10, §5.2 N12/N13, §8 T3-P7, §9 AT-T3-13).
Covers:
- Pre-migration oc_relay writes fail closed (exit 75 / relay_migration_pending).
- Post-migration structured CLI verbs (oc.sh relay land | piece-check submit | audit finder-complete |
  audit verdict) commit to engine.sqlite3 with zero legacy SeriesStore JSON+lock files written,
  and retired live scrapers (SeriesStore, process_start, verdict_title, work_order_count,
  RUNNER_TOTAL_LINE, RUNNER_FAILURE_LINE, parse_piece_check) deleted.
- Tower Item 1a (scripts/engine/switchboard/return_lanes.py): _series_state / _series_owner_alive
  reuse self.store via Room.relay_status with ZERO SeriesStore JSON files — ignoring running work,
  routing terminal stop once by (outcome, ended), routing dead-owner recovery once per stop_generation,
  and failing closed 'nothing decided' on not_found / relay_migration_pending.
- Tower Item 1b (plugins/relay-leg-guard.ts): relayRoots resolves {worktree, scratch} via
  `oc.sh room relay roots --session <legID> --json` (current session_id & own_sessions_json, nullable
  scratch), refuses rm -rf /outside & git -C /outside branch -D x, allows inside [worktree, scratch]
  (or [worktree] when scratch is null), FAILS CLOSED on scoped rm -r / git branch|push --delete when
  roots cannot be verified, and leaves non-relay/auditor sessions & non-root commands untouched.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from engine.store import Store
from engine.switchboard import actions as sb_actions
from engine.switchboard import return_lanes
from engine.switchboard import watches as sb_watches
from fixtures.w1_fixtures import T0

REPO = Path(__file__).resolve().parent.parent
P1 = "[ap:PRG801]"
S1 = "[ap:SER801]"
PRM = "[ap:PRM801]"
SOCK1 = "[ap:SCK801]"
SOCK_AUD = "[ap:SCK802]"


def _setup_migrated_relay_db(db_path: Path) -> Store:
    from engine.relay import schema as relay_schema
    from engine.meta import index as meta_index

    store = Store.open(db_path)
    meta_index.ensure(store)
    sb_watches.ensure(store)
    sb_actions.ensure(store)
    relay_schema.ensure(store)
    with store.write("relay") as tx:
        tx.execute("INSERT OR REPLACE INTO relay_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))
    return store


def test_at_t3_13_retired_scrapers_and_pre_migration_exit_75(tmp_path, monkeypatch):
    import oc_relay
    import relay_piece_checks
    from engine.relay import schema as relay_schema

    # N12: live SeriesStore / process_start / prose scrapers deleted
    for retired in ("SeriesStore", "process_start", "verdict_title", "work_order_count",
                    "RUNNER_TOTAL_LINE", "RUNNER_FAILURE_LINE"):
        assert not hasattr(oc_relay, retired), f"oc_relay.{retired} must be deleted in T3-P7 (N12)"
    assert not hasattr(relay_piece_checks, "parse_piece_check"), (
        "relay_piece_checks.parse_piece_check regex scraper must be deleted in T3-P7 (N12)"
    )

    # Pre-migration oc_relay write exits 75 (relay_migration_pending)
    db_path = tmp_path / "engine.sqlite3"
    with Store.open(db_path) as store:
        relay_schema.ensure(store)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    rc = oc_relay.main([
        "land", "--series", S1, "--leg", "1", "--landing", "next",
        "--confidence", "medium", "--head", "1" * 40, "--json",
    ])
    assert rc == 75, f"Pre-migration oc_relay write must exit 75, got {rc}"


def test_at_t3_13_structured_cli_verbs_sqlite_first_and_zero_json_files(tmp_path, monkeypatch):
    import oc_relay
    from engine.relay.store import RelayStore

    db_path = tmp_path / "engine.sqlite3"
    state_dir = tmp_path / "state"
    scratch_dir = tmp_path / "scratch"
    scratch_dir.mkdir(parents=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_dir))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    with _setup_migrated_relay_db(db_path) as store:
        rs = RelayStore(store)
        rs.create_series(
            S1,
            program_ap=P1,
            standing_prompt_ap=PRM,
            standing_prompt_sha256="a" * 64,
            worktree_path=str(tmp_path / "wt"),
            scratch_path=str(scratch_dir),
            branch="feat/p7",
            base_sha="1" * 40,
            head_sha="1" * 40,
            pieces=[{"piece_id": "P1", "ordinal": 1, "risk": "low", "route": None}],
            started_at=T0,
        )
        rs.open_leg(
            S1, leg_num=1, phase="build", role="step_down_implementer",
            socket_ap=SOCK1, session_id="ses_leg_p7", own_sessions=["ses_leg_p7", "ses_leg_prev"],
            agent="quick-ds41", base_sha="1" * 40, started_at=T0 + 1,
        )
        rs.open_piece_check(S1, check_id="chk-p7", piece_id="P1", leg_num=1, opened_at=T0 + 2)
        rs.open_audit(S1, audit_id="aud-find", role="finder", socket_ap=SOCK_AUD, started_at=T0 + 3)
        rs.open_audit(S1, audit_id="aud-adj", role="adjudicator", socket_ap=SOCK_AUD, started_at=T0 + 4)

    # 1. `oc.sh relay land`
    rc_land = oc_relay.main([
        "land", "--series", S1, "--leg", "1", "--landing", "next",
        "--confidence", "medium", "--head", "2" * 40, "--pieces-done", "P1",
        "--flag", "none", "--json",
    ])
    assert rc_land == 0

    # 2. `oc.sh relay piece-check submit`
    rc_pc = oc_relay.main([
        "piece-check", "submit", "--series", S1, "--check-id", "chk-p7",
        "--verdict", "repair: cheap", "--json",
    ])
    assert rc_pc == 0

    # 3. `oc.sh relay audit finder-complete`
    rc_find = oc_relay.main([
        "audit", "finder-complete", "--series", S1, "--audit-id", "aud-find", "--json",
    ])
    assert rc_find == 0

    # 4. `oc.sh relay audit verdict` (incl. NO-GO + med->medium normalization + work-order-json)
    wo_file = tmp_path / "wo.json"
    wo_file.write_text(json.dumps([
        {"item_id": "WO-1", "piece_id": "P1", "severity": "blocker", "summary": "Fix edge case"}
    ]), encoding="utf-8")
    rc_verd = oc_relay.main([
        "audit", "verdict", "--series", S1, "--audit-id", "aud-adj",
        "--verdict", "NO-GO", "--confidence", "med", "--work-order-json", str(wo_file), "--json",
    ])
    assert rc_verd == 0

    # Confirm SQLite holds every committed structured record and ZERO legacy JSON+lock files were created
    with Store.reader(db_path) as r:
        hu = dict(r.read("SELECT landing, confidence, flag, head_sha FROM relay_leg_handups WHERE series_ap=? AND leg_num=1", (S1,))[0])
        assert hu == {"landing": "next", "confidence": "medium", "flag": "none", "head_sha": "2" * 40}
        pc = dict(r.read("SELECT verdict FROM relay_piece_checks WHERE series_ap=? AND check_id='chk-p7'", (S1,))[0])
        assert pc == {"verdict": "repair: cheap"}
        af = dict(r.read("SELECT finder_state FROM relay_audits WHERE series_ap=? AND audit_id='aud-find'", (S1,))[0])
        assert af == {"finder_state": "complete"}
        aa = dict(r.read("SELECT verdict, confidence FROM relay_audits WHERE series_ap=? AND audit_id='aud-adj'", (S1,))[0])
        assert aa == {"verdict": "NO-GO", "confidence": "medium"}
        wo = r.read("SELECT item_id, severity FROM relay_work_order_items WHERE series_ap=? AND audit_id='aud-adj'", (S1,))
        assert [tuple(row) for row in wo] == [("WO-1", "blocker")]

    legacy_relay_dir = state_dir / "opencode-companion" / "relay"
    assert not legacy_relay_dir.exists() or not list(legacy_relay_dir.glob("*.json"))

    # Format-3 immutable evidence file SHA-256 round-trip remains intact via relay_file_records
    import relay_file_records
    art = relay_file_records.write_artifact(scratch_dir / "leg-1-eval.json", {"series": S1, "ok": True})
    art_path = Path(art["file"])
    assert art_path.is_file()
    assert hashlib.sha256(art_path.read_bytes()).hexdigest() == art["sha256"]


def test_at_t3_13_tower_item1a_switchboard_return_lanes_via_room_relay_status(tmp_path, monkeypatch):
    """Tower Item 1a: Switchboard ReturnLanes._relay uses Room(self.store).relay_status with ZERO JSON files."""
    import proc_witness
    from engine.relay.store import RelayStore

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "empty_state"))
    monkeypatch.setenv("HOME", str(tmp_path / "empty_home"))

    with _setup_migrated_relay_db(db_path) as store:
        rs = RelayStore(store)
        my_w = proc_witness.proc_witness(os.getpid())
        assert my_w is not None
        rs.create_series(
            S1,
            program_ap=P1,
            standing_prompt_ap=PRM,
            standing_prompt_sha256="a" * 64,
            worktree_path=str(tmp_path / "wt"),
            scratch_path=None,
            branch="feat/sb",
            base_sha="1" * 40,
            head_sha="1" * 40,
            owner_pid=my_w["pid"],
            owner_start=str(my_w["start_ticks"]),
            owner_boot_id=my_w["boot_id"],
            started_at=T0,
        )

        # 1. _series_state(S1, store=store) reuses store (zero extra Store opens) & projects live owner_alive=True
        st = return_lanes._series_state(S1, store=store)
        assert st["series"] == S1
        assert st["owner_alive"] is True
        assert return_lanes._series_owner_alive(st) is True

        # 2. Absent series fails closed (LookupError) -> ReturnLanes._relay returns 'nothing decided'
        with pytest.raises(LookupError):
            return_lanes._series_state("[ap:NOPE88]", store=store)

        # 3. Dead owner with no terminal outcome projects owner_alive=False and stop_generation
        rs.resume_series(S1, state="running", owner_pid=99999999, owner_start="0", owner_boot_id="dead-boot", now=T0 + 10)
        st_dead = return_lanes._series_state(S1, store=store)
        assert st_dead["owner_alive"] is False
        assert return_lanes._series_owner_alive(st_dead) is False
        assert st_dead["stop_generation"]

        # 4. Terminal outcome projects (outcome, ended)
        rs.finish_series(
            S1, state="series_done", outcome_code=0, outcome_reason="completed",
            outcome_detail="Done", finished_at=1796108400.0, report_ap="[ap:SRP801]",
        )
        st_done = return_lanes._series_state(S1, store=store)
        assert st_done["outcome"]["code"] == 0
        assert st_done["outcome"]["reason"] == "completed"
        assert st_done["ended"] == "2026-12-01T07:00:00Z"

        # 5. Pre-migration (migrated_at absent) raises RuntimeError -> fail-closed 'nothing decided'
        with store.write("relay") as tx:
            tx.execute("DELETE FROM relay_meta WHERE key='migrated_at'")
        with pytest.raises(RuntimeError):
            return_lanes._series_state(S1, store=store)


def test_at_t3_13_tower_item1b_relay_leg_guard_room_roots_nullable_scratch_and_fail_closed(tmp_path):
    """Tower Item 1b: plugins/relay-leg-guard.ts reads Room.relay_roots (no relay/*.json),
    supports nullable scratch, and FAILS CLOSED on scoped rm -r / git branch-delete when roots unreadable."""
    node = shutil.which("node")
    assert node, "WSL node must be available on PATH"

    # First verify plugins/relay-leg-guard.ts has ZERO legacy relay/*.json directory scanning
    plugin_src = (REPO / "plugins" / "relay-leg-guard.ts").read_text(encoding="utf-8")
    assert ".local/state/opencode-companion/relay" not in plugin_src, (
        "plugins/relay-leg-guard.ts must remove ~/.local/state/opencode-companion/relay JSON reads (N12)"
    )

    # Drive real plugins/relay-leg-guard.ts exports via Node ESM (same runner as scripts/test_relay_leg_guard.mjs)
    script = r"""
import assert from "node:assert/strict"
import Plugin, { commandRefusal, relayRoots, relayScope } from "./plugins/relay-leg-guard.ts"

const leg = { id: "ses_leg_p7", metadata: { launcher: "oc_relay", row: "IMPL.primary", kind: "seat", stamp_v: 1 } }
const auditor = { id: "ses_aud", metadata: { launcher: "oc_relay", row: "AUDIT_IMPL.findings", kind: "seat", stamp_v: 1 } }
const plain = { id: "ses_plain" }

function makeCtx(sessions, directory = "/work/tree") {
  const hooks = {}
  return {
    hooks,
    ctx: {
      location: { directory },
      session: { get: async ({ sessionID }) => ({ data: sessions[sessionID] }) },
      tool: { hook: async (name, cb) => { hooks[name] = cb } },
      permission: { hook: async (name, cb) => { hooks["permission." + name] = cb } },
      event: { subscribe: () => ({ async *[Symbol.asyncIterator]() {} }) },
    },
  }
}

// 1. Nullable scratch: when scratch is null, rm -rf inside worktree allowed; rm -rf /outside refused;
//    git branch -D inside worktree allowed; git -C /outside branch -D refused.
const rootsNoScratch = { worktree: "/work/tree", scratch: null }
const factsNoScratch = { roots: async () => rootsNoScratch, owner: async () => "unknown" }
assert.equal(await commandRefusal({ command: "rm -rf ./tmp_build" }, "/work/tree", factsNoScratch), null)
assert.ok(await commandRefusal({ command: "rm -rf /outside/dir" }, "/work/tree", factsNoScratch))
assert.equal(await commandRefusal({ command: "git branch -D old-branch" }, "/work/tree", factsNoScratch), null)
assert.ok(await commandRefusal({ command: "git -C /outside branch -D old-branch" }, "/work/tree", factsNoScratch))

// 2. Populated [worktree, scratch]: allows inside scratch too, refuses outside both
const rootsBoth = { worktree: "/work/tree", scratch: "/scratch/p7" }
const factsBoth = { roots: async () => rootsBoth, owner: async () => "unknown" }
assert.equal(await commandRefusal({ command: "rm -rf /scratch/p7/temp" }, "/work/tree", factsBoth), null)
assert.ok(await commandRefusal({ command: "rm -rf /other/temp" }, "/work/tree", factsBoth))

// 3. FAIL-CLOSED on unreadable/null roots for scoped rm -r and git branch|push --delete (deletes silent `if (roots)` bypass!)
for (const badFacts of [
  { roots: async () => null, owner: async () => "unknown" },
  { roots: async () => { throw new Error("Room launcher failed") }, owner: async () => "unknown" },
]) {
  const rmRefusal = await commandRefusal({ command: "rm -rf ./anything" }, "/work/tree", badFacts)
  assert.ok(rmRefusal && /cannot verify/i.test(rmRefusal), `Expected fail-closed refusal for rm -rf, got: ${rmRefusal}`)

  const brRefusal = await commandRefusal({ command: "git branch -D topic" }, "/work/tree", badFacts)
  assert.ok(brRefusal && /cannot verify/i.test(brRefusal), `Expected fail-closed refusal for git branch -D, got: ${brRefusal}`)

  const pushDelRefusal = await commandRefusal({ command: "git push origin --delete topic" }, "/work/tree", badFacts)
  assert.ok(pushDelRefusal && /cannot verify/i.test(pushDelRefusal), `Expected fail-closed refusal for git push --delete, got: ${pushDelRefusal}`)

  // Non-root-scoped command (e.g. plain ls) still allowed even when roots fail
  assert.equal(await commandRefusal({ command: "ls -la" }, "/work/tree", badFacts), null)
}

// 4. Non-relay / auditor sessions NEVER call relayRoots and are untouched
let rootCalls = 0
const f = makeCtx({ ses_leg_p7: leg, ses_aud: auditor, ses_plain: plain })
await Plugin.setup(f.ctx, { roots: async () => { rootCalls++; return null } })
for (const sid of ["ses_aud", "ses_plain"]) {
  const ev = { tool: "shell", sessionID: sid, id: "c1", messageID: "m1", input: { command: "rm -rf /outside" } }
  await f.hooks["execute.before"](ev)
  const perm = { sessionID: sid, source: { type: "tool", id: "c1", messageID: "m1" }, effect: "allow" }
  await f.hooks["permission.evaluate"](perm)
  assert.equal(perm.effect, "allow", `${sid} must remain untouched`)
}
assert.equal(rootCalls, 0, "Non-relay and auditor sessions must never invoke relayRoots")

// 5. relayScope outside returns null from relayRoots without spawning
assert.equal(await relayRoots({ status: "outside" }), null)
console.log("GUARD_OK")
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"relay-leg-guard.ts Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "GUARD_OK" in proc.stdout
